"""P1.1 local verification: prepare the abess and orjson profiles, then build and check them.

Every run works in a new directory under --out and records each step's log and result in its
summary.json. Local results only: no device tests, publication or release records.

    python -I tools/run_profiles.py --out ROOT --cache DEPS --sdk NATIVE --headers PYDEV
                                   [--offline] [--source-cache SDISTS]

--offline never downloads: both recipes' pinned inputs must be in --source-cache (<sha256>/data)
and are copied to each build's cache/<sha256>/data first. Otherwise a missing input stops the run
before any build starts.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# profile -> (version, also cross-build with a self-signed copy and an SDK check)
PROFILES = {'abess': ('0.4.11', True), 'orjson': ('3.13.0', False)}
DIGEST = re.compile('[0-9a-f]{64}')
TOOL = re.compile(r'(?:tools|builders)/[\w.-]+\.py')
OHOS_TAG = 'cp312-cp312-ohos_aarch64'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def port_json(root, name):
    directory = root / 'archives' / name[0] / name / PROFILES[name][0]
    require(not (directory / 'port.json').is_symlink(), f'{name}: port.json must not be a link')
    port = json.loads((directory / 'port.json').read_text(encoding='utf-8'))
    require(port.get('name') == name and port.get('version') == PROFILES[name][0],
            f'{name}: recipe does not describe {name} {PROFILES[name][0]}')
    return directory, port


def inputs(root, name):
    """Pinned downloads of a recipe: its sdist and every build/build.json resource."""
    directory, port = port_json(root, name)
    source = port['source']
    require(source.get('type') == 'sdist', f'{name}: only sdist sources can be provided offline')
    items = [('sdist', source)]
    config = directory / 'build/build.json'
    require(not config.is_symlink(), f'{name}: build/build.json must not be a link')
    if config.exists():
        resources = json.loads(config.read_text(encoding='utf-8')).get('resources', {})
        items.extend((f'resource {key}', value) for key, value in resources.items())
    for label, item in items:
        require(isinstance(item, dict) and isinstance(item.get('sha256'), str) and DIGEST.fullmatch(item['sha256']),
                f'{name}: {label} has no pinned sha256')
    return [item['sha256'] for _, item in items]


def available(source_cache, digest):
    """Check one pinned input in the source cache without copying it."""
    data = source_cache / digest / 'data'
    require(data.is_file() and not data.is_symlink() and not data.parent.is_symlink(),
            f'{digest} is not a regular file in the source cache')
    require(sha256(data) == digest, f'source cache digest mismatch: {data}')


def seed(source_cache, digest, cache):
    """Copy one checked input from the source cache into a build cache and verify the copy."""
    target = cache / digest / 'data'
    target.parent.mkdir(parents=True)
    shutil.copyfile(source_cache / digest / 'data', target)
    require(sha256(target) == digest, f'copied digest mismatch: {digest}')


def regular(work, name):
    """A regular file that the summary names inside the work directory."""
    require(isinstance(name, str) and not Path(name).is_absolute(), f'expected a relative path: {name!r}')
    path = work / name
    for part in (path, *path.parents):
        if part == work:
            break
        require(not part.is_symlink(), f'link in the output path: {name}')
    require(path.is_file() and path.resolve().is_relative_to(work.resolve()), f'not a file in the work directory: {name}')
    return path


def verify(root, name, mode, out, step):
    """Check the builder's local-summary.json against the files it names; return the signed copy."""
    summaries = [path for path in out.glob('*/local-summary.json') if not path.is_symlink()]
    require(len(summaries) == 1, f'expected one local-summary.json, found {len(summaries)}')
    work = summaries[0].parent
    data = json.loads(summaries[0].read_text(encoding='utf-8'))
    require(data.get('unofficial') is True and data.get('device_tested') is False,
            'local summary must stay unofficial and not device tested')
    require((data.get('kind'), data.get('mode'), data.get('name'), data.get('version')) ==
            ('port', mode, name, PROFILES[name][0]), f'unexpected summary identity: {data.get("name")} {data.get("version")} {data.get("mode")}')
    _, port = port_json(root, name)
    require(data.get('source', {}).get('sha256') == port['source']['sha256'], 'summary names another sdist')
    audit = data.get('audit', {})
    wheel = regular(work, data.get('wheel'))
    require(wheel.suffix == '.whl' and audit.get('sha256') == sha256(wheel), 'wheel digest differs from the summary')
    require(audit.get('elf_count', 0) >= 1, 'the wheel has no ELF files')
    step.update(wheel=wheel.name, wheel_sha256=audit['sha256'], elf_count=audit['elf_count'], tag=audit.get('tag'))
    if mode == 'host':
        commands = port['test']['commands']
        require(commands and data.get('host_tests') == commands, 'host tests did not run')
        return None
    require(audit.get('tag') == OHOS_TAG, f'cross wheel is not tagged {OHOS_TAG}')
    signed = regular(work, data.get('self_signed_wheel'))
    signed_audit = data.get('signed_audit', {})
    require(signed.name == wheel.name and signed_audit.get('sha256') == sha256(signed),
            'signed copy digest differs from the summary')
    require(signed_audit['sha256'] != audit['sha256'], 'signed copy is identical to the original wheel')
    step.update(signed_wheel=signed.name, signed_wheel_sha256=signed_audit['sha256'])
    return signed


class Run:
    def __init__(self, args, directory, root):
        self.args = args
        self.directory = directory
        self.root = root
        self.passed = set()
        # The maintainer's compiler reaches host builds only, and only when --cxx-bin names it.
        self.environment = {key: value for key, value in os.environ.items() if key != 'OHOS_HOST_CXX_BIN'}
        self.host_environment = {**self.environment, 'OHOS_HOST_CXX_BIN': str(args.cxx_bin)} if args.cxx_bin else None
        self.summary = {'scope': 'P1.1 local verification only; no device or release records',
                        'unofficial': True, 'device_tested': False, 'offline': args.offline,
                        'cxx_bin': str(args.cxx_bin) if args.cxx_bin else None,
                        'status': 'running', 'steps': []}

    def save(self):
        temporary = self.directory / 'summary.tmp'
        temporary.write_text(json.dumps(self.summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        temporary.replace(self.directory / 'summary.json')

    def skip(self, name, reason):
        self.summary['steps'].append({'name': name, 'status': 'skipped', 'reason': reason})
        print(f'{name}: skipped ({reason})', flush=True)

    @contextmanager
    def step(self, name, command=None, environment=None):
        """Record one step; a non-zero exit status or a failed check fails that step alone."""
        step = {'name': name, 'status': 'running'}
        self.summary['steps'].append(step)
        log = self.directory / f'{name}.log'
        if command is not None:
            step.update(command=[str(part) for part in command], log=log.name)
            if environment is not None and environment is not self.environment:
                step['environment'] = 'OHOS_HOST_CXX_BIN'
        self.save()
        print(f'{name}: running', flush=True)
        try:
            if command is not None:
                for script in [part for part in command if TOOL.fullmatch(str(part))]:
                    require((self.root / script).is_file(), f'missing tool: {script}')
                with log.open('xb') as stream:
                    result = subprocess.run(step['command'], cwd=self.root, stdin=subprocess.DEVNULL,
                                           stdout=stream, stderr=subprocess.STDOUT,
                                           env=environment or self.environment)
                step['returncode'] = result.returncode
                require(result.returncode == 0, f'exited with {result.returncode}; see {log.name}')
            yield step
            step['status'] = 'passed'
            self.passed.add(name)
        except BaseException as exc:
            step.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            if command is not None and log.exists():
                step['log_tail'] = log.read_text(encoding='utf-8', errors='replace').splitlines()[-5:]
            raise
        finally:
            print(f'{name}: {step["status"]}', flush=True)
            self.save()

    def prepare(self, name):
        command = [sys.executable, '-I', 'tools/prepare_env.py', '--profile', name,
                   '--dest', self.directory / f'venv-{name}', '--cache', self.args.cache]
        if self.args.offline:
            command.append('--offline')
        if name == 'abess' and self.args.cxx_bin:
            command += ['--cxx-bin', self.args.cxx_bin]  # Only read by abess/install.py's precheck.
        try:
            with self.step(f'prepare-{name}', command):
                require((self.directory / f'venv-{name}' / 'bin' / 'python').is_file(), 'no venv interpreter was created')
        except Exception:
            pass  # The step record carries the failure; the other profile is independent.

    def build(self, name, mode):
        step_name = f'{name}-{mode}'
        if f'prepare-{name}' not in self.passed:
            return self.skip(step_name, f'prepare-{name} did not pass')
        out = self.directory / step_name
        command = [self.directory / f'venv-{name}' / 'bin' / 'python', '-I', 'builders/build.py', '--package', name,
                   '--version', PROFILES[name][0], '--mode', mode, '--out', out]
        if mode == 'cross':
            command += ['--sdk', self.args.sdk, '--headers', self.args.headers, '--self-sign']
        # The compiler is for abess's C++ extension only; Rust, cross builds and tests never get it.
        host_cxx = self.host_environment if (name, mode) == ('abess', 'host') else None
        try:
            with self.step(step_name, command, host_cxx) as step:
                if self.args.offline:
                    self.check_cache(name, out)
                signed = verify(self.root, name, mode, out, step)
        except Exception:
            return None
        return signed

    def check_cache(self, name, out):
        """Offline: the build must have used the seeded inputs and nothing else."""
        digests = inputs(self.root, name)
        entries = sorted(path.name for path in (out / 'cache').iterdir()) if (out / 'cache').is_dir() else []
        require(entries == sorted(set(digests)), f'offline build cache differs from the seeded inputs: {entries}')
        for digest in digests:
            require(sha256(out / 'cache' / digest / 'data') == digest, f'cache entry changed: {digest}')

    def sign_check(self, signed):
        if signed is None:
            return self.skip('abess-sign-check', 'abess-cross did not pass')
        command = [sys.executable, '-I', 'tools/sign_wheel.py', '--check', '--sdk', self.args.sdk, signed]
        record = next(step for step in self.summary['steps'] if step['name'] == 'abess-cross')
        try:
            with self.step('abess-sign-check', command) as step:
                require(sha256(signed) == record['signed_wheel_sha256'], 'signed copy changed during the check')
                step.update(wheel=signed.name, wheel_sha256=record['signed_wheel_sha256'])
        except Exception:
            pass

    def execute(self):
        if self.args.offline:
            try:
                with self.step('offline-sources') as step:
                    # Check everything first: a missing input leaves no build directory behind.
                    needed = []
                    for name, (_, cross) in PROFILES.items():
                        targets = [self.directory / f'{name}-host', *([self.directory / f'{name}-cross'] if cross else [])]
                        for digest in inputs(self.root, name):
                            available(self.args.source_cache, digest)
                            needed.extend((digest, target) for target in targets)
                    for digest, target in needed:
                        seed(self.args.source_cache, digest, target / 'cache')
                    step['seeded'] = sorted({digest for digest, _ in needed})
            except Exception:
                for name in ('prepare-abess', 'prepare-orjson', 'abess-host', 'orjson-host', 'abess-cross', 'abess-sign-check'):
                    self.skip(name, 'offline sources are not available')
                return
        for name in PROFILES:
            self.prepare(name)
        signed = None
        for name, (_, cross) in PROFILES.items():
            self.build(name, 'host')
            if cross:
                signed = self.build(name, 'cross')
        self.sign_check(signed)


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for option in ('out', 'cache', 'sdk', 'headers'):
        parser.add_argument('--' + option, type=Path, required=True)
    parser.add_argument('--offline', action='store_true', help='never download; needs --source-cache')
    parser.add_argument('--source-cache', type=Path, help='pinned downloads as <sha256>/data')
    parser.add_argument('--cxx-bin', type=Path,
                        help='trusted preinstalled c++ executable for host builds; never downloaded or installed')
    args = parser.parse_args(argv)
    for key, path in vars(args).items():
        if isinstance(path, Path):
            setattr(args, key, path.resolve())
    if args.cxx_bin is not None and (not args.cxx_bin.is_file() or not os.access(args.cxx_bin, os.X_OK)):
        parser.error(f'--cxx-bin is not an executable file: {args.cxx_bin}')
    if args.offline and args.source_cache is None:
        parser.error('--offline requires --source-cache')
    for key in ('cache', 'source_cache'):
        cache = getattr(args, key)
        if cache is not None and args.out.is_relative_to(cache):
            parser.error(f'--out must be outside the read-only --{key.replace("_", "-")}')
    for key in ('sdk', 'headers'):
        if not getattr(args, key).is_dir():
            parser.error(f'--{key} is not a directory: {getattr(args, key)}')
    args.out.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='profiles-', dir=args.out))
    print(f'Profiles: {directory}', flush=True)
    run = Run(args, directory, root)
    run.summary.update(cache=str(args.cache), source_cache=str(args.source_cache) if args.source_cache else None,
                       sdk=str(args.sdk), headers=str(args.headers))
    try:
        run.execute()
    except (Exception, KeyboardInterrupt) as exc:
        run.summary['error'] = f'{type(exc).__name__}: {exc}'
        print(f"profiles aborted: {run.summary['error']}", file=sys.stderr, flush=True)
    run.summary['status'] = 'passed' if not run.summary.get('error') and run.summary['steps'] and all(
        step['status'] == 'passed' for step in run.summary['steps']) else 'failed'
    run.save()
    for step in run.summary['steps']:
        print(f"  {step['name']}: {step['status']}{'' if step['status'] == 'passed' else ' - ' + step.get('error', step.get('reason', ''))}",
              flush=True)
    print(f"{run.summary['status']}: {directory / 'summary.json'} (unofficial local run, not a verification record)",
          flush=True)
    return 0 if run.summary['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())

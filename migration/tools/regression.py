"""Local pilot regression only: no device tests, publication or release records."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile


MIGRATION_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = MIGRATION_ROOT.parent / 'ohos-pypi-port'
PORTS = {'aiocsv': '1.4.1', 'acefile': '0.6.14', 'apsw': '3.53.4.0', 'aiohttp': '3.13.1', 'arc4': '0.5.0'}
COMPAT = 'archives/t/typing-extensions/4.16.0'
BASELINES = MIGRATION_ROOT / 'tests/fixtures/historical-wheel-members.json'
# Pin the reviewed legacy templates, never derive expectations from the new wheels.
BASELINES_SHA256 = '6836af5ac65c63d44cf5aacdc327a3179ca5e36b2b99a384df90b172a172e250'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def recipe(name):
    return f'archives/a/{name}/{PORTS[name]}'


def copy_cache(repo, source, target):
    """Copy only pinned inputs, never links, work trees or previously built wheels."""
    require(source.is_dir(), f'cache directory not found: {source}')
    if (source / 'cache').is_dir() and not (source / 'cache').is_symlink():
        source = source / 'cache'
    inputs = []
    for name in PORTS:
        directory = repo / recipe(name)
        inputs.append(json.loads((directory / 'port.json').read_text())['source'])
        config = directory / 'build/build.json'
        if config.is_file():
            inputs.extend(json.loads(config.read_text()).get('resources', {}).values())
    inputs.extend(json.loads((repo / COMPAT / 'compat.json').read_text())['source']['artifacts'])
    copied = []
    for digest in sorted({item['sha256'] for item in inputs}):
        require(re.fullmatch('[0-9a-f]{64}', digest), 'invalid cache digest')
        data = source / digest / 'data'
        if not data.is_file() or data.is_symlink() or data.parent.is_symlink():
            continue
        dest = target / digest / 'data'
        dest.parent.mkdir(parents=True)
        shutil.copyfile(data, dest)
        require(sha256(dest) == digest, f'cache digest mismatch: {data}')
        copied.append(digest)
    return copied


def work_directory(repo, output, out, previous):
    paths = re.findall(r'^Work:[ \t]*(.+)$', output, re.MULTILINE)
    require(len(paths) == 1, 'expected exactly one Work: line')
    work = repo / paths[0].strip()
    require(work.parent == out and work not in previous and work.name != 'cache'
            and work.is_dir() and work.resolve() == work, f'not a fresh work directory: {work}')
    return work


def wheel_in(directory, name, platform):
    require(directory.is_dir() and not directory.is_symlink(), f'missing wheel directory: {directory}')
    wheels = list(directory.glob('*.whl'))
    require(len(wheels) == 1, f'expected one wheel in {directory}, found {wheels}')
    wheel = wheels[0]
    require(wheel.is_file() and not wheel.is_symlink() and wheel.name.startswith(f'{name}-{PORTS[name]}-')
            and wheel.name.endswith(f'-{platform}.whl'), f'unexpected {name} {platform} wheel: {wheel}')
    return wheel


def historical_baselines():
    """Legacy build.sh member_order names and the subset with elf_section_sha256."""
    raw = BASELINES.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BASELINES_SHA256, 'historical baseline digest mismatch')
    baselines = json.loads(raw)
    require(baselines.keys() == PORTS.keys(), 'historical baseline package mismatch')
    for name, version in PORTS.items():
        entry = baselines[name]
        require(entry['version'] == version, f'historical baseline version mismatch: {name} {version}')
        members, elves = entry['members'], entry['elf_members']
        require(len(set(members)) == len(members) and len(set(elves)) == len(elves)
                and elves and set(elves) <= set(members), f'invalid historical paths: {name}')
    return baselines


def inspect_wheel(path, baseline=None):
    elves = {}
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), f'duplicate wheel members: {path}')
        for member in archive.infolist():
            require(member.orig_filename == member.filename, f'truncated wheel member: {member.orig_filename!r}')
            data = archive.read(member)
            if data.startswith(b'\x7fELF'):
                elves[member.filename] = hashlib.sha256(data).hexdigest()
    result = {'path': str(path), 'sha256': sha256(path), 'elf_sha256': elves}
    if baseline is None:
        require(elves, f'no ELF members: {path}')
    else:
        # Compare both sets independently: a non-ELF can replace an ELF at the same path.
        result['path_diff'] = {}
        for key, actual in (('members', set(names)), ('elf_members', set(elves))):
            expected = set(baseline[key])
            result['path_diff'][key] = {'added': sorted(actual - expected), 'missing': sorted(expected - actual)}
    return result


def check_target_wheels(step, name, original, signed):
    """Record both sides before rejecting drift. Matching paths do not imply byte equivalence."""
    baseline = historical_baselines()[name]
    step['baseline'] = {key: baseline[key] for key in ('version', 'source_pr', 'build_sh_sha256')}
    changes = []
    for stage, path in (('unsigned', original), ('signed', signed)):
        step[stage] = inspect_wheel(path, baseline)
        for kind, diff in step[stage]['path_diff'].items():
            if diff['added'] or diff['missing']:
                changes.append(f"{stage} {kind}: added={diff['added']!r}, missing={diff['missing']!r}")
    require(not changes, f'{name} historical path mismatch: ' + '; '.join(changes))
    before, after = step['unsigned']['elf_sha256'], step['signed']['elf_sha256']
    require(before.keys() == after.keys() and all(before[k] != after[k] for k in before),
            'signed copy must replace every ELF and preserve ELF names')


LINK_COUNTS = ('elf_members', 'extensions', 'linked_extensions', 'linked_others')
SQLITE_PLUGIN = 'apsw/sqlite_extra_binaries/testextension.so'


def strict_link(record, library, digest):
    link = record.get('target_link')
    require(isinstance(link, dict) and link.get('status') == 'strict' and link.get('equivalent') is False,
            'expected target_link.status=strict without an equivalence claim')
    info = link.get('library')
    require(isinstance(info, dict) and link.get('path') == str(library) and info.get('sha256') == digest
            and info.get('soname') == library.name and info.get('version') == record['runtime']['version'],
            'target_link library differs from requested runtime')
    return link


def check_strict_build(step, name, work, library, digest):
    path = work / 'local-summary.json'
    require(path.is_file() and not path.is_symlink(), f'missing or unsafe build summary: {path}')
    summary = json.loads(path.read_text(), parse_constant=reject_constant)
    require((summary['mode'], summary['name'], summary['version']) == ('cross', name, PORTS[name]),
            'wrong cross build summary identity')
    link = strict_link(summary, library, digest)
    step['target_link'] = link
    for stage, audit_key, artifact in (('before_sign', 'audit', 'unsigned'), ('after_sign', 'signed_audit', 'signed')):
        audit, wheel = summary[audit_key], step[artifact]
        elves = wheel['elf_sha256']
        # APSW's SQLite plugin is signed, but it is not a CPython extension.
        modules = sorted(p for p in elves if not (name == 'apsw' and p == SQLITE_PLUGIN))
        require(audit['sha256'] == wheel['sha256'] and audit['elf_count'] == len(elves)
                and audit['modules'] == modules, f'{stage}: summary audit does not match wheel')
        stats = link.get(stage)
        require(isinstance(stats, dict) and all(type(stats.get(k)) is int for k in LINK_COUNTS)
                and stats['elf_members'] == len(elves) and stats['extensions'] == stats['linked_extensions'] == len(modules)
                and 0 <= stats['linked_others'] <= len(elves) - len(modules),
                f'{stage}: inconsistent strict target_link statistics: {stats}')
    require(link['before_sign'] == link['after_sign'], 'target_link changed during signing')


class Regression:
    def __init__(self, args, directory):
        self.args = args
        self.directory = directory
        self.builds = directory / 'builds'
        self.summary = {'repo': str(args.repo),
                        'scope': 'local regression only; no device or release verification',
                        'unofficial': True, 'device_tested': False, 'status': 'running', 'steps': []}

    def save(self):
        tmp = self.directory / 'summary.tmp'
        tmp.write_text(json.dumps(self.summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        tmp.replace(self.directory / 'summary.json')

    @contextmanager
    def step(self, name, *arguments):
        log = self.directory / f'{name}.log'
        step = {'name': name, 'status': 'running', 'log': log.name}
        self.summary['steps'].append(step)
        if arguments:
            step['command'] = [sys.executable, '-I', *map(str, arguments)]
            step['stderr'] = f'{name}.stderr.log'
        self.save()
        print(name, flush=True)
        try:
            with log.open('xb') as stdout:
                if arguments:
                    with (self.directory / step['stderr']).open('xb') as stderr:
                        result = subprocess.run(step['command'], cwd=self.args.repo,
                                                stdin=subprocess.DEVNULL,
                                                stdout=stdout, stderr=stderr)
                    step['returncode'] = result.returncode
                    require(result.returncode == 0, f'{name} exited with {result.returncode}')
            yield step, log
            step['status'] = 'passed'
            if not arguments:
                log.write_text(json.dumps(step, indent=2) + '\n')
        except BaseException as exc:
            step.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            if not arguments:
                log.write_text(step['error'] + '\n')
            raise
        finally:
            self.save()

    def build_args(self, path, mode, out):
        args = ['builders/build.py', path, '--mode', mode, '--out', out]
        if mode == 'cross':
            args.extend(['--sdk', self.args.sdk, '--headers', self.args.headers, '--self-sign'])
            if self.args.target_libpython:
                args.extend(['--target-libpython', self.args.target_libpython])
        return args

    def plan(self, name, mode):
        label = f'plan-{mode}-{name}'
        out = self.directory / label
        with self.step(label, *self.build_args(recipe(name), mode, out), '--plan') as (step, log):
            plan = json.loads(log.read_text(), parse_constant=reject_constant)
            require(isinstance(plan, dict) and plan.get('mode') == mode, 'expected a JSON plan for ' + mode)
            port = plan['port']
            require((port['name'], port['version']) == (name, PORTS[name]) and plan['self_sign'] is (mode == 'cross'),
                    'plan resolved the wrong recipe or signing mode')
            if mode == 'cross' and self.args.target_libpython:
                step['target_link'] = strict_link(plan, self.args.target_libpython, self.library_digest)
            require(not out.is_symlink() and (not out.exists() or (out.is_dir() and not any(out.iterdir()))),
                    f'--plan wrote build files to {out}')

    def build(self, name, mode):
        path = COMPAT if name == 'typing-extensions' else recipe(name)
        previous = set(self.builds.iterdir())
        with self.step(f'{mode}-{name}', *self.build_args(path, mode, self.builds)) as (step, log):
            output = log.read_text(errors='replace')
            work = work_directory(self.args.repo, output, self.builds, previous)
            step['work'] = str(work)
            if mode == 'host':
                require(re.match(r'PASS(?:$|:| \(host only\))', output.rstrip().splitlines()[-1]),
                        'missing final host functional PASS')
                if path != COMPAT:
                    step['wheel'] = inspect_wheel(wheel_in(work / 'dist', name, 'linux_x86_64'))
                return
            original = wheel_in(work / 'dist', name, 'ohos_aarch64')
            signed = wheel_in(work / 'dist-signed', name, 'ohos_aarch64')
            require(original.name == signed.name, 'signed wheel name differs from original')
            check_target_wheels(step, name, original, signed)
            if self.args.target_libpython:
                check_strict_build(step, name, work, self.args.target_libpython, self.library_digest)
            after = step['signed']['elf_sha256']
        with self.step(f'check-{name}', 'tools/sign_wheel.py', signed, '--sdk', self.args.sdk,
                       '--check') as (check, log):
            require(f'SDK reports self-sign for all {len(after)} ELF files;' in log.read_text(),
                    'missing or inconsistent SDK self-sign count')
            require(sha256(signed) == step['signed']['sha256'], '--check changed the signed wheel')
            check.update(wheel=str(signed), elf_count=len(after),
                         suffixless=[member for member in after if not Path(member).suffix])
            return check

    def run(self):
        if self.args.target_libpython:
            self.library_digest = sha256(self.args.target_libpython)
        with self.step('validate', 'tools/validate.py', '--spec', self.args.spec, '--strict', '--json') as (_, log):
            report = json.loads(log.read_text())
            require(report['ok'] is True and report['items_checked'] > 0
                    and report['error_count'] == report['warning_count'] == 0, 'strict validation did not pass')
        with self.step('unittest', '-B', '-m', 'unittest', 'discover', '-s', 'tests') as (step, _):
            text = (self.directory / step['stderr']).read_text(errors='replace')
            require(re.search(r'^Ran [1-9]\d* tests? in ', text, re.MULTILINE), 'no unit tests ran')
        for name in PORTS:
            for mode in ('host', 'cross'):
                self.plan(name, mode)
        self.builds.mkdir()
        if self.args.cache:
            with self.step('cache') as (step, _):
                step['copied'] = copy_cache(self.args.repo, self.args.cache, self.builds / 'cache')
        for name in PORTS:
            self.build(name, 'host')
        checked = {name: self.build(name, 'cross') for name in PORTS}
        self.build('typing-extensions', 'host')
        with self.step('totals') as (step, _):
            step['elf_count'] = sum(item['elf_count'] for item in checked.values())
            step['apsw_suffixless'] = len(checked['apsw']['suffixless'])
            step['scope'] = 'Historical target paths and requested link checks; not byte equivalence.'
            if self.args.target_libpython:
                links = [s['target_link'] for s in self.summary['steps'] if s['name'].startswith('cross-')]
                require(len(links) == len(PORTS), 'missing strict cross results')
                step['target_link'] = {'status': 'strict', 'equivalent': False, 'sha256': self.library_digest}
                for stage in ('before_sign', 'after_sign'):
                    step['target_link'][stage] = {k: sum(link[stage][k] for link in links) for k in LINK_COUNTS}
            for name, baseline in historical_baselines().items():
                expected = baseline['elf_members']
                require(checked[name]['elf_count'] == len(expected) and
                        set(checked[name]['suffixless']) == {p for p in expected if not Path(p).suffix},
                        f'{name}: SDK check summary differs from historical ELF paths')


def reject_constant(value):
    raise ValueError(f'invalid JSON constant: {value}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=DEFAULT_REPO,
                        help='target recipe repository (default: sibling ohos-pypi-port)')
    for option in ('spec', 'sdk', 'headers', 'out', 'cache'):
        parser.add_argument('--' + option, type=Path, required=option != 'cache')
    parser.add_argument('--target-libpython', type=Path,
                        help='cross plans and builds only: require strict linkage to this target runtime file')
    args = parser.parse_args()
    for key, path in vars(args).items():
        if path is not None:
            # Do not resolve away symlinks: the builder requires the real library path.
            setattr(args, key, path.absolute() if key == 'target_libpython' else path.resolve())
    for entry in ('builders/build.py', 'tools/validate.py', 'tools/sign_wheel.py'):
        if not (args.repo / entry).is_file():
            parser.error(f'missing target repository entry: {args.repo / entry}')
    for directory in ('archives', 'tests'):
        if not (args.repo / directory).is_dir():
            parser.error(f'missing target repository directory: {args.repo / directory}')
    if args.target_libpython and (not args.target_libpython.is_file()
                                  or args.target_libpython.resolve() != args.target_libpython):
        parser.error('--target-libpython must name a regular file at its real path')
    if args.cache and args.out.is_relative_to(args.cache):
        parser.error('--out must be outside the read-only cache')
    args.out.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='regression-', dir=args.out))
    print(f'Regression: {directory}', flush=True)
    run = Regression(args, directory)
    try:
        run.run()
    except (Exception, KeyboardInterrupt) as exc:
        run.summary.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        run.save()
        print(f"regression failed: {run.summary['error']}", file=sys.stderr)
        return 1
    run.summary['status'] = 'passed'
    run.save()
    print(f'Local regression passed: {directory / "summary.json"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

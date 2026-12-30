"""Run a recipe's functional tests for a built wheel on a real OHOS device through hdc.

Unofficial local check only. Everything installed on the device goes into one fresh temporary
directory through ``pip --target``; only that directory is removed afterwards. The device's
global Python environment is not modified, and nothing is signed or published.

    python -I tools/device_test.py --hdc HDC --target ID --recipe VERSION_DIR --wheel WHEEL
        [--python python3] [--remote-root /data/local/tmp] [--deps DEPS_DIR] [--report REPORT_JSON]
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import time
import zipfile

TIMEOUT = 900
WORK_PREFIX = 'ohos-devtest-'
# Device ids, interpreter names and paths are embedded in device shell commands: plain characters only.
SAFE = re.compile(r'[A-Za-z0-9._/+:-]+')
VERSION_PROBE = 'import sys; print("%d %d %s" % (sys.version_info[0], sys.version_info[1], sys.version.split()[0]))'
HASH_CODE = 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())'
# Reports where each module of the recipe resolves when only the isolated directory is added.
FIND_CODE = ('import importlib.util, json, sys; sys.path.insert(0, sys.argv[1]); find = importlib.util.find_spec; '
             'print(json.dumps({m: (find(m).origin if find(m) else None) for m in sys.argv[2:]}))')
# Runs one test file as __main__ with only the isolated directory added to sys.path.
LAUNCHER = ('import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.argv[0] = sys.argv[2]; del sys.argv[1]; '
            'runpy.run_path(sys.argv[0], run_name="__main__")')
q = shlex.quote


class DeviceTestError(Exception):
    """A failure that ends the run; `stage` names the step that failed."""

    def __init__(self, stage, message):
        super().__init__(message)
        self.stage, self.message = stage, message


def plain(value, what):
    if not SAFE.fullmatch(value) or '..' in value.split('/'):
        raise DeviceTestError('arguments', f'unsafe {what}: {value!r}')
    return value


def normalized(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def tail(text, limit=400):
    return text.strip()[-limit:]


def parse_targets(output):
    targets = []
    for line in output.splitlines():
        words = line.split()
        if words and words[0] != '[Empty]':
            targets.append(words[0])
    return targets


class Device:
    """One device reached through hdc.

    hdc exits 0 even when the remote command fails, so every shell command is followed by an
    echo of the remote exit status behind a random marker. A missing marker counts as failure.
    """

    def __init__(self, hdc, target=None):
        self.hdc, self.target = str(hdc), target
        self.marker = f'__OHOS_DEVTEST_{secrets.token_hex(8)}__'

    def _hdc(self, arguments, timeout=TIMEOUT):
        try:
            done = subprocess.run([self.hdc, *arguments], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise DeviceTestError('hdc', f'hdc timed out: {" ".join(arguments[:3])}') from None
        except OSError as error:
            raise DeviceTestError('hdc', f'cannot run hdc: {error}') from None
        output = (done.stdout + done.stderr).replace('\r', '')
        if done.returncode != 0:
            raise DeviceTestError('hdc', f'hdc exited {done.returncode}: {tail(output)}')
        return output

    def targets(self):
        return parse_targets(self._hdc(['list', 'targets'], 60))

    def send(self, local, remote):
        output = self._hdc(['-t', self.target, 'file', 'send', str(local), remote], 600)
        if '[Fail]' in output:
            raise DeviceTestError('upload', f'sending {Path(local).name} failed: {tail(output)}')

    def shell(self, command, timeout=TIMEOUT, stage='shell'):
        script = f'{command}; rc=$?; echo; echo "{self.marker}$rc"'
        lines = self._hdc(['-t', self.target, 'shell', script], timeout).splitlines()
        found = [i for i, line in enumerate(lines)
                 if re.fullmatch(re.escape(self.marker) + r'\d+', line.strip())]
        if not found:
            raise DeviceTestError(stage, f'remote exit status unknown, command was: {command}\n{tail(chr(10).join(lines))}')
        return int(lines[found[-1]].strip()[len(self.marker):]), '\n'.join(lines[:found[-1]])

    def must(self, command, stage):
        code, output = self.shell(command, stage=stage)
        if code != 0:
            raise DeviceTestError(stage, f'`{command}` exited {code}: {tail(output)}')
        return output


def load_recipe(recipe):
    if not (recipe / 'port.json').is_file() or not (recipe / 'tests').is_dir():
        raise DeviceTestError('arguments', f'not a version directory with port.json and tests/: {recipe}')
    port = json.loads((recipe / 'port.json').read_text(encoding='utf-8'))
    scripts = []
    for command in port['test']['commands']:
        words = shlex.split(command)
        path = Path(words[1][6:]) if len(words) == 2 and words[0] == 'python' and words[1].startswith('tests/') else None
        if path is None or path.is_absolute() or '..' in path.parts or not (recipe / 'tests' / path).is_file():
            raise DeviceTestError('recipe', f'expected an existing "python tests/<file>": {command}')
        scripts.append(words[1])
    files = []
    for path in sorted((recipe / 'tests').rglob('*')):
        if path.is_symlink():
            raise DeviceTestError('recipe', f'link inside tests/: {path}')
        if path.is_file():
            files.append(plain(path.relative_to(recipe).as_posix(), 'test file name'))
    if not scripts:
        raise DeviceTestError('recipe', 'the recipe declares no test command')
    return port, scripts, files


def check_wheel(wheel, port):
    tag = port.get('platform_tag', 'ohos_aarch64')
    parts = wheel.name[:-4].split('-') if wheel.name.endswith('.whl') else []
    if (len(parts) < 5 or normalized(parts[0]) != normalized(port['name']) or parts[1].replace('_', '-') != port['version']
            or parts[-1] != tag):
        raise DeviceTestError('wheel', f'{wheel.name} does not match recipe {port["name"]} {port["version"]} for {tag}')
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata, = [n for n in names if n.endswith('.dist-info/METADATA')]
        info, = [n for n in names if n.endswith('.dist-info/WHEEL')]
        lines = archive.read(metadata).decode().splitlines()
        tags = [line[5:].strip() for line in archive.read(info).decode().splitlines() if line.startswith('Tag:')]
    name = next((line[6:] for line in lines if line.startswith('Name:')), '')
    version = next((line[9:] for line in lines if line.startswith('Version:')), '')
    if (normalized(name) != normalized(port['name']) or version != port['version']
            or not any(item.endswith('-' + tag) for item in tags)):
        raise DeviceTestError('wheel', f'name, version or tag inside {wheel.name} does not match the recipe')
    return {'filename': wheel.name, 'sha256': hashlib.sha256(wheel.read_bytes()).hexdigest(),
            'size': wheel.stat().st_size}


def run(args):
    hdc = args.hdc
    if not (hdc.is_file() and os.access(hdc, os.X_OK)):
        raise DeviceTestError('arguments', f'hdc is not an executable file: {hdc}')
    target = plain(args.target, 'device id') if args.target is not None else None
    python = plain(args.python, 'python')
    remote_root = plain(args.remote_root, 'remote root')
    if not remote_root.startswith('/') or remote_root.endswith('/'):
        raise DeviceTestError('arguments', f'remote root must be an absolute directory path: {remote_root!r}')
    recipe, wheel = args.recipe.resolve(), args.wheel
    port, scripts, test_files = load_recipe(recipe)
    if not wheel.is_file():
        raise DeviceTestError('arguments', f'wheel not found: {wheel}')
    wheel_info = check_wheel(wheel, port)
    if args.deps and not args.deps.is_dir():
        raise DeviceTestError('arguments', f'dependency directory not found: {args.deps}')
    deps = sorted(args.deps.glob('*.whl')) if args.deps else []
    if args.deps and not deps:
        raise DeviceTestError('arguments', f'no wheels in the dependency directory: {args.deps}')
    if args.report and (args.report.exists() or not args.report.parent.is_dir()):
        raise DeviceTestError('arguments', f'the report must be a new file in an existing directory: {args.report}')
    env = port['test'].get('env', {})
    if not isinstance(env, dict) or not all(isinstance(value, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key)
                                            for key, value in env.items()):
        raise DeviceTestError('recipe', 'test.env must map variable names to strings')

    device = Device(hdc)
    targets = device.targets()
    if target is None:
        if len(targets) != 1:
            raise DeviceTestError('device', f'pass --target: expected exactly one device, found {len(targets)} {targets}')
        target = targets[0]
    elif target not in targets:
        raise DeviceTestError('device', f'device {target} is not connected; found {targets}')
    device.target = target
    report = {'tool': 'device_test', 'unofficial': True, 'target': target,
              'recipe': {'name': port['name'], 'version': port['version'], 'path': str(recipe)},
              'wheel': wheel_info, 'deps': [path.name for path in deps], 'tests': [],
              'verdict': 'fail', 'failure': None, 'cleanup': 'not needed'}
    work = f'{remote_root}/{WORK_PREFIX}{port["name"]}-{secrets.token_hex(6)}'
    site = f'{work}/site'
    created = False
    try:
        machine = device.must('uname -m', 'device').strip()
        if machine != 'aarch64':
            raise DeviceTestError('device', f'expected an aarch64 device, got {machine!r}')
        code, output = device.shell(f'{q(python)} -I -c {q(VERSION_PROBE)}', stage='python')
        version = output.strip().splitlines()[-1] if output.strip() else ''
        if code != 0 or not version.startswith('3 12 '):
            raise DeviceTestError('python', f'{python} on the device is not Python 3.12 (reported {version or "nothing"})')
        code, output = device.shell(f'{q(python)} -m pip --version', stage='python')
        if code != 0 or not output.strip():
            raise DeviceTestError('python', f'{python} on the device has no usable pip module')
        report['device'] = {'machine': machine, 'python': version.split()[2], 'pip': output.strip().splitlines()[0]}
        print(f'Device {target}: {machine}, Python {report["device"]["python"]}, wheel {wheel.name}', flush=True)

        # A fresh directory: plain mkdir fails instead of reusing anything that already exists.
        device.must(f'mkdir -p {q(remote_root)}', 'prepare')
        device.must(f'mkdir {q(work)}', 'prepare')
        created = True
        report['remote_work_dir'] = work
        uploads = [(wheel, f'{work}/pkg/{wheel.name}'), *((path, f'{work}/deps/{path.name}') for path in deps)]
        uploads += [(recipe / name, f'{work}/recipe/{name}') for name in test_files]
        device.must('mkdir -p ' + ' '.join(q(path) for path in sorted({remote.rsplit('/', 1)[0] for _, remote in uploads})),
                    'prepare')
        for local, remote in uploads:
            device.send(local, remote)
        code, output = device.shell(f'{q(python)} -I -c {q(HASH_CODE)} {q(uploads[0][1])}', stage='upload')
        if code != 0 or output.strip() != wheel_info['sha256']:
            raise DeviceTestError('upload', 'the wheel received by the device does not match the local file')
        # Offline and isolated: nothing is resolved from an index and no global location is written.
        code, output = device.shell(
            f'{q(python)} -m pip --isolated install --no-index --no-deps --no-cache-dir --disable-pip-version-check '
            f'--target {q(site)} ' + ' '.join(q(remote) for _, remote in uploads[:1 + len(deps)]), stage='install')
        if code != 0:
            raise DeviceTestError('install', f'pip on the device failed:\n{tail(output, 1200)}')
        provides = port.get('provides') or [port['name']]
        code, output = device.shell(f'{q(python)} -I -c {q(FIND_CODE)} {q(site)} ' + ' '.join(map(q, provides)),
                                    stage='isolation')
        try:
            origins = json.loads(output.strip().splitlines()[-1]) if code == 0 else {}
        except ValueError:
            origins = {}
        if code != 0 or set(origins) != set(provides):
            raise DeviceTestError('isolation', f'cannot locate the installed modules on the device:\n{tail(output)}')
        missing = sorted(module for module, origin in origins.items() if origin is None)
        if missing:
            raise DeviceTestError('isolation', f'modules not found in the isolated directory: {missing}')
        outside = {module: origin for module, origin in origins.items()
                   if not str(origin).startswith(site + '/')}
        if outside:
            raise DeviceTestError('isolation', f'modules resolve outside the isolated directory: {outside}')
        report['provides_origins'] = origins

        prefix = f'cd {q(work + "/recipe")} && ' + ''.join(f'export {key}={q(value)} && ' for key, value in env.items())
        for script in scripts:
            started = time.monotonic()
            code, output = device.shell(f'{prefix}{q(python)} -I -c {q(LAUNCHER)} {q(site)} {q(script)}', stage='test')
            report['tests'].append({'command': f'python {script}', 'exit_code': code,
                                    'duration_sec': round(time.monotonic() - started, 1), 'output_tail': tail(output, 2000)})
            print(f'  {"PASS" if code == 0 else "FAIL"} python {script} (exit {code})', flush=True)
        if any(test['exit_code'] for test in report['tests']):
            raise DeviceTestError('test', 'at least one test command failed')
        report['verdict'] = 'pass'
    except DeviceTestError as error:
        report['failure'] = {'stage': error.stage, 'message': error.message}
    finally:
        if created:
            try:
                # Only the directory created above is removed, never anything else.
                if not work.startswith(f'{remote_root}/{WORK_PREFIX}'):
                    raise DeviceTestError('cleanup', f'refusing to remove unexpected path {work}')
                device.must(f'rm -rf {q(work)}', 'cleanup')
                device.must(f'test ! -e {q(work)}', 'cleanup')
                report['cleanup'] = f'removed {work}'
            except DeviceTestError as error:
                report['cleanup'] = f'failed: {error.message}'
                report['verdict'] = 'fail'
                report['failure'] = report['failure'] or {'stage': 'cleanup', 'message': error.message}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--hdc', type=Path, required=True, help='path to the hdc executable')
    parser.add_argument('--target', help='device id from `hdc list targets`; may be omitted only with one device')
    parser.add_argument('--recipe', type=Path, required=True, help='version directory containing port.json and tests/')
    parser.add_argument('--wheel', type=Path, required=True, help='built wheel to test, for example a self-signed copy')
    parser.add_argument('--python', default='python3', help='Python 3.12 interpreter on the device (default: python3)')
    parser.add_argument('--remote-root', default='/data/local/tmp', help='writable directory on the device')
    parser.add_argument('--deps', type=Path, help='local directory of offline dependency wheels, all installed')
    parser.add_argument('--report', type=Path, help='write the summary as JSON to a new file')
    args = parser.parse_args(argv)
    try:
        report = run(args)
    except DeviceTestError as error:
        report = {'tool': 'device_test', 'unofficial': True, 'verdict': 'fail',
                  'failure': {'stage': error.stage, 'message': error.message}}
    if args.report:
        try:
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        except OSError as error:
            print(f'Cannot write the report: {error}', file=sys.stderr)
            report['verdict'] = 'fail'
    if report['failure']:
        print(f'FAIL [{report["failure"]["stage"]}]: {report["failure"]["message"]}', file=sys.stderr)
    print(f'Summary: {report["verdict"].upper()} (unofficial local run, not a verification record)'
          + (f'; report: {args.report}' if args.report else ''))
    return 0 if report['verdict'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())

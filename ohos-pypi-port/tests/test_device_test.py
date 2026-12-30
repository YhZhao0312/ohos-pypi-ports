"""Tests for tools/device_test.py against a mock hdc; no device is involved.

Run from the repository root:

    python -I -m unittest discover -s tests
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('device_test', ROOT / 'tools/device_test.py')
device_test = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(device_test)

# Behaves like hdc for this tool: `list targets`, `-t ID file send LOCAL REMOTE` and
# `-t ID shell SCRIPT`. It runs shell scripts with the host shell and, like the real hdc, exits 0
# whatever the remote exit status was. MOCK_HDC_BIN holds a fake `uname`; MOCK_DEVICES lists the
# connected devices and MOCK_HDC_DROP_MARKER=1 drops the exit marker from every answer.
MOCK_HDC = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import shutil
import subprocess
import sys

arguments = sys.argv[1:]
devices = os.environ.get('MOCK_DEVICES', 'MOCKDEVICE').split()
if arguments == ['list', 'targets']:
    print('[Empty]' if not devices else '\n'.join(devices))
    sys.exit(0)
if len(arguments) < 4 or arguments[0] != '-t' or arguments[1] not in devices:
    print(f'[Fail]unknown device: {arguments[:3]}')
    sys.exit(0)
if arguments[2] == 'file' and arguments[3] == 'send' and len(arguments) == 6:
    local, remote = Path(arguments[4]), Path(arguments[5])
    remote.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(local, remote)
    print(f'[Info]Transfer finish, size:{local.stat().st_size}')
    sys.exit(0)
if arguments[2] != 'shell':
    print('[Fail]unsupported command')
    sys.exit(1)
environment = dict(os.environ, PATH=os.environ.get('MOCK_HDC_BIN', '') + ':/usr/bin:/bin')
done = subprocess.run(['/bin/sh', '-c', ' '.join(arguments[3:])], env=environment,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
lines = done.stdout.splitlines()
if os.environ.get('MOCK_HDC_DROP_MARKER'):
    lines = [line for line in lines if '__OHOS_DEVTEST_' not in line]
print('\n'.join(lines))
sys.exit(0)
'''

PASSING = ('import os, sys\n'
           'import demo\n'
           'assert demo.VALUE == 41\n'
           'assert os.environ["DEMO_MODE"] == "device"\n'
           'assert "/site/demo/__init__.py" in demo.__file__, demo.__file__\n'
           'print("demo works")\n')
WHEEL_TAG = 'cp312-cp312-ohos_aarch64'
# Use the test interpreter unless a separate Python 3.12 with pip is supplied.
HOST_PYTHON = Path(os.environ.get('PORTS_TEST_PYTHON', sys.executable))


def make_wheel(path, name='demo', version='1.0', tag=WHEEL_TAG, modules=None, metadata_version=None):
    files = {f'{name}/__init__.py': b'VALUE = 41\n'} if modules is None else modules
    info = f'{name}-{version}.dist-info'
    files = {**files, f'{info}/METADATA': f'Metadata-Version: 2.1\nName: {name}\n'
             f'Version: {metadata_version or version}\n'.encode(),
             f'{info}/WHEEL': f'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n'.encode()}
    record = ''.join(f'{member},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()},'
                     f'{len(data)}\n' for member, data in files.items())
    with zipfile.ZipFile(path, 'w') as archive:
        for member, data in {**files, f'{info}/RECORD': record.encode()}.items():
            archive.writestr(member, data)
    return path


def executable(path, text):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o755)
    return path


class DeviceTestTests(unittest.TestCase):
    def setUp(self):
        version = subprocess.run([str(HOST_PYTHON), '-I', '-c', 'import sys; print(*sys.version_info[:3])'],
                                 capture_output=True, text=True)
        if version.returncode or not version.stdout.startswith('3 12 '):
            self.skipTest(f'the simulated device needs a Python 3.12 interpreter with pip: {HOST_PYTHON}')
        self.host_version = '.'.join(version.stdout.split())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_dir = self.root / 'hdc-bin'
        bin_dir.mkdir()
        executable(bin_dir / 'uname', '#!/bin/sh\necho "${MOCK_MACHINE:-aarch64}"\n')
        self.hdc = executable(self.root / 'hdc', MOCK_HDC)
        # The "device" interpreter is the host Python; pip is told to accept OHOS wheels.
        self.python = executable(self.root / 'device-python', f'#!{HOST_PYTHON}\n'
                                 'import os, sys\n'
                                 'arguments = sys.argv[1:]\n'
                                 'if "pip" in arguments and "install" in arguments:\n'
                                 '    index = arguments.index("install") + 1\n'
                                 '    arguments[index:index] = ["--platform", "ohos_aarch64", "--only-binary=:all:",\n'
                                 '                              "--python-version", "3.12", "--implementation", "cp",\n'
                                 '                              "--abi", "cp312"]\n'
                                 f'os.execv({str(HOST_PYTHON)!r}, [{str(HOST_PYTHON)!r}, *arguments])\n')
        self.remote = self.root / 'device/data/local/tmp'
        (self.remote / 'other').mkdir(parents=True)
        self.kept = self.remote / 'other/keep.txt'
        self.kept.write_text('not ours')
        self.recipe = self.make_recipe()
        self.wheel = make_wheel(self.root / f'demo-1.0-{WHEEL_TAG}.whl')
        self.report = self.root / 'report.json'

    def make_recipe(self, body=PASSING, provides=('demo',), commands=('python tests/test_demo.py',)):
        recipe = self.root / 'recipe'
        (recipe / 'tests').mkdir(parents=True, exist_ok=True)
        (recipe / 'tests/test_demo.py').write_text(body, encoding='utf-8')
        (recipe / 'port.json').write_text(json.dumps({
            'schema_version': 1, 'kind': 'port', 'name': 'demo', 'version': '1.0',
            'platform_tag': 'ohos_aarch64', 'provides': list(provides),
            'test': {'commands': list(commands), 'env': {'DEMO_MODE': 'device'}}}), encoding='utf-8')
        return recipe

    def run_tool(self, *extra, devices='MOCKDEVICE', machine='aarch64', hdc=None, **environment):
        settings = {'MOCK_DEVICES': devices, 'MOCK_MACHINE': machine, 'MOCK_HDC_BIN': str(self.root / 'hdc-bin'),
                    **environment}
        argv = ['--hdc', str(hdc or self.hdc), '--recipe', str(self.recipe), '--wheel', str(self.wheel),
                '--python', str(self.python), '--remote-root', str(self.remote), *extra]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, settings), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = device_test.main(argv)
        return code, out.getvalue(), err.getvalue()

    def assert_only_own_directory_removed(self):
        self.assertEqual(self.kept.read_text(), 'not ours')
        self.assertEqual([path.name for path in self.remote.iterdir()], ['other'])

    def test_pass_with_unique_device_deps_and_report(self):
        deps = self.root / 'deps'
        deps.mkdir()
        make_wheel(deps / 'helper-1.0-py3-none-any.whl', name='helper', tag='py3-none-any',
                   modules={'helper/__init__.py': b'NAME = "helper"\n'})
        self.make_recipe(body=PASSING + 'import helper\nassert helper.NAME == "helper"\n')
        code, out, err = self.run_tool('--deps', str(deps), '--report', str(self.report))
        self.assertEqual(code, 0, err)
        self.assertIn('PASS python tests/test_demo.py (exit 0)', out)
        self.assertIn('Summary: PASS', out)
        report = json.loads(self.report.read_text(encoding='utf-8'))
        self.assertEqual((report['verdict'], report['deps'], report['tests'][0]['exit_code']),
                         ('pass', ['helper-1.0-py3-none-any.whl'], 0))
        self.assertEqual(report['device']['python'], self.host_version)
        self.assertTrue(report['provides_origins']['demo'].startswith(report['remote_work_dir'] + '/site/'))
        self.assertTrue(report['cleanup'].startswith('removed '))
        self.assert_only_own_directory_removed()

    def test_device_selection(self):
        code, out, err = self.run_tool(devices='')
        self.assertEqual((code, 'FAIL [device]: pass --target: expected exactly one device, found 0 []' in err),
                         (1, True))
        code, out, err = self.run_tool(devices='DEV1 DEV2')
        self.assertEqual(code, 1)
        self.assertIn('found 2', err)
        code, out, err = self.run_tool('--target', 'DEV2', devices='DEV1 DEV2')
        self.assertEqual((code, 'Summary: PASS' in out), (0, True), err)
        code, out, err = self.run_tool('--target', 'DEV9', devices='DEV1 DEV2')
        self.assertEqual(code, 1)
        self.assertIn('is not connected', err)

    def test_unsafe_or_unusable_arguments(self):
        bad_dep_dir = self.root / 'empty-deps'
        bad_dep_dir.mkdir()
        not_hdc = self.root / 'not-hdc'
        not_hdc.write_text('#!/bin/sh\n')
        cases = [('--remote-root', str(self.remote) + '/..'), ('--remote-root', 'data/local/tmp'),
                 ('--remote-root', str(self.remote) + '/'), ('--python', '/bin/py thon'),
                 ('--python', 'python3;id'), ('--target', 'DEV;id'), ('--report', str(self.kept)),
                 ('--deps', str(bad_dep_dir)), ('--wheel', str(self.root / 'missing.whl')),
                 ('--recipe', str(self.root))]
        for case in cases:
            with self.subTest(case=case):
                code, out, err = self.run_tool(*case)
                self.assertEqual(code, 1)
                self.assertIn('FAIL [arguments]', err)
        code, out, err = self.run_tool(hdc=not_hdc)
        self.assertEqual(code, 1)
        self.assertIn('FAIL [arguments]', err)

    def test_wheel_and_recipe_identity(self):
        # The file name stays valid in every variant, so the archive contents are checked as well.
        variants = [make_wheel(self.root / 'v1.whl', version='2.0'),
                    make_wheel(self.root / 'v2.whl', metadata_version='9.9'),
                    make_wheel(self.root / 'v3.whl', tag='cp312-cp312-linux_x86_64')]
        for variant in variants:
            shutil.copyfile(variant, self.wheel)
            with self.subTest(variant=variant.name):
                code, out, err = self.run_tool()
                self.assertEqual(code, 1)
                self.assertIn('FAIL [wheel]', err)
        make_wheel(self.wheel)
        self.make_recipe(commands=('bash tests/test_demo.py',))
        code, out, err = self.run_tool()
        self.assertIn('FAIL [recipe]', err)
        self.make_recipe(commands=('python tests/missing.py',))
        code, out, err = self.run_tool()
        self.assertIn('FAIL [recipe]', err)

    def test_remote_failures_are_not_reported_as_success(self):
        self.make_recipe(body='import sys\nprint("__OHOS_DEVTEST_deadbeef__0")\nsys.exit(3)\n')
        code, out, err = self.run_tool('--report', str(self.report))
        self.assertEqual(code, 1)
        self.assertIn('FAIL python tests/test_demo.py (exit 3)', out)
        self.assertIn('FAIL [test]', err)
        report = json.loads(self.report.read_text(encoding='utf-8'))
        self.assertEqual((report['verdict'], report['tests'][0]['exit_code']), ('fail', 3))
        self.assertTrue(report['cleanup'].startswith('removed '))
        self.assert_only_own_directory_removed()

    def test_missing_exit_marker_is_a_failure(self):
        code, out, err = self.run_tool(MOCK_HDC_DROP_MARKER='1')
        self.assertEqual(code, 1)
        self.assertIn('remote exit status unknown', err)
        self.assert_only_own_directory_removed()

    def test_wrong_device_or_python(self):
        code, out, err = self.run_tool(machine='x86_64')
        self.assertEqual(code, 1)
        self.assertIn('expected an aarch64 device', err)
        old = executable(self.root / 'old-python', f'#!{HOST_PYTHON}\n'
                         f'import sys\nif {device_test.VERSION_PROBE!r} in sys.argv:\n'
                         '    print("3 11 3.11.9")\n    sys.exit(0)\n'
                         f'os.execv({str(HOST_PYTHON)!r}, [{str(HOST_PYTHON)!r}, *sys.argv[1:]])\n')
        self.python = old
        code, out, err = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn('not Python 3.12', err)
        self.assert_only_own_directory_removed()

    def test_modules_outside_the_isolated_directory_are_rejected(self):
        for provides in (('json',), ('missing',)):
            with self.subTest(provides=provides):
                self.make_recipe(provides=provides)
                code, out, err = self.run_tool()
                self.assertEqual(code, 1)
                self.assertIn('FAIL [isolation]', err)
        self.assert_only_own_directory_removed()

    def test_command_line_in_isolated_mode(self):
        environment = {**os.environ, 'MOCK_DEVICES': 'MOCKDEVICE', 'MOCK_MACHINE': 'aarch64',
                       'MOCK_HDC_BIN': str(self.root / 'hdc-bin')}
        completed = subprocess.run([sys.executable, '-I', str(ROOT / 'tools/device_test.py'),
                                    '--hdc', str(self.hdc), '--recipe', str(self.recipe), '--wheel', str(self.wheel),
                                    '--python', str(self.python), '--remote-root', str(self.remote),
                                    '--report', str(self.report)], env=environment, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('Summary: PASS', completed.stdout)
        self.assert_only_own_directory_removed()


if __name__ == '__main__':
    unittest.main()

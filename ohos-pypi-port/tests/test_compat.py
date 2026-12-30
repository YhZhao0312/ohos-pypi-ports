"""Offline tests for the host-only compat backend."""
from functools import partial
import hashlib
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
sys.path.insert(0, str(ROOT / 'builders'))
from backends import compat

RECIPE = ROOT / 'archives/t/typing-extensions/4.16.0'
API = 'https://pypi.org/pypi/typing-extensions/4.16.0/json'


def response(url, data):
    stream = io.BytesIO(data)
    stream.url = url
    return stream


class CompatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cache = root / 'cache'
        self.work = root / 'work'
        self.work.mkdir()
        self.recipe = root / 'recipe'
        (self.recipe / 'tests').mkdir(parents=True)
        self.script = self.recipe / 'tests/check.py'
        self.script.write_text('raise AssertionError("unexpected test")')
        self.port = json.loads((RECIPE / 'compat.json').read_text())
        self.plan = {'port': self.port, 'commands': ['python tests/check.py'], 'mode': 'host'}
        self.artifact, = self.port['source']['artifacts']
        self.url = 'https://files.pythonhosted.org/packages/test/' + self.artifact['filename']
        self.urlopen = self.enterContext(mock.patch.object(compat.urllib.request, 'urlopen'))

    def run_plan(self):
        compat.verify_compat(self.recipe, self.plan, self.work, self.cache)

    def release(self):
        item = {'filename': self.artifact['filename'], 'digests': {'sha256': self.artifact['sha256']},
                'packagetype': 'bdist_wheel', 'url': self.url}
        return {'info': {'name': 'typing_extensions', 'version': '4.16.0'}, 'urls': [item]}

    def wheel(self, files):
        stem = 'typing_extensions-4.16.0.dist-info/'
        files = {stem + 'WHEEL': 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
                 stem + 'METADATA': 'Metadata-Version: 2.1\nName: typing-extensions\nVersion: 4.16.0\n',
                 **files}
        files[stem + 'RECORD'] = ''.join(f'{name},,\n' for name in [*files, stem + 'RECORD'])
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        self.artifact['sha256'] = hashlib.sha256(data.getvalue()).hexdigest()
        self.urlopen.side_effect = [response(API, json.dumps(self.release()).encode()),
                                    response(self.url, data.getvalue())]

    def test_release_must_match_pin(self):
        for field, value in [('filename', 'other.whl'), ('digests', {'sha256': '0' * 64}),
                             ('url', 'https://example.org/' + self.artifact['filename'])]:
            with self.subTest(field=field):
                release = self.release()
                release['urls'][0][field] = value
                self.urlopen.return_value = response(API, json.dumps(release).encode())
                with self.assertRaisesRegex(ValueError, 'PyPI'):
                    self.run_plan()
                self.urlopen.assert_called_once_with(API, timeout=60)
                self.urlopen.reset_mock()

    def test_download_mismatch_not_cached(self):
        self.urlopen.side_effect = [response(API, json.dumps(self.release()).encode()),
                                    response(self.url, b'corrupt')]
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.run_plan()
        self.assertFalse((self.cache / self.artifact['sha256'] / 'data').exists())

    def test_cache_rechecked_without_network(self):
        cached = self.cache / self.artifact['sha256'] / 'data'
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.run_plan()
        self.urlopen.assert_not_called()

    def test_reject_native_payload(self):
        self.wheel({'hidden': b'\x7fELF'})
        with self.assertRaisesRegex(ValueError, 'native wheel member'):
            self.run_plan()

    def test_only_host_python_scripts(self):
        (self.recipe / 'tests/link.py').symlink_to(self.script)
        for commands in ([], ['sh tests/check.py'], ['python -c pass'], ['python tests/../check.py'],
                         ['python tests/link.py'], ['python tests/check.py; true']):
            with self.subTest(commands=commands), self.assertRaises(ValueError):
                self.plan['commands'] = commands
                self.run_plan()
        self.plan.update(mode='ohos', commands=['python tests/check.py'])
        with self.assertRaisesRegex(ValueError, 'host-only'):
            self.run_plan()
        self.urlopen.assert_not_called()

    @unittest.skipUnless(shutil.which('bwrap'), 'requires bubblewrap')
    def test_filtered_command_and_sandbox(self):
        self.wheel({'typing_extensions.py': 'marker = 42'})
        self.port['test']['commands'] = ['python tests/ignored.py']
        self.script.write_text('''\
import os, socket, sys, typing_extensions
from pathlib import Path
assert typing_extensions.marker == 42
assert not any('site-packages' in path for path in sys.path)
assert 'COMPAT_TEST_SECRET' not in os.environ
assert not Path.home().joinpath('.netrc').exists()
assert not (set(name for _, name in socket.if_nameindex()) - {'lo'})
assert Path('tests/check.py').is_file()
''')
        with mock.patch.dict(os.environ, COMPAT_TEST_SECRET='not-for-tests'):
            self.run_plan()
        self.assertEqual(self.urlopen.call_args_list, [mock.call(API, timeout=60), mock.call(self.url, timeout=60)])
        self.assertTrue((self.work / 'installed/typing_extensions.py').is_file())

    @unittest.skipUnless(shutil.which('bwrap'), 'requires bubblewrap')
    def test_missing_module_cannot_fall_back_to_host(self):
        self.wheel({'other.py': ''})
        self.script.write_text('pass')
        capture = partial(subprocess.run, capture_output=True, text=True)
        with mock.patch.object(compat.subprocess, 'run', capture):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                self.run_plan()
        self.assertIn("ModuleNotFoundError: No module named 'typing_extensions'", failure.exception.stderr)


if __name__ == '__main__':
    unittest.main()

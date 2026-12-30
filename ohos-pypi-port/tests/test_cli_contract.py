"""Exercise the offline plan CLI exactly as invoked from the project root."""
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AIOCSV = 'archives/a/aiocsv/1.4.1'


# Every case plans through builders/build.py in host mode, which exists only on a Linux x86_64 build host.
@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'x86_64', '需要 Linux x86_64 构建主机')
class CliContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / 'out'

    def invoke(self, *args):
        result = subprocess.run(
            [sys.executable, '-I', 'builders/build.py', *args, '--plan', '--out', self.out],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertFalse(self.out.exists(), f'--plan created --out: {result.args}')
        return result

    def plan(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Parse all of stdout: a banner or a second document breaks CLI consumers.
        plan = json.loads(result.stdout)
        self.assertIsInstance(plan, dict)
        return plan

    def check_recipe(self, directory, kind='port'):
        name, version = Path(directory).parts[-2:]
        positional = self.plan(directory)
        named = self.plan('--package', name, '--version', version)
        self.assertEqual(positional, named)
        self.assertEqual(positional['mode'], 'host')
        self.assertEqual(positional['kind'], kind)
        self.assertEqual(positional['port']['name'], name)
        self.assertEqual(positional['port']['version'], version)

    def check_error(self, pattern, *args):
        result = self.invoke(*args)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, '')
        self.assertNotIn('Traceback', result.stderr)
        self.assertRegex(result.stderr, pattern)

    def test_acefile_plan(self):
        self.check_recipe('archives/a/acefile/0.6.14')

    def test_aiocsv_plan(self):
        self.check_recipe(AIOCSV)

    def test_aiohttp_plan(self):
        self.check_recipe('archives/a/aiohttp/3.13.1')

    def test_apsw_plan(self):
        self.check_recipe('archives/a/apsw/3.53.4.0')

    def test_typing_extensions_plan(self):
        self.check_recipe('archives/t/typing-extensions/4.16.0', 'compat')

    def test_missing_recipe(self):
        self.check_error(r'--package.*--version')

    def test_missing_package(self):
        self.check_error('--package', '--version', '1.4.1')

    def test_missing_version(self):
        self.check_error('--version', '--package', 'aiocsv')

    def test_invalid_version(self):
        self.check_error(r'(?i)invalid version', '--package', 'aiocsv', '--version', 'not-a-version')

    def test_unavailable_version(self):
        self.check_error(r'99\.99\.99', '--package', 'aiocsv', '--version', '99.99.99')

    def test_explicit_missing_registry(self):
        missing = self.out.parent / 'missing-runtimes.json'
        self.check_error(r'registry.*missing-runtimes\.json', AIOCSV, '--registry', missing)

    def test_host_rejects_self_sign(self):
        self.check_error(r'--self-sign.*cross', AIOCSV, '--mode', 'host', '--self-sign')


if __name__ == '__main__':
    unittest.main()

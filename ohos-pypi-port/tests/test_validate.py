"""Exercise the validation CLI without requiring a spec checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


VALIDATE = Path(__file__).resolve().parents[1] / 'tools/validate.py'
PROBE = """\
import json
from pathlib import Path
import sys

view = Path(sys.argv[2])
print(json.dumps({
    'executable': sys.executable,
    'isolated': sys.flags.isolated,
    'args': sys.argv[1:],
    'archives': str((view / 'packages').resolve(strict=True)),
}))
print('validator diagnostic', file=sys.stderr)
sys.exit(1 if '--strict' in sys.argv else 0)
"""


class ValidateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.spec = self.root / 'local spec'
        (self.spec / 'tools').mkdir(parents=True)
        (self.spec / 'tools/validate').write_text(PROBE)
        self.repo = self.root / 'repo'
        (self.repo / 'archives').mkdir(parents=True)
        self.env = os.environ.copy()
        self.env.pop('SPEC', None)

    def invoke(self, *args, script=VALIDATE):
        return subprocess.run([sys.executable, '-I', script, *args], cwd=self.root,
                              env=self.env, text=True, capture_output=True)

    def check_probe(self, result, code, *options):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stderr, 'validator diagnostic\n')
        report = json.loads(result.stdout)
        self.assertEqual(report['executable'], sys.executable)
        self.assertEqual(report['isolated'], 1)
        self.assertEqual(report['archives'], str(self.repo / 'archives'))
        view = Path(report['args'][1])
        self.assertEqual(report['args'], ['--repo', str(view), *options])
        self.assertFalse(view.exists())

    def test_explicit_paths_flags_and_cleanup_on_failure(self):
        self.env['SPEC'] = 'unused'
        runtimes = self.repo / 'builders/runtimes.json'
        runtimes.parent.mkdir()
        runtimes.write_text('{}')
        existing = self.repo / 'packages'
        existing.write_text('keep')
        build = self.repo / 'archives/a/example/1/build/build.json'
        build.parent.mkdir(parents=True)
        build.write_text('not parsed by this wrapper')
        result = self.invoke('--spec', self.spec.name, '--repo', self.repo.name, '--strict', '--json')
        self.check_probe(result, 1, '--runtimes', str(runtimes), '--strict', '--json')
        self.assertEqual(existing.read_text(), 'keep')
        self.assertEqual(build.read_text(), 'not parsed by this wrapper')
        self.assertEqual(runtimes.read_text(), '{}')

    def test_spec_environment_and_default_repo(self):
        self.env['SPEC'] = str(self.spec)
        script = self.repo / 'tools/validate.py'
        script.parent.mkdir()
        shutil.copyfile(VALIDATE, script)
        self.check_probe(self.invoke(script=script), 0)
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), ['archives', 'tools'])

    def test_missing_inputs(self):
        for args, message in [
            ([], '--spec'),
            (['--spec', 'missing'], 'tools/validate'),
            (['--spec', self.spec, '--repo', self.root], 'archives'),
        ]:
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()

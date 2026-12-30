"""Exercise the static preview using only synthetic, local legacy trees."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / 'tools/migrate.py'
PYTHON = sys.executable
if importlib.util.find_spec('yaml') is None and Path('/usr/bin/python3').is_file():
    PYTHON = '/usr/bin/python3'
MANIFEST = f'''software: My_Demo
version: 1.20
status: built
source:
  kind: sdist
  url: https://example.org/demo.tar.gz
  sha256: {'1' * 64}
build:
  system: setuptools
  dependencies: [wheel]
patches_applied: []
replay:
  expected_artifact:
    wheel_filename: my_demo-1.20-cp312-cp312-ohos_aarch64.whl
'''


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if subprocess.run([PYTHON, '-I', '-c', 'import yaml'], capture_output=True).returncode:
            raise unittest.SkipTest('static migration requires PyYAML 6')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tool = self.root / 'migration/tools/migrate.py'
        self.tool.parent.mkdir(parents=True)
        shutil.copyfile(TOOL, self.tool)
        self.legacy = self.root / 'old tree'
        self.manifest = self.legacy / 'build/manifest.yaml'
        self.script = self.legacy / 'build/build.sh'
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(MANIFEST)
        self.marker = self.root / 'executed'
        self.script.write_text(f'#!/bin/sh\ntouch "{self.marker}"\nPACKAGE=My_Demo\nVERSION="1.20"\n')
        self.script.chmod(0o755)
        self.out = self.root / 'preview'

    def invoke(self, code=0, out=None, extra=()):
        dest = out or self.out
        result = subprocess.run([PYTHON, '-I', self.tool, self.legacy, '--out', dest, *extra],
                                cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertFalse(self.marker.exists())
        if code != 2:
            report = json.loads((dest / 'review.json').read_text())
            self.assertIs(report['validated'], False)
            self.assertEqual(report['status'], 'blocked' if code else 'needs_review')
            return json.loads((dest / 'port.json').read_text()), report

    def test_deterministic_static_mapping(self):
        self.script.write_text(self.script.read_text() + '    source=Path(sysconfig)\nmakedepends=()\n')
        port, report = self.invoke()
        self.assertEqual((port['name'], port['version']), ('my-demo', '1.20'))
        self.assertEqual(port['source']['sha256'], '1' * 64)
        self.assertEqual(port['ecosystem'], {'name': 'python', 'backend': 'setuptools', 'abi': 'cp'})
        self.assertEqual(port['platform_tag'], 'ohos_aarch64')
        self.assertEqual(port['requirements'], {'build': ['wheel']})
        self.assertNotIn('test', port)
        self.assertNotIn('migration', port)
        self.assertIn('difference', [i['code'] for i in report['review']])
        second = self.root / 'second'
        self.invoke(out=second)
        for file in self.out.iterdir():
            self.assertEqual(file.read_bytes(), (second / file.name).read_bytes())

    def test_patch_order_and_extra_resources(self):
        patches = self.legacy / 'patches/src'
        patches.mkdir(parents=True)
        for name in ('002-b', '001-a', 'unlisted'):
            (patches / (name + '.patch')).write_bytes(name.encode() + b'\r\n')
        order = ['patches/src/002-b.patch', 'patches/src/001-a.patch']
        self.manifest.write_text(MANIFEST.replace('patches_applied: []', 'patches_applied: ' + json.dumps(order)))
        self.script.write_text('PATCHES=(' + ' '.join(order) + ')\nfetch https://example.org/other.zip\n')
        port, report = self.invoke()
        self.assertEqual([p['file'] for p in port['patches']], ['patches/0001-b.patch', 'patches/0002-a.patch'])
        for legacy, patch in zip(order, port['patches']):
            original = (self.legacy / legacy).read_bytes()
            self.assertEqual((self.out / patch['file']).read_bytes(), original)
            self.assertEqual(patch['sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(report['resource_hints'][0]['line'], 2)
        self.assertIn('unlisted', [i['code'] for i in report['review']])

    def test_unsupported_crate_flat_snapshot(self):
        (self.legacy / 'build_manifest.yaml').write_text(MANIFEST.replace('kind: sdist', 'kind: crate'))
        (self.legacy / 'build_build.sh').write_text('SOURCE_KIND=crate\n')
        port, report = self.invoke(1, extra=['--flat'])
        self.assertNotIn('source', port)
        self.assertEqual(report['legacy']['source']['kind'], 'crate')
        self.assertTrue(any(i['field'] == 'source.kind' and i['blocking'] for i in report['review']))

    def test_conflicting_literals_and_duplicate_yaml(self):
        self.manifest.write_text(MANIFEST + 'version: 2.0\n')
        self.script.write_text(self.script.read_text() + 'PACKAGE=other\nSOURCE_SHA256=bad\n')
        port, report = self.invoke(1)
        self.assertFalse({'version', 'name', 'source'} & port.keys())
        self.assertTrue({'duplicate', 'conflict'} <= {i['code'] for i in report['review']})

    def test_dynamic_assignment_and_missing_files(self):
        self.script.write_text(f'VERSION=$(touch "{self.marker}")\n')
        port, report = self.invoke(1)
        self.assertNotIn('version', port)
        self.assertIn('dynamic', [i['code'] for i in report['review']])
        self.script.unlink()
        self.manifest.write_text('software: demo\npatches_applied: [patches/../../outside.patch]\n')
        port, report = self.invoke(1, self.root / 'missing')
        self.assertNotIn('patches', port)
        self.assertIn('build/build.sh', [i['field'] for i in report['review'] if i['blocking']])

    def test_unsafe_yaml_rejected_before_writing(self):
        for content in [f'x: !!python/object/apply:os.system ["touch {self.marker}"]',
                        'x: &x [*x]', 'x: [', 'x: ' + '[' * 50 + ']' * 50, 'x: 1\n---\ny: 2']:
            with self.subTest(content=content):
                self.manifest.write_text(content)
                self.invoke(2)
                self.assertFalse(self.out.exists())

    def test_no_overwrite_or_archive_alias(self):
        archives = self.root / 'ohos-pypi-port/archives'
        archives.mkdir(parents=True)
        alias = self.root / 'alias'
        alias.symlink_to(archives, target_is_directory=True)
        for out in (archives / 'new', alias / 'new', self.legacy / 'new', self.root):
            self.invoke(2, out)
        self.assertEqual(list(archives.iterdir()), [])
        self.assertFalse((self.legacy / 'new').exists())

    def test_explicit_target_protects_archives(self):
        repo = self.root / 'separate project'
        archives = repo / 'archives'
        archives.mkdir(parents=True)
        self.invoke(2, archives / 'candidate', extra=['--repo', repo])
        self.assertEqual(list(archives.iterdir()), [])

    def test_symlink_patch_rejected(self):
        folder = self.legacy / 'patches'
        folder.mkdir()
        (folder / 'read.patch').symlink_to(self.tool)
        self.invoke(2)
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()

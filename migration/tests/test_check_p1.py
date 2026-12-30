"""Offline P1 QA fixtures. Never enumerate or run the shared archives."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('check_p1', ROOT / 'tools/check_p1.py')
qa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(qa)


def write_json(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')


def fixture(root, name, backend='setuptools', version='1.0', languages=('c', 'python'), blocked=False):
    directory = root / 'archives' / name[0] / name / version
    (directory / 'tests').mkdir(parents=True)
    write_json(directory.parent / 'package.json', {'name': name, 'languages': languages})
    (directory / 'tests/test_sample.py').write_text('raise AssertionError("must not run")\n')
    data = {'schema_version': 1, 'kind': 'port', 'name': name, 'version': version,
            'platform_tag': 'ohos_aarch64', 'provides': ['example'],
            'source': {'type': 'sdist', 'url': 'https://example.invalid/file.tar.gz', 'sha256': 'a' * 64},
            'ecosystem': {'name': 'python', 'backend': backend},
            'requirements': {'build': [], 'run': [], 'host': []}, 'patches': [],
            'migration': {'from_repo': 'example/' + name, 'legacy_status': 'built',
                          'legacy_path': 'build/manifest.yaml', 'migrated_at': '2026-12-29'},
            'notes': 'https://example.invalid/pull/1', 'test': {'commands': ['python tests/test_sample.py']}}
    if blocked:
        data['blockers'] = [{'reason': '等待依赖', 'upstream_issue': None}]
    write_json(directory / 'port.json', data)
    return directory, data


def process(code, stdout='', stderr=''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def success(port):
    return {'port': port, 'kind': port['kind'], 'mode': 'host', 'self_sign': False,
            'commands': port['test']['commands']}


# test_real_public_cli_offline_in_isolated_tree runs the checked-in builders/build.py in host
# mode, which exists only on a Linux x86_64 build host.
@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'x86_64', '需要 Linux x86_64 构建主机')
class P1Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / 'archives').mkdir()

    def representatives(self, blocked=False):
        fixture(self.root, 'abess', 'scikit-build-core', languages=['c++'], blocked=blocked)
        fixture(self.root, 'meson-example', 'meson-python', blocked=blocked)
        fixture(self.root, 'rust-example', 'maturin', languages=['rust'], blocked=blocked)
        fixture(self.root, 'tiny-c')

    def test_real_public_cli_offline_in_isolated_tree(self):
        # Exercise the checked-in CLI, not its internals or the live recipes.
        repo = Path(os.environ.get('PORTS_REPO', qa.DEFAULT_REPO))
        shutil.copytree(repo / 'builders', self.root / 'builders', ignore=shutil.ignore_patterns('__pycache__'))
        self.representatives(blocked=True)
        fixture(self.root, 'tiny-c', version='2.0')
        for name in qa.BASELINE:
            fixture(self.root, name)
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result = subprocess.run([sys.executable, '-I', '-B', qa.__file__, '--repo', self.root,
                                 '--expect', 'tiny-c==2.0'], cwd=ROOT, text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual(report['counts'], {'packages': 4, 'versions': 5, 'passed': 2, 'blocked': 3,
                                            'failed': 0, 'missing': 0, 'evidence_incomplete': 0})
        for item in report['items']:
            self.assertNotIn(item['name'], qa.BASELINE)
            self.assertEqual(item['command'][:8], [sys.executable, '-I', '-B', 'builders/build.py',
                                                    item['path'], '--mode', 'host', '--plan'])
            self.assertEqual(item['migration']['from_repo'], 'example/' + item['name'])
            self.assertEqual(item['source']['sha256'], 'a' * 64)
            self.assertIn('tests/test_sample.py', item['test_files'])
            if item['blockers']:
                self.assertEqual((item['returncode'], item['stdout']), (1, ''))
                self.assertIn('等待依赖', item['stderr'])
            else:
                self.assertEqual((item['returncode'], item['stderr']), (0, ''))
                self.assertEqual(json.loads(item['stdout'])['port']['version'], item['version'])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        self.assertFalse((self.root / 'out').exists())

    def test_empty_and_partial_coverage_never_pass(self):
        with mock.patch.object(qa.subprocess, 'run') as run:
            for name in qa.BASELINE:
                fixture(self.root, name)
            report = qa.audit(self.root)
            run.assert_not_called()
            self.assertEqual(report['status'], 'incomplete')
            self.assertEqual(report['missing'], list(qa.GROUPS))
            _, port = fixture(self.root, 'tiny-c')
            run.return_value = process(0, json.dumps(success(port)))
            report = qa.audit(self.root, ['tiny-c==2.0', 'not-here'])
            self.assertEqual(report['counts']['passed'], 1)
            self.assertEqual(report['status'], 'incomplete')
            self.assertCountEqual(report['missing'], ['abess', 'meson', 'rust', 'tiny-c==2.0', 'not-here'])

    def test_complete_plans_only_pass_when_all_expected_present(self):
        self.representatives()

        def preview(cmd, **kwargs):
            manifest = self.root / cmd[4] / 'port.json'
            return process(0, json.dumps(success(json.loads(manifest.read_text()))))

        with mock.patch.object(qa.subprocess, 'run', side_effect=preview):
            self.assertEqual(qa.audit(self.root)['status'], 'passed')
            self.assertEqual(qa.audit(self.root, ['tiny-c==2.0'])['status'], 'incomplete')
            (self.root / 'archives/o/orphan').mkdir(parents=True)
            self.assertTrue(qa.audit(self.root)['discovery_errors'])

    def test_data_and_diagnostic_must_agree(self):
        _, port = fixture(self.root, 'example', 'meson-python', blocked=True)
        error = f"build: cannot plan example: blockers: {port['blockers']}\n"
        self.assertEqual(qa.classify(process(1, stderr=error), port)[0], 'blocked')
        for result in (process(2, stderr=error), process(1, 'banner', error), process(-9, stderr=error),
                       process(1, stderr='Traceback\n' + error), process(1, stderr='build: unrelated'),
                       process(1, stderr=error.replace('example', 'other')), process(0, json.dumps(success(port)))):
            with self.subTest(result=result):
                self.assertEqual(qa.classify(result, port)[0], 'failed')
        del port['blockers']
        self.assertEqual(qa.classify(process(1, stderr=error), port)[0], 'failed')
        unsupported = process(1, stderr='build: only setuptools without a custom script or cross_file is supported\n')
        self.assertEqual(qa.classify(unsupported, port)[0], 'failed')

    def test_missing_dependency_and_tool_diagnostics(self):
        _, port = fixture(self.root, 'example', 'maturin')
        marker = "pybind11>=2.8.0,<3; python_version < '3.14'"
        port['requirements'].update(build=[marker, 'pybind11'], run=['numpy>=2'])
        for reason in (f'missing build dependency: {marker}', 'missing build dependency: pybind11',
                       'missing run dependency: numpy>=2', 'missing PEP 517 dependency: maturin',
                       'missing PEP 517 dependency: build', 'missing build tool on sandbox PATH: cargo'):
            with self.subTest(reason=reason):
                error = f'build: {reason}\n'
                self.assertEqual(qa.classify(process(1, stderr=error), port), ('blocked', reason))
                for result in (process(2, stderr=error), process(1, 'banner', error), process(0, stderr=error),
                               process(1, stderr='Traceback\n' + error), process(1, stderr=error + 'error\n')):
                    self.assertEqual(qa.classify(result, port)[0], 'failed')

    def test_unknown_or_mismatched_diagnostics_fail(self):
        _, port = fixture(self.root, 'example', 'maturin')
        port['requirements']['build'] = ['pybind11']
        for reason in ('missing build dependency: unrelated', 'missing build dependency: pybind11 (error)',
                       'missing run dependency: pybind11', 'missing PEP 517 dependency: meson-python',
                       'missing build tool on sandbox PATH: ../cargo', 'missing build tool on sandbox PATH: ',
                       'missing build tool on sandbox PATH: cargo failed', 'missing file: tests/test_bad.py',
                       'unsatisfied build dependency: pybind11 (installed 1)', 'missing dependency: pybind11',
                       'only sdist sources are supported', 'blockers and Conan host requirements are not supported'):
            with self.subTest(reason=reason):
                self.assertEqual(qa.classify(process(1, stderr=f'build: {reason}\n'), port)[0], 'failed')

    def test_missing_coverage_and_blocked_cli_are_nonzero(self):
        self.representatives()
        error = 'build: missing PEP 517 dependency: build\n'
        with mock.patch.object(qa, 'DEFAULT_REPO', self.root), mock.patch('builtins.print') as output, \
                mock.patch.object(qa.subprocess, 'run', return_value=process(1, stderr=error)):
            for args, code, status in (([], 3, 'blocked'), (['--expect', 'absent'], 1, 'incomplete')):
                with self.subTest(args=args), mock.patch.object(sys, 'argv', ['check_p1.py', *args]):
                    self.assertEqual(qa.main(), code)
                    report = json.loads(output.call_args.args[0])
                    self.assertEqual(report['status'], status)
                    self.assertEqual(report['counts']['blocked'], 4)
                    self.assertEqual(report['counts']['passed'], 0)

    def test_bad_success_and_timeout_are_not_passes(self):
        recipe, port = fixture(self.root, 'tiny-c')
        plan = success(port)
        cases = [process(0, text) for text in ('', '{}{}', '[]', '{"a":1,"a":2}', '{"x":NaN}')]
        for override in ({'mode': 'cross'}, {'kind': 'compat'}, {'self_sign': True}, {'commands': []},
                         {'port': dict(port, version='9')}, {'port': dict(port, source={})}):
            cases.append(process(0, json.dumps(dict(plan, **override))))
        cases.append(process(0, json.dumps(plan), 'unexpected warning'))
        with mock.patch.object(qa.subprocess, 'run', side_effect=[*cases, subprocess.TimeoutExpired('plan', 30)]):
            for index in range(len(cases) + 1):
                with self.subTest(index=index):
                    item = qa.check_version(self.root, recipe)
                    self.assertEqual(item['status'], 'failed')
                    self.assertTrue(item['reason'])

    def test_detects_plan_writes_to_disposable_output(self):
        recipe, port = fixture(self.root, 'tiny-c')

        def writes(cmd, **kwargs):
            Path(cmd[-1]).mkdir()
            return process(0, json.dumps(success(port)))

        with mock.patch.object(qa.subprocess, 'run', side_effect=writes):
            item = qa.check_version(self.root, recipe)
        self.assertEqual(item['status'], 'failed')
        self.assertIn('--out', item['reason'])
        self.assertFalse(Path(item['command'][-1]).exists())

    def test_blocked_still_checks_patch_hash_tests_and_source(self):
        recipe, port = fixture(self.root, 'rusty', 'maturin', blocked=True)
        patch = recipe / 'patches/0001-example.patch'
        patch.parent.mkdir()
        patch.write_bytes(b'fixture patch')
        digest = hashlib.sha256(patch.read_bytes()).hexdigest()
        port['patches'] = [{'file': 'patches/' + patch.name, 'sha256': digest}]
        port['source'] = {'type': 'git', 'commit': 'b' * 40, 'url': 'https://example.invalid/repo'}
        file = recipe / 'port.json'
        write_json(file, port)
        error = f"build: cannot plan rusty: blockers: {port['blockers']}\n"
        with mock.patch.object(qa.subprocess, 'run', return_value=process(1, stderr=error)):
            item = qa.check_version(self.root, recipe)
            self.assertEqual(item['issues'], [])
            self.assertEqual(item['patch_files'], {'patches/' + patch.name: digest})
            self.assertEqual(item['source']['commit'], 'b' * 40)
            patch.write_bytes(b'changed')
            (recipe / 'tests/test_sample.py').unlink()
            del port['migration']
            port['source'] = {'type': 'sdist', 'sha256': 'not-a-pin'}
            write_json(file, port)
            report = qa.audit(self.root)
            self.assertEqual(report['counts']['blocked'], 1)
            self.assertEqual(report['counts']['evidence_incomplete'], 1)
            issues = ' '.join(report['items'][0]['issues'])
            for field in ('migration', 'test file', 'source', 'patches'):
                self.assertIn(field, issues)

    def test_invalid_manifest_and_links_do_not_hide_other_versions(self):
        invalid, _ = fixture(self.root, 'tiny-c')
        (invalid / 'port.json').write_text('{')
        (invalid.parent / 'linked').symlink_to(invalid, target_is_directory=True)
        valid, port = fixture(self.root, 'tiny-c', version='2.0')
        (valid / 'tests/link.py').symlink_to(invalid / 'port.json')
        with mock.patch.object(qa.subprocess, 'run', return_value=process(0, json.dumps(success(port)))) as run:
            report = qa.audit(self.root)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(report['counts']['failed'], 1)
        self.assertEqual(report['counts']['passed'], 1)
        self.assertTrue(report['discovery_errors'])
        self.assertNotIn('tests/link.py', report['items'][1]['test_files'])
        self.assertEqual(report['status'], 'failed')


if __name__ == '__main__':
    unittest.main()

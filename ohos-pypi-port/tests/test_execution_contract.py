"""Offline host execution contracts: CLI preflight, import origins and sandbox tools."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


BUILDERS = Path(__file__).resolve().parents[1] / 'builders'
with mock.patch.object(sys, 'path', [str(BUILDERS), *sys.path]), mock.patch.object(sys, 'dont_write_bytecode', True):
    from core import context, executor
    from core.plan import create_plan

    # Load the entry point by path, not the installed PEP 517 frontend named build.
    spec = importlib.util.spec_from_file_location('execution_contract_cli', BUILDERS / 'build.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)


RUNTIME = {'key': 'python-3.12', 'name': 'python', 'version': '3.12.9', 'arch': 'x86_64'}


class ExecutionContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.recipe = self.root / 'archives/d/demo/1.0'
        (self.recipe / 'tests').mkdir(parents=True)
        self.out = self.root / 'out'
        self.port = {
            'schema_version': 1, 'kind': 'port', 'name': 'demo', 'version': '1.0',
            'provides': ['demo', 'demo.child'], 'platform_tag': 'ohos_aarch64',
            'ecosystem': {'name': 'python', 'backend': 'setuptools'},
            'source': {'type': 'sdist', 'url': 'https://example.invalid/demo.tar.gz', 'sha256': '0' * 64},
            'requirements': {'build': [], 'host': [], 'run': []}, 'patches': [],
            'test': {'commands': ['python tests/check.py']},
        }
        (self.recipe / 'tests/check.py').write_text('print("test body ran")\n')

    def save(self):
        (self.recipe / 'port.json').write_text(json.dumps(self.port))

    def test_host_plan_rejects_missing_or_empty_provides_before_preflight(self):
        argv = ['build.py', '--package', 'demo', '--version', '1.0', '--mode', 'host',
                '--plan', '--out', str(self.out)]
        self.port.pop('provides')
        for fields in ({}, {'provides': []}):
            stdout, stderr = io.StringIO(), io.StringIO()
            with (self.subTest(fields=fields), mock.patch.dict(self.port, fields),
                  mock.patch.object(cli, 'ROOT', self.root), mock.patch.object(sys, 'argv', argv),
                  mock.patch.object(cli, 'resolve_runtime', return_value=RUNTIME),
                  mock.patch.object(cli, 'check_support') as preflight, mock.patch.object(cli, 'execute') as execute,
                  redirect_stdout(stdout), redirect_stderr(stderr)):
                self.save()
                with self.assertRaises(SystemExit) as error:
                    cli.main()
                self.assertNotEqual(error.exception.code, 0)
                self.assertIn('provides', stderr.getvalue())
                self.assertEqual(stdout.getvalue(), '')
                preflight.assert_not_called()
                execute.assert_not_called()
                self.assertFalse(self.out.exists())

    def launch(self, *, escape=False):
        """Capture the actual host test argv; run only our local fixtures, never pip or a build."""
        self.save()
        plan = create_plan(self.recipe, RUNTIME, 'host')
        self.out.mkdir()
        ctx = context.BuildContext(self.recipe, self.out, self.out / 'src', plan, None, None)
        with mock.patch.object(ctx, 'run') as run, redirect_stdout(io.StringIO()):
            executor._host_tests(ctx, self.out / 'dist/demo.whl')
        install, test = run.call_args_list
        self.assertEqual(install.kwargs['stage'], 'install')
        self.assertEqual(test.kwargs['stage'], 'test')
        argv, = test.args
        self.assertIn('-I', argv)
        package = self.out / 'installed/demo'
        package.mkdir()
        (package / '__init__.py').touch()
        child = package / 'child.py'
        if escape:
            # A string prefix comparison would mistake this sibling for installed/.
            other = self.out / 'installed-old/child.py'
            other.parent.mkdir()
            other.touch()
            child.symlink_to(other)
        else:
            child.touch()
        (self.recipe / 'demo.py').write_text('raise AssertionError("recipe shadow imported")\n')
        return subprocess.run(argv, cwd=self.recipe, env={'PYTHONPATH': str(self.recipe)},
                              capture_output=True, text=True, timeout=30)

    def test_installed_package_and_submodule_win_over_recipe_and_pythonpath(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'test body ran')

    def test_host_fallback_in_second_provide_stops_before_script(self):
        self.port['provides'] = ['demo', 'json']
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('json was not imported from', result.stderr)
        self.assertNotIn('test body ran', result.stdout)

    def test_installed_submodule_symlink_cannot_escape_to_sibling(self):
        result = self.launch(escape=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('demo.child was not imported from', result.stderr)
        self.assertNotIn('test body ran', result.stdout)

    def test_execute_rechecks_tool_before_creating_work_or_fetching(self):
        self.save()
        plan = create_plan(self.recipe, RUNTIME, 'host')
        name = 'demo-tool++'
        plan['build_config'] = {'schema_version': 1, 'toolchain': {'requires': [name]}}
        sandbox, ambient = self.root / 'bin', self.root / 'ambient'
        sandbox.mkdir()
        ambient.mkdir()
        (ambient / name).symlink_to(sys.executable)
        tool = sandbox / name
        tool.symlink_to(sys.executable)
        with (mock.patch.dict(os.environ, {'PATH': str(ambient)}),
              mock.patch.object(context, 'SANDBOX_PATH', str(sandbox)),
              mock.patch.object(executor, 'check_requirements'), mock.patch.object(executor, 'fetch') as fetch,
              mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('must not run a probe'))):
            executor.check_support(plan)
            tool.unlink()
            for state in ('ambient only', 'not executable', 'directory'):
                with self.subTest(state=state):
                    if state == 'not executable':
                        tool.touch(mode=0o644)
                    elif state == 'directory':
                        tool.unlink()
                        tool.mkdir()
                    with self.assertRaisesRegex(ValueError, 'missing build tool.*demo-tool'):
                        executor.execute(self.recipe, plan, self.out)
                    fetch.assert_not_called()
                    self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()

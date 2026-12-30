"""Offline P1 dispatch, preflight and PEP 517 frontend contract tests."""
import contextlib
from importlib import metadata
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from backends import pep517
from core import context, executor


BACKENDS = {
    'meson-python': ('mesonpy', ['meson', 'ninja']),
    'scikit-build-core': ('scikit_build_core.build', ['cmake']),
    'maturin': ('maturin', ['maturin', 'cargo', 'rustc']),
}


def sample(backend='setuptools', mode='host'):
    return {
        'kind': 'port', 'mode': mode, 'runtime': {}, 'self_sign': False,
        'commands': ['python tests/check.py'], 'env': {}, 'build_config': {},
        'patches': [], 'patches_skipped': [],
        'port': {
            'name': 'demo', 'version': '1.0', 'source': {'type': 'sdist'},
            'ecosystem': {'name': 'python', 'backend': backend}, 'platform_tag': 'ohos_aarch64',
            'requirements': {'build': [], 'host': [], 'run': []}, 'test': {},
        },
    }


class BackendTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'src'
        self.source.mkdir()
        self.project = self.source / 'pyproject.toml'
        self.work = self.root / 'work'
        self.wheel = self.work / 'dist/demo-1.0-cp312-cp312-linux_x86_64.whl'

    def ctx(self, plan):
        ctx = context.BuildContext(self.root, self.work, self.source, plan, None, None)
        # Exercise real project parsing and argument construction without invoking a backend.
        ctx.run = mock.Mock()
        return ctx

    def test_host_backends_use_the_same_sandbox_frontend(self):
        self.wheel.parent.mkdir(parents=True)
        self.wheel.touch()
        for name, (entry, tools) in BACKENDS.items():
            with (self.subTest(backend=name), mock.patch.object(metadata, 'version', return_value='1.0'),
                  mock.patch.object(context.shutil, 'which', return_value='/usr/bin/tool') as which):
                plan = sample(name)
                plan['port']['ecosystem']['config_settings'] = {'key': ['one', 'two']}
                self.project.write_text(f'[build-system]\nrequires = ["{name}>=1"]\nbuild-backend = "{entry}"\n')
                executor.check_support(plan)
                for tool in tools:
                    which.assert_any_call(tool, path=context.SANDBOX_PATH)
                ctx = self.ctx(plan)
                self.assertEqual(pep517.build_wheel(ctx), self.wheel)
                ctx.run.assert_called_once_with([
                    sys.executable, '-I', '-m', 'build', '--wheel', '--no-isolation',
                    '--outdir', self.wheel.parent, '--config-setting=key=one',
                    '--config-setting=key=two', self.source,
                ])

    def test_setuptools_with_cmake_or_legacy_setup_stays_setuptools(self):
        (self.source / 'CMakeLists.txt').touch()
        (self.source / 'setup.py').touch()
        self.wheel.parent.mkdir(parents=True)
        self.wheel.touch()
        for entry in (None, 'setuptools.build_meta', 'setuptools.build_meta:__legacy__'):
            if entry:
                self.project.write_text(f'[build-system]\nrequires=["setuptools"]\nbuild-backend="{entry}"')
            for mode in ('host', 'cross'):
                with self.subTest(entry=entry, mode=mode):
                    plan = sample(mode=mode)
                    executor.check_support(plan)
                    ctx = self.ctx(plan)
                    self.assertEqual(pep517.build_wheel(ctx), self.wheel)
                    ctx.run.assert_called_once()

    def test_wrong_backend_or_local_backend_path_never_runs(self):
        for backend, toml in (
            ('meson-python', ''), ('maturin', '[build-system]\nrequires=["setuptools"]'),
            ('setuptools', '[build-system]\nbuild-backend="mesonpy"\nrequires=[]'),
            ('scikit-build-core', '[build-system]\nbuild-backend="scikit_build_core"\nrequires=[]'),
            ('setuptools', '[build-system]\nbackend-path=["."]\nrequires=[]'),
            ('maturin', '[build-system]\nbuild-backend="maturin"\nbackend-path=[]\nrequires=[]'),
            ('maturin', '[build-system]\nbuild-backend="maturin"'),
            ('setuptools', '[build-system]\nrequires="setuptools"'),
        ):
            with self.subTest(backend=backend, toml=toml):
                self.project.write_text(toml)
                ctx = self.ctx(sample(backend))
                with self.assertRaises(ValueError):
                    pep517.build_wheel(ctx)
                ctx.run.assert_not_called()
        self.project.unlink()
        self.project.symlink_to(self.root / 'outside')
        with self.assertRaisesRegex(ValueError, 'regular file'):
            pep517.build_wheel(self.ctx(sample()))

    def test_unverified_cross_routes_rejected_before_fetch(self):
        for backend in (*BACKENDS, 'custom'):
            plan = sample(backend, 'cross')
            if backend == 'custom':
                plan['port']['ecosystem']['script'] = 'build/build.py'
            with (self.subTest(backend=backend), mock.patch.object(executor, 'fetch') as fetch,
                  self.assertRaisesRegex(ValueError, 'host-only.*cross')):
                executor.execute(self.root, plan, self.work)
            fetch.assert_not_called()
            self.assertFalse(self.work.exists())
            if backend != 'custom':
                with self.assertRaisesRegex(ValueError, 'host-only'):
                    pep517.build_wheel(self.ctx(plan))

    def test_missing_backend_or_native_tool_fails_preflight(self):
        for name, (_, tools) in BACKENDS.items():
            def installed(package):
                if package == name:
                    raise metadata.PackageNotFoundError(package)
                return '1.0'

            with (self.subTest(backend=name), mock.patch.object(metadata, 'version', installed),
                  self.assertRaisesRegex(ValueError, f'missing PEP 517 dependency: {name}')):
                executor.check_support(sample(name))
            for tool in tools:
                def which(program, *, path):
                    return None if program == tool else '/usr/bin/other'

                with (self.subTest(tool=tool), mock.patch.object(metadata, 'version', return_value='1.0'),
                      mock.patch.object(context.shutil, 'which', which),
                      self.assertRaisesRegex(ValueError, f'missing build tool.*{tool}')):
                    executor.check_support(sample(name))

    def test_toolchain_checks_names_without_executing_or_inheriting_path(self):
        plan = sample()
        tools = {'requires': ['cc', 'c++', 'tool-1.0']}
        plan['build_config'] = {'schema_version': 1, 'toolchain': tools}
        with (mock.patch('subprocess.Popen', side_effect=AssertionError('must not execute tools')),
              mock.patch.object(context.shutil, 'which', return_value='/usr/bin/tool') as which):
            executor.check_support(plan)
            self.assertEqual(which.call_args_list, [mock.call(tool, path=f'{sys.prefix}/bin:/usr/bin:/bin')
                                                   for tool in tools['requires']])
            for tool in ('../cc', '/bin/sh', 'cc --version', 'ninja;id', '$(id)', '-c', 'cc\n', ''):
                tools['requires'] = [tool]
                with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, 'toolchain.requires'):
                    executor.check_support(plan)
        tools['requires'] = ['definitely-missing-ohos-pilot-tool']
        with self.assertRaisesRegex(ValueError, 'missing build tool'):
            executor.check_support(plan)

    def test_project_requirements_checked_before_backend_execution(self):
        for item in ('missing-p1-test-tool', 'setuptools>=9999', 'setuptools[core]',
                     'extra @ https://example.invalid/not-fetched.whl'):
            with self.subTest(requirement=item):
                self.project.write_text(f'[build-system]\nrequires=["{item}"]\nbuild-backend="setuptools.build_meta"')
                ctx = self.ctx(sample())
                with self.assertRaisesRegex(ValueError, 'build-system.requires'):
                    pep517.build_wheel(ctx)
                ctx.run.assert_not_called()

    def test_recipe_dependencies_respect_runtime_roles_and_markers(self):
        plan = sample()
        requirements = plan['port']['requirements']
        requirements['build'] = ['missing-p1-test-tool; python_version < "2"']
        requirements['run'] = ['missing-p1-test-tool']
        with self.assertRaisesRegex(ValueError, 'missing run dependency'):
            executor.check_support(plan)
        plan['mode'] = 'cross'
        executor.check_support(plan)
        requirements['build'] = ['missing-p1-test-tool']
        with self.assertRaisesRegex(ValueError, 'missing build dependency'):
            executor.check_support(plan)

    def test_custom_requires_exact_script_and_no_ignored_settings(self):
        for fields in ({}, {'script': 'build/other.py'}, {'script': '../build/build.py'},
                       {'script': 'build/build.py', 'config_settings': {'unsupported': '1'}}):
            plan = sample('custom')
            plan['port']['ecosystem'].update(fields)
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, 'custom'):
                executor.check_support(plan)
        plan = sample()
        plan['port']['ecosystem']['script'] = 'build/build.py'
        with self.assertRaisesRegex(ValueError, 'script'):
            executor.check_support(plan)

    def test_custom_dispatch_retains_audit_and_host_checks(self):
        plan = sample('custom')
        plan['port']['ecosystem']['script'] = 'build/build.py'
        (self.root / 'build').mkdir()
        (self.root / 'build/build.py').write_text('raise AssertionError("no recipe import in parent")')
        with (mock.patch.object(executor, '_prepare', return_value=self.source),
              mock.patch.object(executor, 'build_custom', side_effect=lambda ctx: ctx.work / 'dist/demo.whl') as custom,
              mock.patch.object(executor, 'build_wheel') as standard,
              mock.patch.object(executor, 'audit', return_value={}) as audit,
              mock.patch.object(executor, '_host_tests') as tests, contextlib.redirect_stdout(io.StringIO())):
            summary = executor.execute(self.root, plan, self.work)
        custom.assert_called_once()
        standard.assert_not_called()
        ctx, = custom.call_args.args
        audit.assert_called_once_with(ctx.work / 'dist/demo.whl', plan['port'], False)
        tests.assert_called_once_with(ctx, ctx.work / 'dist/demo.whl')
        self.assertEqual(summary['host_tests'], plan['commands'])


if __name__ == '__main__':
    unittest.main()

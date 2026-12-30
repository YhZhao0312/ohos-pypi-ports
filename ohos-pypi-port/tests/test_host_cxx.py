"""Tests for the maintainer-provided host C++ compiler: builders/core/context.py and
builders/profiles/abess/install.py. Nothing is downloaded or installed. Run from the repository root:

    python -I -m unittest discover -s tests
"""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from core import context as context_module  # noqa: E402
from core.context import BuildContext, host_cxx  # noqa: E402

_SPEC = importlib.util.spec_from_file_location('abess_install', ROOT / 'builders/profiles/abess/install.py')
install = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(install)
PREINSTALLED = Path(os.environ.get(context_module.CXX_VARIABLE, ''))


class HostCxxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.tools = self.base / 'venv/host-tools'
        self.tools.mkdir(parents=True)
        self.cxx = self.base / 'venv/bin/c++'
        self.cxx.parent.mkdir()
        self.cxx.write_text('#!/bin/sh\nexit 0\n')
        self.cxx.chmod(0o755)

    def context(self, mode='host'):
        work = self.base / 'work'
        work.mkdir(exist_ok=True)
        plan = {'mode': mode, 'runtime': {}, 'env': {}, 'port': {'test': {}}}
        return BuildContext(self.base, work, work / 'src', plan, None, None)

    def commands(self, ctx, stage, variable=None):
        """Run ctx.run() with bwrap and compiler probing replaced; return the bwrap arguments."""
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(context_module, 'compiler_env', return_value={'CC': 'gcc'}), \
                mock.patch.object(context_module.subprocess, 'run') as run:
            if variable:
                os.environ[context_module.CXX_VARIABLE] = variable
            else:
                os.environ.pop(context_module.CXX_VARIABLE, None)
            ctx.run(['true'], stage=stage)
        return run.call_args.args[0], run.call_args.kwargs['env']

    def test_host_cxx_accepts_one_executable_and_the_beside_host_tools(self):
        self.assertIsNone(host_cxx(None))
        self.assertIsNone(host_cxx(''))
        self.assertEqual(host_cxx(str(self.cxx)), (self.cxx, self.tools))
        for bad in ('c++', str(self.cxx) + ':x', str(self.base / 'missing/c++'), str(self.base)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                host_cxx(bad)
        self.cxx.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'executable'):
            host_cxx(str(self.cxx))
        self.cxx.chmod(0o755)
        (self.base / 'link').mkdir()
        os.symlink(self.cxx, self.base / 'link/c++')
        with self.assertRaisesRegex(ValueError, 'real path'):
            host_cxx(str(self.base / 'link/c++'))
        shutil.rmtree(self.tools)
        with self.assertRaisesRegex(ValueError, 'host-tools'):
            host_cxx(str(self.cxx))
        os.symlink(self.base, self.tools)
        with self.assertRaisesRegex(ValueError, 'host-tools'):
            host_cxx(str(self.cxx))

    def test_only_host_builds_mount_the_compiler_and_set_cxx(self):
        cases = [('host', 'build', str(self.cxx)), ('host', 'build', None),
                 ('cross', 'build', str(self.cxx)), ('host', 'install', str(self.cxx)), ('host', 'test', str(self.cxx))]
        for mode, stage, variable in cases:
            with self.subTest(mode=mode, stage=stage, variable=variable):
                cmd, env = self.commands(self.context(mode), stage, variable)
                selected = (mode, stage, variable) == ('host', 'build', str(self.cxx))
                binds = [cmd[i + 1] for i, part in enumerate(cmd)
                         if part == '--ro-bind' and str(cmd[i + 1]).startswith(str(self.base / 'venv'))]
                self.assertEqual(binds, [str(self.cxx), str(self.tools)] if selected else [])
                self.assertEqual('CXX' in [cmd[i + 1] for i, part in enumerate(cmd) if part == '--setenv'], selected)
                # The invoking environment itself never reaches bwrap.
                self.assertEqual(set(env), {'PATH'})

    def test_invalid_compiler_path_fails_before_bubblewrap_runs(self):
        with mock.patch.dict(os.environ, {context_module.CXX_VARIABLE: '/missing/c++'}), \
                mock.patch.object(context_module, 'compiler_env', return_value={}), \
                mock.patch.object(context_module.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'executable regular file'):
                self.context().run(['true'])
            run.assert_not_called()

    def test_install_precheck_uses_the_named_compiler_only(self):
        fake = self.base / 'fake-c++'
        fake.write_text('#!/bin/sh\nexit 0\n')
        fake.chmod(0o755)
        with mock.patch.object(install.sys, 'argv', ['install.py', '--cxx-bin', str(fake)]), \
                mock.patch.object(install.shutil, 'which') as which, \
                mock.patch('builtins.print'):
            self.assertEqual(install.main(), 0)
            which.assert_not_called()
        with mock.patch.object(install.sys, 'argv', ['install.py', '--cxx-bin', str(self.base)]), \
                mock.patch('builtins.print'), self.assertRaises(SystemExit) as raised:
            install.main()
        self.assertEqual(raised.exception.code, 2)

    def test_real_compiler_in_the_sandbox(self):
        if not PREINSTALLED.is_file() or not shutil.which('bwrap'):
            self.skipTest("needs the maintainer's preinstalled compiler and bwrap")
        # The wrapper's g++ and headers must be reachable read-only, as a host build needs them.
        with mock.patch.dict(os.environ, {context_module.CXX_VARIABLE: str(PREINSTALLED)}), \
                mock.patch.object(context_module, 'compiler_env', return_value={'CC': 'gcc'}), \
                mock.patch.object(context_module.subprocess, 'run', wraps=subprocess.run) as run:
            self.context().run([str(PREINSTALLED), '-std=c++17', '-x', 'c++', '-fsyntax-only', '-'], timeout=120)
        self.assertEqual(run.call_args.kwargs['env'], {'PATH': '/usr/bin:/bin'})
        self.assertEqual(run.call_args.args[0][-1], '-')


if __name__ == '__main__':
    unittest.main()

"""Offline native-mode contracts: builders/core/native.py and its wiring into the executor.

Everything here is simulated: a fake HarmonyOS interpreter installation, a fake llvm root and
mocked subprocess calls. Nothing runs a compiler, pip, git or a build. Run from the repository root:

    python -I -m unittest discover -s tests
"""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

BUILDERS = Path(__file__).resolve().parents[1] / 'builders'
sys.path.insert(0, str(BUILDERS))
from common import reproducible  # noqa: E402
from common.target_link import SONAME  # noqa: E402
from core import executor, native  # noqa: E402
from core.context import BuildContext  # noqa: E402
from test_target_link import elf, wheel  # noqa: E402  (synthetic ELF fixtures only)

VERSION = '3.12.15'
OHOS = mock.Mock(sysname='OHOS', machine='aarch64')
LINUX = mock.Mock(sysname='Linux', machine='x86_64')
EXTENSION = 'demo/_demo.cpython-312-aarch64-linux-ohos.so'
TAG = 'cp312-cp312-ohos_aarch64'
# The interpreter's header directory is reported under this historical path in __FILE__.
HISTORICAL_HEADERS = '/__migbot__/python/include'


def executable(path, text='#!/bin/sh\nexit 0\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class FakeDevice:
    """A fake HarmonyOS PC inside one temporary directory: interpreter, library, llvm root, PATH."""

    def __init__(self, root):
        self.root = root
        python = root / 'python/3.12.15'
        executable(python / 'bin/python3')
        (python / 'lib').mkdir(parents=True)
        self.library = python / 'lib' / SONAME
        self.library.write_bytes(elf(soname=SONAME, needed=('libc.so',), py_version=(3, 12, 15)))
        include = python / 'include/python3.12'
        include.mkdir(parents=True)
        for name in ('Python.h', 'pyconfig.h'):
            (include / name).touch()
        (include / 'patchlevel.h').write_text('#define PY_VERSION  "3.12.15"\n')
        self.include = include
        (root / 'python/current').symlink_to('3.12.15', target_is_directory=True)
        self.llvm = root / 'sdk/default/openharmony/native/llvm'
        self.bin = self.llvm / 'bin'
        self.sysroot = root / 'sdk/default/openharmony/native/sysroot'
        (self.sysroot / 'usr/include').mkdir(parents=True)
        (self.sysroot / 'usr/include/stdio.h').touch()
        self.tools = {name: executable(self.bin / name) for name in native.TOOLS}
        self.versions = {'clang': 'OHOS clang version 15.0.4 (build)\nTarget: aarch64-unknown-linux-ohos\n',
                         'clang++': 'OHOS clang version 15.0.4 (build)\n', 'llvm-ar': 'LLVM version 15.0.4\n',
                         'ld.lld': 'LLD 15.0.4\n', 'dumpmachine': 'aarch64-unknown-linux-ohos\n',
                         'git': 'git version 2.47.1\n'}
        self.config = {'EXT_SUFFIX': reproducible.EXTENSION, 'SOABI': native.SOABI,
                       'Py_ENABLE_SHARED': 1, 'LIBDIR': '/gone/build-tree/lib',
                       # The device's own commands: unusable, recorded verbatim, never used.
                       'CC': '/gone/clang-signed.sh', 'CFLAGS': '-g -O3 -fuse-ld=bfd',
                       'LDSHARED': '/gone/clang-signed.sh -shared -L/gone/deps/lib -fuse-ld=bfd'}

    def run(self, argv, **kwargs):
        """Stand in for every subprocess: version probes answer, a None answer fails like a broken tool."""
        name = 'dumpmachine' if '-dumpmachine' in argv else Path(argv[0]).name
        output = self.versions.get(name)
        if output is None:
            raise subprocess.CalledProcessError(1, argv, stderr='fake failure')
        return subprocess.CompletedProcess(argv, 0, stdout=output, stderr='')

    def plan(self, **changes):
        plan = {'mode': 'native', 'kind': 'port', 'runtime': {'version': VERSION}, 'env': {}, 'build_config': {},
                'target_link': None, 'patches': [], 'patches_skipped': [], 'self_sign': False,
                'commands': ['python tests/check.py'],
                'port': {'name': 'demo', 'version': '1.0', 'platform_tag': 'ohos_aarch64', 'provides': ['demo'],
                         'ecosystem': {'name': 'python', 'backend': 'setuptools', 'abi': 'cp'},
                         'source': {'type': 'sdist', 'url': 'https://example.invalid/demo.tar.gz', 'sha256': '0' * 64},
                         'requirements': {'build': [], 'host': [], 'run': []}, 'patches': [],
                         'test': {'commands': ['python tests/check.py'], 'env': {}}}}
        plan.update(changes)
        return plan


class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.device = FakeDevice(Path(tmp.name).resolve())
        self.root = self.device.root

    def device_env(self, *, llvm=None, sysroot=None, path=True, **variables):
        """Pretend to run on the fake device: uname, sysconfig, sys.executable, environment and tools."""
        device, config = self.device, dict(self.device.config)
        config.update(variables.pop('config', {}))
        stack = [mock.patch.object(native.os, 'uname', return_value=OHOS),
                 mock.patch.object(native.sys, 'executable', str(device.root / 'python/current/bin/python3')),
                 mock.patch.object(native.sys, 'base_prefix', str(device.root / 'python/3.12.15')),
                 mock.patch.object(native.sys, 'prefix', str(device.root / 'python/3.12.15')),
                 mock.patch.object(native.sysconfig, 'get_config_var', side_effect=config.get),
                 mock.patch.object(native.sysconfig, 'get_path', return_value=str(device.include)),
                 mock.patch.object(native.sysconfig, 'get_platform', return_value='ohos-aarch64'),
                 mock.patch.object(native.subprocess, 'run', side_effect=device.run)]
        # path=True puts the fake llvm/bin on the operator's PATH, False nothing, a string that PATH.
        environment = dict(variables, PATH=str(device.bin) if path is True else path or '/nonexistent')
        if llvm is not None:
            environment[native.LLVM_VARIABLE] = str(llvm)
        if sysroot is not None:
            environment[native.SYSROOT_VARIABLE] = str(sysroot)
        stack.append(mock.patch.dict(os.environ, environment, clear=True))
        for patcher in reversed(stack):
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, **options):
        self.device_env(**options)
        return native.preflight(self.device.plan())

    # ---------------------------------------------------------------- platform and recipe gates

    def test_platform_gate_refuses_linux_before_reading_anything(self):
        with mock.patch.object(native.os, 'uname', return_value=LINUX), \
                mock.patch.object(native.sysconfig, 'get_config_var') as config, \
                mock.patch.object(native.subprocess, 'run') as run, mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'HarmonyOS/OHOS'):
                native.preflight(self.device.plan())
            config.assert_not_called()
            run.assert_not_called()

    def test_gate_uses_the_same_uname_signals_as_finalize_native(self):
        for system in (mock.Mock(sysname='Linux', machine='aarch64'), mock.Mock(sysname='OHOS', machine='x86_64')):
            with self.subTest(system=system.sysname, machine=system.machine), \
                    mock.patch.object(native.os, 'uname', return_value=system):
                with self.assertRaisesRegex(ValueError, 'HarmonyOS/OHOS AArch64'):
                    native.preflight(self.device.plan())

    def test_recipe_cannot_own_the_toolchain_or_cross_inputs(self):
        self.device_env()
        for plan, pattern in (
                (self.device.plan(env={'LDFLAGS': '-v'}), 'cannot set LDFLAGS'),
                (self.device.plan(env={'LIBS': '-lfoo'}), 'cannot set LIBS'),
                (self.device.plan(env={'SOURCE_DATE_EPOCH': '1'}), 'cannot set SOURCE_DATE_EPOCH'),
                (self.device.plan(env={'CC': 'gcc'}), 'protected environment key: CC'),
                (self.device.plan(env={'CXX': 'g++'}), 'protected environment key: CXX'),
                (self.device.plan(env={'LDSHARED': 'gcc -shared'}), 'protected environment key: LDSHARED'),
                (self.device.plan(env={'AR': 'ar'}), 'protected environment key: AR'),
                (self.device.plan(env={'CFLAGS': 3}), 'invalid recipe environment value'),
                (self.device.plan(env={'CPPFLAGS': 'x\0y'}), 'invalid recipe environment value'),
                (self.device.plan(build_config={'toolchain': {'requires': ['cmake']}}), 'toolchain.requires'),
                (self.device.plan(target_link={'status': 'strict'}), 'cross link plan'),
                (self.device.plan(runtime={'version': '3.13.1'}), '3.12'),
                (self.device.plan(mode='cross'), 'native plan')):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                native.preflight(plan)

    def test_recipe_flag_variables_are_appended_after_the_builders_own_flags(self):
        # apsw's recipe exports CFLAGS=CXXFLAGS=-fPIC -O2 like the historical build script did.
        recipe = {'CFLAGS': '-DAPSW=1', 'CXXFLAGS': '-DAPSW=1', 'CPPFLAGS': '-DEXTRA', 'FEATURE': '2'}
        self.device_env()
        with mock.patch.object(executor, 'check_requirements'):
            plan = self.device.plan(env=recipe)
            executor.check_support(plan)
        ctx = BuildContext(self.root, self.root / 'work', self.root / 'work/src', plan, None, None)
        ctx.work.mkdir()
        with mock.patch.object(native.subprocess, 'run') as run:
            ctx.run(['tool'], stage='build')
        env = run.call_args.kwargs['env']
        headers = plan['native']['interpreter']['headers']
        builder = (f'-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native '
                   f'-ffile-prefix-map={ctx.work}=. -ffile-prefix-map={ctx.source}/= '
                   f'-ffile-prefix-map={headers}={HISTORICAL_HEADERS}')
        self.assertEqual(env['CFLAGS'], f'{builder} -DAPSW=1')
        self.assertEqual(env['CXXFLAGS'], f'{builder} -DAPSW=1')
        # The interpreter's headers (from the preflight record) stay ahead of the recipe's flags.
        self.assertEqual(env['CPPFLAGS'], f'-I{headers} -DEXTRA')
        self.assertEqual(env['FEATURE'], '2')
        # The record shows the effective flags with the build directories and the interpreter's
        # header directory as placeholders.
        recorded = ('-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native '
                    '-ffile-prefix-map=<work>=. -ffile-prefix-map=<source>/= '
                    f'-ffile-prefix-map=<headers>={HISTORICAL_HEADERS}')
        self.assertEqual(plan['native']['toolchain']['flags'],
                         {'CFLAGS': f'{recorded} -DAPSW=1', 'CXXFLAGS': f'{recorded} -DAPSW=1',
                          'CPPFLAGS': '-I<headers> -DEXTRA'})
        self.assertNotIn(str(ctx.work), json.dumps(plan['native']))
        self.assertNotIn(headers, json.dumps(plan['native']['toolchain']['flags']))

    def test_check_support_native_requires_plain_setuptools_and_provides(self):
        self.device_env()
        with mock.patch.object(executor, 'check_requirements') as requirements:
            for changes in ({'ecosystem': {'name': 'python', 'backend': 'maturin'}},
                            {'ecosystem': {'name': 'python', 'backend': 'setuptools', 'config_settings': {}}},
                            {'ecosystem': {'name': 'python', 'backend': 'setuptools', 'cross_file': 'x'}}):
                port = dict(self.device.plan()['port'], **changes)
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'plain setuptools'):
                    executor.check_support(self.device.plan(port=port))
            requirements.assert_not_called()
            for provides in (None, [], 'demo', ['2bad'], [None]):
                port = dict(self.device.plan()['port'], provides=provides)
                with self.subTest(provides=provides), self.assertRaisesRegex(ValueError, 'provides'):
                    executor.check_support(self.device.plan(port=port))
            plan = self.device.plan()
            executor.check_support(plan)
            self.assertEqual(requirements.call_count, 3)
            self.assertEqual(set(plan['native']), {'interpreter', 'libpython', 'toolchain'})

    def test_check_support_refuses_native_on_a_linux_host(self):
        with mock.patch.object(native.os, 'uname', return_value=LINUX), \
                mock.patch.object(executor, 'check_requirements') as requirements:
            with self.assertRaisesRegex(ValueError, 'HarmonyOS/OHOS'):
                executor.check_support(self.device.plan())
            requirements.assert_not_called()

    # ---------------------------------------------------------------- toolchain resolution

    def test_named_llvm_root_supplies_tools_versions_and_commands(self):
        record = self.record(llvm=self.device.llvm, path=False)
        toolchain = record['toolchain']
        self.assertEqual(toolchain['source'], native.LLVM_VARIABLE)
        self.assertEqual({name: Path(path).parent for name, path in toolchain['tools'].items()},
                         {name: self.device.bin for name in native.TOOLS})
        self.assertEqual(toolchain['sysroot'], str(self.device.sysroot))
        self.assertEqual(toolchain['versions']['clang'],
                         {'--version': 'OHOS clang version 15.0.4 (build)\nTarget: aarch64-unknown-linux-ohos',
                          f'--target={native.TARGET} -dumpmachine': 'aarch64-unknown-linux-ohos'})
        self.assertEqual(toolchain['versions']['ld.lld'], {'--version': 'LLD 15.0.4'})
        sysroot = f' --sysroot={self.device.sysroot}'
        cc = f'{self.device.tools["clang"]} --target={native.TARGET}{sysroot}'
        cxx = f'{self.device.tools["clang++"]} --target={native.TARGET}{sysroot}'
        link = (f' -shared -fuse-ld={self.device.tools["ld.lld"]} -Wl,--build-id=none -Wl,--no-undefined '
                f'{self.device.library}')
        self.assertEqual(toolchain['commands'], {
            'CC': cc, 'CXX': cxx, 'AR': str(self.device.tools['llvm-ar']),
            'LDSHARED': cc + link, 'LDCXXSHARED': cxx + link})
        # Flags depend on the build directory, so only a build records them; nothing here does.
        self.assertEqual(set(toolchain), {'source', 'tools', 'sysroot', 'versions', 'sha256', 'clang_version',
                                          'commands', 'sysconfig', 'git'})
        self.assertNotIn('flags', toolchain)
        # No git on the operator's PATH here: recorded as null, and nothing requires it without patches.
        self.assertIsNone(toolchain['git'])
        for value in toolchain['commands'].values():
            for forbidden in ('-fuse-ld=bfd', ' -L', '-rpath', 'clang-signed.sh', 'python-build'):
                self.assertNotIn(forbidden, value)
        # Tools, versions and the device's own commands are recorded for comparing two builds.
        self.assertEqual(toolchain['clang_version'], 'OHOS clang version 15.0.4 (build)')
        self.assertEqual(toolchain['sysconfig'], {
            'CC': '/gone/clang-signed.sh', 'CFLAGS': '-g -O3 -fuse-ld=bfd',
            'LDSHARED': '/gone/clang-signed.sh -shared -L/gone/deps/lib -fuse-ld=bfd'})
        self.assertEqual(set(toolchain['sha256']), set(native.TOOLS))
        for name, path in self.device.tools.items():
            self.assertEqual(toolchain['sha256'][name], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(record['libpython']['path'], str(self.device.library))
        self.assertEqual(record['interpreter']['headers'], str(self.device.include))
        self.assertEqual(record['interpreter']['real_executable'],
                         str(self.device.root / 'python/3.12.15/bin/python3'))
        # The compiler version travels in the plan and the build summary as plain JSON.
        text = json.dumps(record)
        self.assertIn('clang version 15.0.4', text)
        self.assertNotIn('/gone/build-tree', text)

    def test_path_fallback_and_every_missing_tool_is_listed_at_once(self):
        self.device.tools['clang'].unlink()
        self.device.tools['clang++'].unlink()
        self.device_env()
        toolchain, problems = native._toolchain()
        self.assertEqual(toolchain['source'], 'PATH')
        self.assertEqual(set(toolchain['tools']), {'llvm-ar', 'ld.lld'})
        self.assertIsNone(toolchain['sysroot'])
        self.assertNotIn('commands', toolchain)
        self.assertEqual(len(problems), 2)
        with self.assertRaises(ValueError) as error:
            native.preflight(self.device.plan())
        message = error.exception.args[0]
        self.assertIn('clang is not on PATH', message)
        self.assertIn('clang++ is not on PATH', message)
        self.assertIn(f'set {native.LLVM_VARIABLE}=', message)
        self.assertNotIn('ld.lld is not on PATH', message)
        self.assertIn('nothing is substituted', message)

    def test_invalid_named_root_is_reported_without_falling_back_to_path(self):
        self.device_env(llvm=self.root / 'missing')
        with self.assertRaises(ValueError) as error:
            native.preflight(self.device.plan())
        message = error.exception.args[0]
        self.assertIn(f'{native.LLVM_VARIABLE} is not a directory', message)
        self.assertIn('not looked up on PATH', message)
        self.assertNotIn('is not on PATH;', message)

    def test_non_executable_tool_is_a_missing_item(self):
        self.device.tools['ld.lld'].chmod(0o644)
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'missing executable ld.lld'):
            native.preflight(self.device.plan())

    def test_sysroot_from_variable_or_beside_llvm(self):
        other = self.root / 'other-sysroot'
        (other / 'usr/include').mkdir(parents=True)
        (other / 'usr/include/stdio.h').touch()
        record = self.record(llvm=self.device.llvm, sysroot=other)
        self.assertEqual(record['toolchain']['sysroot'], str(other))
        self.assertIn(f'--sysroot={other}', record['toolchain']['commands']['CC'])
        (self.device.sysroot / 'usr/include/stdio.h').unlink()
        record = self.record(llvm=self.device.llvm)
        self.assertIsNone(record['toolchain']['sysroot'])
        self.assertNotIn('--sysroot', record['toolchain']['commands']['CC'])
        self.device_env(llvm=self.device.llvm, sysroot=self.root / 'nowhere')
        with self.assertRaisesRegex(ValueError, native.SYSROOT_VARIABLE):
            native.preflight(self.device.plan())
        self.device_env(llvm=self.device.llvm, sysroot=self.root)
        with self.assertRaisesRegex(ValueError, 'not a sysroot'):
            native.preflight(self.device.plan())

    def test_failed_version_probe_is_a_missing_item(self):
        self.device.versions['llvm-ar'] = None
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'llvm-ar --version failed'):
            native.preflight(self.device.plan())
        self.device.versions['llvm-ar'] = 'LLVM version 15.0.4\n'
        self.device.versions['dumpmachine'] = None
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'dumpmachine failed'):
            native.preflight(self.device.plan())

    # ---------------------------------------------------------------- interpreter and runtime library

    def test_interpreter_abi_and_headers_are_verified(self):
        self.device_env(llvm=self.device.llvm, config={'EXT_SUFFIX': '.cpython-312-aarch64-linux-gnu.so'})
        with self.assertRaisesRegex(ValueError, 'EXT_SUFFIX'):
            native.preflight(self.device.plan())
        self.device_env(llvm=self.device.llvm, config={'SOABI': 'cpython-312-aarch64-linux-gnu'})
        with self.assertRaisesRegex(ValueError, 'SOABI'):
            native.preflight(self.device.plan())
        self.device.include.joinpath('patchlevel.h').write_text('#define PY_VERSION  "3.12.9"\n')
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'headers are CPython 3.12.9'):
            native.preflight(self.device.plan())
        self.device.include.joinpath('patchlevel.h').write_text('#define PY_VERSION  "3.12.15"\n')
        self.device.include.joinpath('pyconfig.h').unlink()
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'pyconfig.h'):
            native.preflight(self.device.plan())

    def test_runtime_library_is_found_beside_the_interpreter_or_named_explicitly(self):
        record = self.record(llvm=self.device.llvm)
        self.assertEqual((record['libpython']['version'], record['libpython']['soname']),
                         (VERSION, SONAME))
        self.assertEqual(record['libpython']['directory'], str(self.device.library.parent))
        # A different Py_Version inside the library is refused.
        self.device.library.write_bytes(elf(soname=SONAME, needed=('libc.so',), py_version=(3, 12, 9)))
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'Py_Version'):
            native.preflight(self.device.plan())
        # The explicit override must name the SONAME file and is validated the same way.
        self.device.library.write_bytes(elf(soname=SONAME, needed=('libc.so',), py_version=(3, 12, 15)))
        self.device_env(llvm=self.device.llvm, **{native.LIBRARY_VARIABLE: str(self.device.library)})
        self.assertEqual(native.preflight(self.device.plan())['libpython']['path'], str(self.device.library))
        self.device_env(llvm=self.device.llvm,
                        **{native.LIBRARY_VARIABLE: str(self.root / 'elsewhere/libpython3.12.so')})
        with self.assertRaisesRegex(ValueError, 'must name the file'):
            native.preflight(self.device.plan())
        self.device.library.unlink()
        self.device_env(llvm=self.device.llvm)
        with self.assertRaisesRegex(ValueError, 'runtime library'):
            native.preflight(self.device.plan())

    def test_every_problem_appears_in_one_refusal(self):
        # _interpreter() checks the headers before the ABI, so these three failures coexist.
        self.device.tools['clang'].unlink()
        self.device.include.joinpath('Python.h').unlink()
        self.device_env(llvm=self.device.llvm)
        plan = self.device.plan(patches=[{'file': 'patches/0001-x.patch', 'sha256': '0' * 64}])
        with self.assertRaises(ValueError) as error:
            native.preflight(plan)
        message = error.exception.args[0]
        for expected in ('Python.h', 'clang', 'git'):
            self.assertIn(expected, message)

    def test_git_on_the_operator_path_joins_the_native_path_and_is_recorded(self):
        # The device keeps git outside the system directories: the builder finds it on the PATH it
        # was started with, records it, and appends only its directory to the PATH of every step.
        git = executable(self.root / 'tools/bin/git')
        record = self.record(llvm=self.device.llvm, path=str(git.parent))
        toolchain = record['toolchain']
        self.assertEqual(toolchain['git'], {'path': str(git), 'version': 'git version 2.47.1'})
        path = f'{self.device.bin}:/usr/local/bin:/usr/bin:/bin:{git.parent}'
        self.assertEqual(native._native_path(toolchain['tools'], toolchain['git']), path)
        work = self.root / 'work'
        work.mkdir()
        ctx = BuildContext(self.root, work, work / 'src', self.device.plan(native=record), None, None)
        with mock.patch.object(native.subprocess, 'run') as run:
            ctx.run(['tool'], stage='build')
        self.assertEqual(run.call_args.kwargs['env']['PATH'], path)
        self.assertEqual(toolchain['fixed']['PATH'], path)
        self.assertNotIn(str(work), json.dumps(toolchain))

    def test_git_is_required_only_for_a_recipe_with_patches(self):
        self.device_env(llvm=self.device.llvm, path=False)
        self.assertIsNone(native.preflight(self.device.plan())['toolchain']['git'])
        plan = self.device.plan(patches=[{'file': 'patches/0001-x.patch', 'sha256': '0' * 64}])
        with self.assertRaises(ValueError) as error:
            native.preflight(plan)
        message = error.exception.args[0]
        self.assertIn('git is needed for 1 patch(es)', message)
        self.assertIn(native.GIT_REQUIRED, message)

    # ---------------------------------------------------------------- running steps

    def context(self, **changes):
        work = self.root / 'work'
        work.mkdir(exist_ok=True)
        plan = self.device.plan(**changes)
        plan['native'] = self.record(llvm=self.device.llvm)
        return BuildContext(self.root, work, work / 'src', plan, None, None)

    def test_build_environment_is_a_whitelist_that_inherits_nothing_from_the_shell(self):
        ctx = self.context(env={'FEATURE': '1'})
        ambient = {'LLD_AUTOSIGN': '1', 'DIST_EXTRA_CONFIG': '/tmp/extra.cfg', 'CCACHE_DIR': '/tmp/ccache',
                   'CCACHE_BASEDIR': '/tmp', 'CCACHE_PREFIX': 'ccache', 'CC': 'ambient-cc', 'CXX': 'ambient-cxx',
                   'AR': 'ambient-ar', 'LDSHARED': 'ambient-ld -shared', 'CFLAGS': '-O0 -g', 'CXXFLAGS': '-O0',
                   'CPPFLAGS': '-I/ambient/include', 'LDFLAGS': '-L/ambient/lib', 'PATH': '/ambient/bin',
                   'LD_LIBRARY_PATH': '/ambient/lib', 'PYTHONPATH': '/somewhere', 'PYTHONHASHSEED': 'random',
                   'SOURCE_DATE_EPOCH': '315532801', 'LC_ALL': 'zh_CN.UTF-8', 'TZ': 'Asia/Shanghai',
                   'PYTHONDONTWRITEBYTECODE': ''}
        with mock.patch.dict(os.environ, ambient), mock.patch.object(native.subprocess, 'run') as run:
            ctx.run(['tool', 'arg'], stage='build', timeout=5)
        argv, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(argv, ['tool', 'arg'])
        env = kwargs['env']
        self.assertEqual((kwargs['cwd'], kwargs['timeout'], kwargs['check'], kwargs['umask']),
                         (ctx.work, 5, True, 0o022))
        # PATH is the SDK's llvm/bin and the system directories; the loader path is the library alone.
        path = f'{self.device.bin}:/usr/local/bin:/usr/bin:/bin'
        self.assertEqual(env['PATH'], path)
        self.assertEqual(env['LD_LIBRARY_PATH'], str(self.device.library.parent))
        self.assertEqual((env['LANG'], env['LC_ALL'], env['TZ'], env['PYTHONHASHSEED']),
                         ('C.UTF-8', 'C.UTF-8', 'UTC', '0'))
        self.assertEqual((env['SOURCE_DATE_EPOCH'], env['PIP_NO_INDEX']), ('315532801', '1'))
        # The frontend's -B does not reach the setuptools subprocesses; the environment does.
        self.assertEqual(env['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertEqual(env[native.PLATFORM_VARIABLE], 'ohos-aarch64')
        self.assertEqual(env['FEATURE'], '1')
        self.assertEqual((env['HOME'], env['TMPDIR']), (str(ctx.work / 'home'), str(ctx.work / 'tmp')))
        self.assertTrue((ctx.work / 'home').is_dir() and (ctx.work / 'tmp').is_dir())
        # Nothing of the shell leaks: no linker, config or compiler-cache variable, and no LDFLAGS.
        for key in ('LLD_AUTOSIGN', 'DIST_EXTRA_CONFIG', 'PYTHONPATH', 'LDFLAGS'):
            self.assertNotIn(key, env)
        self.assertFalse([key for key in env if key.startswith('CCACHE')], env)
        toolchain = ctx.plan['native']['toolchain']
        # The compiler variables are exactly the commands the preflight assembled from the SDK
        # tools, not the shell's values of the same names.
        for key, value in toolchain['commands'].items():
            self.assertEqual(env[key], value)
        self.assertNotIn('ambient', ' '.join(env.values()))
        # Fixed flags: those of the historical builds, no debug information, no __DATE__ or
        # __TIME__, clang's random seed fixed, this build's directories mapped out of __FILE__ (the
        # source root to the empty string, so __FILE__ is relative to the package directory), the
        # interpreter's header directory mapped to the historical one, and the headers named for
        # the include search.
        headers = ctx.plan['native']['interpreter']['headers']
        compile_flags = (f'-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native '
                         f'-ffile-prefix-map={ctx.work}=. -ffile-prefix-map={ctx.source}/= '
                         f'-ffile-prefix-map={headers}={HISTORICAL_HEADERS}')
        # The headers come from the preflight record of the running interpreter's sysconfig.
        cppflags = f'-I{headers}'
        self.assertEqual((env['CFLAGS'], env['CXXFLAGS'], env['CPPFLAGS']),
                         (compile_flags, compile_flags, cppflags))
        # The record names this build's directories and the interpreter's header directory only by
        # fixed placeholders.
        recorded = (compile_flags.replace(f'{ctx.source}/', '<source>/').replace(str(ctx.work), '<work>')
                    .replace(headers, '<headers>'))
        self.assertEqual(recorded, '-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native '
                                   '-ffile-prefix-map=<work>=. '
                                   '-ffile-prefix-map=<source>/= '
                                   f'-ffile-prefix-map=<headers>={HISTORICAL_HEADERS}')
        self.assertEqual(toolchain['flags'],
                         {'CFLAGS': recorded, 'CXXFLAGS': recorded, 'CPPFLAGS': '-I<headers>'})
        self.assertNotIn(headers, json.dumps(toolchain['flags']))
        self.assertNotIn(str(ctx.work), json.dumps(toolchain))
        self.assertEqual(toolchain['fixed'], {
            'PATH': path, 'PYTHONHASHSEED': '0', 'TZ': 'UTC', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'SOURCE_DATE_EPOCH': '315532801', 'umask': '022'})
        self.assertEqual(set(env) - set(toolchain['commands']),
                         {'PATH', 'LD_LIBRARY_PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'TZ', 'PYTHONHASHSEED',
                          'SOURCE_DATE_EPOCH', 'PIP_NO_INDEX', 'PYTHONDONTWRITEBYTECODE', 'XDG_CACHE_HOME',
                          native.PLATFORM_VARIABLE, 'FEATURE', 'CFLAGS', 'CXXFLAGS', 'CPPFLAGS'})

    def test_flags_and_commands_stay_fixed_when_the_shell_sets_nothing(self):
        ctx = self.context()
        with mock.patch.object(native.subprocess, 'run') as run:
            ctx.run(['tool'], stage='build')
        env, toolchain = run.call_args.kwargs['env'], ctx.plan['native']['toolchain']
        self.assertEqual(env['SOURCE_DATE_EPOCH'], str(reproducible.DEFAULT_EPOCH))
        flags = toolchain['flags']['CFLAGS']
        self.assertTrue(flags.startswith('-fPIC -O2 -g0 -Werror=date-time '), flags)
        self.assertNotIn('-g ', flags)
        self.assertNotIn('-DNDEBUG', flags)
        self.assertNotIn('strict-overflow', flags)
        # The SDK's clang 15.0.4 does not know -Werror=timestamp; the time in __TIMESTAMP__ is
        # fixed by unpack() instead. __DATE__ and __TIME__ are refused, and clang's random seed is
        # a fixed constant instead of the main source file name, so none can differ between builds.
        self.assertIn('-Werror=date-time ', flags)
        self.assertNotIn('timestamp', flags)
        self.assertEqual(native.RANDOM_SEED, 'ohos-native')
        self.assertIn(f'-frandom-seed={native.RANDOM_SEED} ', flags)
        # The source map follows the work map and ends with a slash, so only paths below the
        # source root are mapped to the empty string. The interpreter's header directory is mapped
        # to the path of the historical builds, so the __FILE__ strings of the CPython headers keep
        # the length they have there and the code layout stays the same.
        self.assertEqual(native.HISTORICAL_HEADERS, '/__migbot__/python/include')
        self.assertTrue(flags.endswith('-ffile-prefix-map=<work>=. -ffile-prefix-map=<source>/= '
                                      f'-ffile-prefix-map=<headers>={HISTORICAL_HEADERS}'), flags)
        commands = toolchain['commands']
        self.assertNotIn('rpath', ' '.join(commands.values()))
        self.assertIn(f'-fuse-ld={self.device.tools["ld.lld"]} -Wl,--build-id=none -Wl,--no-undefined',
                      commands['LDSHARED'])
        self.assertIn('-Wl,--build-id=none -Wl,--no-undefined', commands['LDCXXSHARED'])

    def test_native_record_is_identical_for_two_different_work_directories(self):
        """The gate compares the native records of two builds: nothing in them may name this run's
        work directory, its temporary directory or the time."""
        records = []
        for name in ('first-build', 'second-build'):
            work = self.root / name
            work.mkdir()
            plan = self.device.plan()
            plan['native'] = self.record(llvm=self.device.llvm)
            ctx = BuildContext(self.root, work, work / 'src', plan, None, None)
            with mock.patch.object(native.subprocess, 'run') as run:
                ctx.run(['tool'], stage='build')
            # The build itself still receives the real directories.
            cflags = run.call_args.kwargs['env']['CFLAGS']
            self.assertIn(f'-ffile-prefix-map={work}=. -ffile-prefix-map={work}/src/=', cflags)
            self.assertEqual(run.call_args.kwargs['env']['TMPDIR'], str(work / 'tmp'))
            records.append(json.loads(json.dumps(plan['native'])))
        self.assertEqual(records[0], records[1])
        flags = records[0]['toolchain']['flags']
        self.assertEqual(flags['CFLAGS'], '-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native '
                         '-ffile-prefix-map=<work>=. '
                         f'-ffile-prefix-map=<source>/= -ffile-prefix-map=<headers>={HISTORICAL_HEADERS}')
        self.assertEqual(flags['CXXFLAGS'], flags['CFLAGS'])
        self.assertEqual(flags['CPPFLAGS'], '-I<headers>')
        text = json.dumps(records[0])
        # The work directory covers its temporary and home directories as well.
        self.assertNotIn('first-build', text)
        self.assertNotIn('second-build', text)
        # Only CFLAGS and CXXFLAGS name the work directory, and only through the placeholders; the
        # interpreter's header directory is named by its placeholder in all three flag variables.
        self.assertEqual(text.count('<work>=.'), 2)
        self.assertEqual(text.count('<source>/='), 2)
        self.assertEqual(text.count('<headers>'), 3)
        self.assertEqual(set(records[0]['toolchain']['fixed']),
                         {'PATH', 'PYTHONHASHSEED', 'TZ', 'LANG', 'LC_ALL', 'SOURCE_DATE_EPOCH', 'umask'})
        self.assertEqual(set(records[0]), {'interpreter', 'libpython', 'toolchain'})

    def test_install_and_test_stages_and_unknown_stage(self):
        ctx = self.context()
        ctx.plan['port']['test']['env'] = {'TEST_FLAG': '1'}
        with mock.patch.object(native.subprocess, 'run') as run:
            ctx.run(['pip', 'install', ctx.work / 'dist/demo.whl'], stage='install')
            install = run.call_args.kwargs
            self.assertEqual(install['cwd'], ctx.work / 'install-cwd')
            self.assertEqual(list(install['cwd'].iterdir()), [])
            self.assertEqual(install['umask'], 0o022)
            self.assertEqual(install['env'][native.PLATFORM_VARIABLE], 'ohos-aarch64')
            self.assertEqual(install['env']['HOME'], str(ctx.work / 'home'))
            self.assertEqual((install['env']['PYTHONHASHSEED'], install['env']['TZ']), ('0', 'UTC'))
            # Every stage keeps the bytecode caches off, the install and test runs included.
            self.assertEqual(install['env']['PYTHONDONTWRITEBYTECODE'], '1')
            for key in ('CC', 'CFLAGS', 'CPPFLAGS', 'XDG_CACHE_HOME'):
                self.assertNotIn(key, install['env'])
            ctx.run(['python', '-I', '-c', 'pass'], stage='test')
            test = run.call_args.kwargs
            self.assertEqual(test['cwd'], self.root)
            self.assertEqual(test['env']['TEST_FLAG'], '1')
            self.assertEqual(test['env']['PATH'], f'{self.device.bin}:/usr/local/bin:/usr/bin:/bin')
            self.assertEqual(test['env']['PYTHONDONTWRITEBYTECODE'], '1')
            for key in ('CC', 'CFLAGS', native.PLATFORM_VARIABLE, 'XDG_CACHE_HOME'):
                self.assertNotIn(key, test['env'])
            with self.assertRaisesRegex(ValueError, 'unknown native stage'):
                ctx.run(['x'], stage='sign')
        self.assertEqual(run.call_count, 2)

    def test_tools_are_rechecked_and_a_missing_record_refuses_before_running(self):
        ctx = self.context()
        ctx.plan['native']['toolchain']['tools']['clang'] = str(self.root / 'gone/clang')
        with mock.patch.object(native.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'clang'):
                ctx.run(['tool'], stage='build')
            run.assert_not_called()
        ctx.plan.pop('native')
        with self.assertRaisesRegex(ValueError, 'completed toolchain preflight'):
            ctx.run(['tool'], stage='build')

    def test_context_run_dispatches_native_and_keeps_the_host_sandbox(self):
        native_ctx = self.context()
        with mock.patch.object(native, 'run_native', return_value='ran') as dispatch:
            self.assertEqual(native_ctx.run(['x'], stage='install'), 'ran')
        dispatch.assert_called_once_with(native_ctx, ['x'], 'install', 600)
        host = self.device.plan(mode='host', env={})
        host['port']['test'] = {}
        ctx = BuildContext(self.root, self.root, self.root / 'src', host, None, None)
        with mock.patch.object(native, 'run_native') as dispatch, \
                mock.patch('core.context.compiler_env', return_value={}), \
                mock.patch('core.context.host_cxx', return_value=None), \
                mock.patch('core.context.subprocess.run') as run:
            ctx.run(['true'])
        dispatch.assert_not_called()
        self.assertEqual(run.call_args.args[0][0], 'bwrap')

    # ---------------------------------------------------------------- source, wheel, linkage

    def recipe(self):
        recipe = self.root / 'recipe'
        (recipe / 'patches').mkdir(parents=True)
        content = b'diff --git a/demo.txt b/demo.txt\n--- a/demo.txt\n+++ b/demo.txt\n@@ -1 +1 @@\n-a\n+b\n'
        (recipe / 'patches/0001-demo.patch').write_bytes(content)
        return recipe, [{'file': 'patches/0001-demo.patch', 'sha256': hashlib.sha256(content).hexdigest()}]

    def test_prepare_source_fetches_unpacks_and_patches_with_git_from_path(self):
        recipe, patches = self.recipe()
        source = self.root / 'pkg-1.0'
        source.mkdir()
        (source / 'demo.txt').write_text('a\n')
        archive = self.root / 'pkg.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            tar.add(source, arcname='pkg-1.0')
        shutil.rmtree(source)
        git = executable(self.root / 'pathbin/git')
        plan = self.device.plan(patches=patches)
        # git is found on the operator's PATH at preflight time and recorded from there.
        plan['native'] = self.record(llvm=self.device.llvm, path=str(git.parent))
        bare = self.device.plan(patches=patches)
        bare['native'] = self.record(llvm=self.device.llvm, path=False)
        work = self.root / 'work'
        with mock.patch.object(native, 'fetch', return_value=archive), \
                mock.patch.object(native.subprocess, 'run') as run, redirect_stdout(io.StringIO()) as out:
            unpacked = native.prepare_source(recipe, plan, work, self.root / 'cache')
            self.assertEqual(unpacked, work / 'unpacked/pkg-1.0')
            self.assertTrue((work / 'resources').is_dir())
            self.assertIn('Patch: patches/0001-demo.patch', out.getvalue())
            argv, kwargs = run.call_args.args[0], run.call_args.kwargs
            self.assertEqual([str(part) for part in argv],
                             [str(git), 'apply', '--no-index', '-p1', '--directory=unpacked/pkg-1.0',
                              str(recipe / 'patches/0001-demo.patch')])
            self.assertEqual((kwargs['cwd'], kwargs['check'], kwargs['umask']), (work, True, 0o022))
            # git runs with the fixed whitelist environment: its directory follows the system ones.
            self.assertEqual(kwargs['env']['PATH'],
                             f'{self.device.bin}:/usr/local/bin:/usr/bin:/bin:{git.parent}')
            self.assertEqual(kwargs['env']['HOME'], str(work / 'home'))
            self.assertEqual(kwargs['env']['LD_LIBRARY_PATH'], str(self.device.library.parent))
            self.assertEqual(kwargs['env']['TZ'], 'UTC')
            # A plan whose preflight found no git is refused before git is run.
            with self.assertRaisesRegex(ValueError, native.GIT_REQUIRED):
                native.prepare_source(recipe, bare, self.root / 'work2', self.root / 'cache')
            run.assert_called_once()

    def test_build_setuptools_runs_the_frontend_and_returns_the_single_wheel(self):
        ctx = self.context()
        dist = ctx.work / 'dist'
        produced = dist / f'demo-1.0-{TAG}.whl'

        def frontend(argv, **kwargs):
            self.assertEqual((argv[-3], argv[-2], argv[-1]), ('--outdir', dist, ctx.source))
            self.assertIn('--no-isolation', argv)
            self.assertEqual(list(dist.iterdir()), [])
            produced.write_bytes(b'wheel')
        with mock.patch.object(ctx, 'run', side_effect=frontend) as run, \
                mock.patch('backends.pep517._check_project') as project:
            self.assertEqual(native.build_setuptools(ctx), produced)
            # No -I or -E: either would drop the fixed PYTHONHASHSEED before setuptools sees it.
            argv = run.call_args.args[0]
            self.assertEqual(argv[:7], [sys.executable, '-P', '-s', '-B', '-m', 'build', '--wheel'])
            self.assertNotIn('-I', argv)
            self.assertNotIn('-E', argv)
            project.assert_called_once_with(ctx.source, 'setuptools')
            # A planted dist directory is refused before the frontend runs.
            with self.assertRaises(FileExistsError):
                native.build_setuptools(ctx)
            # A frontend that leaves two wheels behind is refused as well. As in a real run, the
            # executor creates the work directory; build_setuptools() only creates dist/ inside it.
            two = BuildContext(self.root, self.root / 'fresh', ctx.source, ctx.plan, None, None)
            two.work.mkdir()

            def two_wheels(argv, **kwargs):
                (two.work / 'dist' / f'demo-1.0-{TAG}.whl').write_bytes(b'one')
                (two.work / 'dist' / f'demo-2.0-{TAG}.whl').write_bytes(b'two')
            with mock.patch.object(two, 'run', side_effect=two_wheels), \
                    self.assertRaisesRegex(ValueError, 'exactly one regular wheel'):
                native.build_setuptools(two)
        other = BuildContext(self.root, ctx.work, ctx.source,
                             self.device.plan(port={'ecosystem': {'name': 'python', 'backend': 'maturin'}}), None, None)
        with mock.patch.object(other, 'run') as run, self.assertRaisesRegex(ValueError, 'plain setuptools'):
            native.build_setuptools(other)
        run.assert_not_called()

    def wheel_at(self, work, *, needed=(SONAME, 'libc.so'), rpath=None):
        dist = work / 'dist'
        dist.mkdir(parents=True, exist_ok=True)
        return wheel(dist / f'demo-1.0-{TAG}.whl',
                     {EXTENSION: elf(needed=needed, rpath=rpath), 'demo/__init__.py': b''})

    def test_check_linkage_records_the_runtime_library_and_refuses_build_tree_paths(self):
        work = self.root / 'a'
        original = self.wheel_at(work)
        result = native.check_linkage(self.device.plan(), original, original)
        self.assertEqual(result['status'], 'native')
        self.assertFalse(result['equivalent'])
        self.assertEqual(result['before_sign'], {'elf_members': 1, 'extensions': 1,
                                                 'libpython': {SONAME: 1}, 'rpath': {}})
        # A search path into the wheel's own build tree is refused: the tree is deleted afterwards.
        # (DynamicELF.rpath() reads DT_RPATH, tag 15, and DT_RUNPATH, tag 29, alike.)
        leak_work = self.root / 'b'
        leak = self.wheel_at(leak_work, rpath=f'{leak_work}/build/lib')
        self.assertEqual(native._linkage(leak)['rpath'], {EXTENSION: [f'{leak_work}/build/lib']})
        with self.assertRaisesRegex(ValueError, 'temporary build tree'):
            native.check_linkage(self.device.plan(), leak, leak)
        changed = self.wheel_at(self.root / 'c', needed=('libc.so',))
        self.assertEqual(native.check_linkage(self.device.plan(), changed, changed)['before_sign']['libpython'],
                         {'none': 1})
        with self.assertRaisesRegex(ValueError, 'stay in dist/'):
            native.check_linkage(self.device.plan(), original, changed)
        with self.assertRaisesRegex(ValueError, 'self-sign changed'):
            native.check_linkage(self.device.plan(self_sign=True), original, changed)

    # ---------------------------------------------------------------- executor chain

    def test_native_build_chain_finalizes_audits_and_tests_before_claiming_a_pass(self):
        ctx = self.context()
        original = self.wheel_at(ctx.work)
        calls = []

        def step(name, result):
            def run(*args, **kwargs):
                calls.append(name)
                return result
            return run
        fix = {'member': 'demo-1.0.dist-info/METADATA', 'inserted': 'Description-Content-Type: text/markdown',
               'source': 'PKG-INFO'}

        def finalize_step(wheel, port, sign, *, source, report):
            calls.append('finalize')
            report['metadata_fix'] = fix
            return original
        with mock.patch.object(native, 'build_setuptools', side_effect=step('build', original)), \
                mock.patch.object(reproducible, 'finalize_native', side_effect=finalize_step) as finalize, \
                mock.patch.object(executor, 'audit', side_effect=step('audit', {'sha256': 'a' * 64})), \
                mock.patch.object(native, 'check_linkage', side_effect=step('linkage', {'status': 'native'})), \
                mock.patch.object(executor, 'verify', side_effect=step('verify', None)) as verify, \
                mock.patch.object(executor, '_host_tests', side_effect=step('tests', None)) as tests, \
                redirect_stdout(io.StringIO()) as out:
            summary = {}
            executor._native_build(ctx, summary)
        # The unpacked source root goes to finalize_native for its deterministic METADATA repair,
        # and what it reports about that repair becomes a field of the summary.
        self.assertEqual(finalize.call_args.args, (original, ctx.plan['port'], ctx.plan['self_sign']))
        self.assertEqual(list(finalize.call_args.kwargs), ['source', 'report'])
        self.assertEqual(finalize.call_args.kwargs['source'], ctx.source)
        self.assertEqual(summary['metadata_fix'], fix)
        # After the tests both the tested wheel and the unsigned wheel are verified again.
        self.assertEqual(calls, ['build', 'finalize', 'audit', 'linkage', 'verify', 'tests', 'verify', 'verify'])
        self.assertEqual(tests.call_args.args[1], original)
        self.assertEqual([(call.args[0], call.args[1]) for call in verify.call_args_list],
                         [(original, 'a' * 64)] * 3)
        self.assertIn(f'demo-1.0-{TAG}.whl: {{"sha256": "{"a" * 64}"}}', out.getvalue())
        self.assertIn('Compiler: OHOS clang version 15.0.4 (build)', out.getvalue())
        self.assertEqual(summary['native'], ctx.plan['native'])
        self.assertEqual(summary['target_link'], {'status': 'native'})
        self.assertEqual(summary['native_tests'], ['python tests/check.py'])
        self.assertEqual(summary['tested_wheel'], str(original.relative_to(ctx.work)))
        self.assertEqual((summary['tested_sha256'], summary['test_status'], summary['signing_status']),
                         ('a' * 64, 'passed', 'unsigned'))
        self.assertIsNone(summary['self_signed_wheel'])
        self.assertIn('clang version 15.0.4', json.dumps(summary))

    def test_a_finalize_failure_stops_before_audit_or_tests(self):
        ctx = self.context()
        original = self.wheel_at(ctx.work)
        with mock.patch.object(native, 'build_setuptools', return_value=original), \
                mock.patch.object(reproducible, 'finalize_native', side_effect=ValueError('foreign wheel')), \
                mock.patch.object(executor, 'audit') as audit, mock.patch.object(executor, '_host_tests') as tests, \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, 'foreign wheel'):
                executor._native_build(ctx, {})
            audit.assert_not_called()
            tests.assert_not_called()

    def test_signed_wheel_is_audited_tested_and_its_linkage_compared(self):
        ctx = self.context(self_sign=True)
        original = self.wheel_at(ctx.work)
        signed_target = ctx.work / 'dist-signed' / original.name
        signed_target.parent.mkdir()
        shutil.move(str(self.wheel_at(self.root / 'signed')), signed_target)

        def audit(path, port, ohos):
            return {'sha256': 'a' * 64 if path == original else 'b' * 64}
        with mock.patch.object(native, 'build_setuptools', return_value=original), \
                mock.patch.object(reproducible, 'finalize_native', return_value=signed_target), \
                mock.patch.object(executor, 'audit', side_effect=audit), \
                mock.patch.object(native, 'check_linkage', return_value={'status': 'native'}) as linkage, \
                mock.patch.object(executor, 'verify') as verify, \
                mock.patch.object(executor, '_host_tests') as tests, \
                redirect_stdout(io.StringIO()):
            summary = {}
            executor._native_build(ctx, summary)
        self.assertEqual(linkage.call_args.args[1:], (original, signed_target))
        self.assertEqual(tests.call_args.args[1], signed_target)
        # The wheel that was tested (the signed one) is verified before and after the tests,
        # then the unsigned wheel in dist/ is verified against its own audit.
        self.assertEqual([(call.args[0], call.args[1]) for call in verify.call_args_list],
                         [(signed_target, 'b' * 64), (signed_target, 'b' * 64), (original, 'a' * 64)])
        self.assertEqual((summary['signing_status'], summary['tested_wheel'], summary['tested_sha256']),
                         ('self-signed', str(signed_target.relative_to(ctx.work)), 'b' * 64))
        self.assertEqual(summary['self_signed_wheel'], str(signed_target.relative_to(ctx.work)))
        self.assertEqual(summary['wheel'], str(original.relative_to(ctx.work)))

    def test_execute_refuses_cross_inputs_for_native_and_uses_the_native_path(self):
        with mock.patch.object(executor, 'check_support'):
            with self.assertRaisesRegex(ValueError, 'native cannot use cross SDK'):
                executor.execute(self.root, self.device.plan(), self.root, self.root / 'sdk', self.root / 'headers')
        out = self.root / 'out'
        out.mkdir()
        plan = self.device.plan()
        plan['native'] = self.record(llvm=self.device.llvm)
        with mock.patch.object(executor, 'check_support'), \
                mock.patch.object(native, 'prepare_source', return_value=out / 'src') as prepare, \
                mock.patch.object(executor, '_native_build') as build, redirect_stdout(io.StringIO()) as printed:
            summary = executor.execute(self.root, plan, out)
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.args[2].parent, out)
        self.assertEqual(build.call_args.args[0].sdk, None)
        self.assertEqual(summary['mode'], 'native')
        self.assertIn('PASS: native wheel audited, installed and functionally tested on OHOS', printed.getvalue())
        self.assertEqual(len(list(out.glob('*/local-summary.json'))), 1)


if __name__ == '__main__':
    unittest.main()

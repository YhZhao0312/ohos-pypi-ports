"""Offline tests for the CPython 3.12 pilot runtime resolver."""
import json
from pathlib import Path
import platform
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'builders'))
from core.runtime import compiler_env, resolve_runtime

# The host and cross probes only run on a Linux build host; on a HarmonyOS PC the interpreter is
# itself the native environment. Decided the same way as core.runtime._probe.
OHOS_PC = (sys.platform.lower() in ('ohos', 'openharmony', 'harmonyos')
           or platform.system().lower() in ('ohos', 'openharmony', 'harmonyos'))
LINUX_BUILD_HOST = sys.platform == 'linux' and not OHOS_PC


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry = root / 'runtimes.json'
        self.sdk = root / 'native'
        self.sdk.mkdir()
        self.package = self.sdk / 'oh-uni-package.json'
        self.package.write_text('{"apiVersion":"26", "version":"26.0.1.130"}')
        self.headers = root / 'python-dev'
        self.headers.mkdir()
        for name in ('Python.h', 'pyconfig.h'):
            (self.headers / name).touch()
        self.patchlevel = self.headers / 'patchlevel.h'
        self.patchlevel.write_text('#define PY_VERSION  "3.12.9"\n')
        self.entry = {'name': 'python', 'version': '3.12.9', 'arch': 'aarch64', 'api_level': 26,
                      'abi_generation': 2, 'abi_tag': 'cp312', 'kernel': None,
                      'artifact': {'url': 'https://example.invalid/python.tar.zst', 'sha256': 'a' * 64},
                      'linkage': 'shared-lib', 'bundled_libs': ['libffi']}
        self.data = {'schema_version': 1, 'kind': 'runtimes', 'ecosystem': 'python',
                     'default': ['python-3.12'], 'runtimes': {'python-3.12': self.entry}}

    def register(self, **changes):
        self.registry.write_text(json.dumps(dict(self.data, **changes)))

    def cross(self, key=None):
        return resolve_runtime(self.registry, key, 'cross', self.sdk, self.headers)

    def test_local_host(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        runtime = resolve_runtime(self.registry, None, 'host', None, None)
        self.assertEqual(runtime['source'], 'local-probe')
        self.assertEqual(runtime['name'], 'python')
        self.assertEqual(runtime['key'], 'python-3.12')
        self.assertEqual(runtime['version'], platform.python_version())
        self.assertEqual(runtime['arch'], platform.machine())
        for field in ('api_level', 'abi_generation', 'artifact'):
            self.assertIsNone(runtime[field])
        self.assertEqual(resolve_runtime(self.registry, 'python-3.12', 'host', None, None), runtime)
        self.assertEqual(compiler_env('host', runtime, None, None),
                         {'CC': 'gcc', 'AR': 'ar', 'LDSHARED': 'gcc -shared', 'CFLAGS': '-fPIC -O2'})

    def test_local_cross(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        runtime = self.cross('python-3.12')
        self.assertEqual(runtime, self.cross())
        self.assertEqual(runtime['source'], 'local-probe')
        self.assertEqual(runtime['version'], '3.12.9')
        self.assertEqual(runtime['arch'], 'aarch64')
        self.assertEqual(runtime['api_level'], 26)
        self.assertIsNone(runtime['artifact'])
        self.assertIsNone(runtime['abi_generation'])
        target = f'{self.sdk}/llvm/bin/clang --target=aarch64-linux-ohos --sysroot={self.sdk}/sysroot'
        self.assertEqual(compiler_env('cross', runtime, self.sdk, self.headers), {
            'CC': target, 'AR': f'{self.sdk}/llvm/bin/llvm-ar', 'LDSHARED': target + ' -shared',
            'CFLAGS': '-fPIC -O2', 'CPPFLAGS': f'-I{self.headers}', 'OHOS_CROSS_COMPILE': '1',
            '_PYTHON_HOST_PLATFORM': 'ohos-aarch64', 'SETUPTOOLS_EXT_SUFFIX': '.cpython-312-aarch64-linux-ohos.so',
        })

    def test_local_key_is_exact(self):
        for key in ('', 'python-3.1', 'python-3.120', 'python-3.13', 'cpython-3.12', 'python-3.12-extra'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.cross(key)

    def test_registered_default_and_explicit_selection(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        entries = self.data['runtimes']
        entries['python-3.13'] = dict(self.entry, version='3.13.1', abi_tag='cp313')
        entries['alternate'] = dict(self.entry, abi_generation=3)
        self.register(default=['python-3.13', 'python-3.12'])
        self.assertEqual(self.cross(), dict(self.entry, key='python-3.12', source='registry'))
        self.assertEqual(self.cross('alternate')['abi_generation'], 3)
        for key in ('unknown', 'python-3.13'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.cross(key)
        self.register(default=['python-3.13'])
        with self.assertRaises(ValueError):
            self.cross()
        self.assertEqual(self.cross('python-3.12')['key'], 'python-3.12')

    def test_registered_host_checks_interpreter(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        self.entry.update(version=platform.python_version(), arch=platform.machine())
        self.register()
        runtime = resolve_runtime(self.registry, None, 'host', None, None)
        self.assertEqual(runtime['source'], 'registry')
        self.entry['version'] = '3.12.999'
        self.register()
        with self.assertRaisesRegex(ValueError, 'version'):
            resolve_runtime(self.registry, None, 'host', None, None)

    def test_registered_mismatch(self):
        # Outside a Linux build host the cross probe refuses before any entry is compared, so every
        # case is rejected with the probe's message rather than the field it varies.
        refusal = None if LINUX_BUILD_HOST else 'cross mode requires Linux'
        for field, value in [('version', '3.12.15'), ('arch', 'x86_64'), ('api_level', 25),
                             ('name', 'pypy'), ('abi_tag', 'cp313')]:
            self.register(runtimes={'python-3.12': dict(self.entry, **{field: value})})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, refusal or field):
                self.cross('python-3.12')
        self.register(default=['python-3.13'], runtimes={'python-3.13': self.entry})
        with self.assertRaisesRegex(ValueError, refusal or 'key'):
            self.cross()

    def test_invalid_registry_never_falls_back(self):
        for changes in [{'kind': 'port'}, {'schema_version': True}, {'ecosystem': 'other'},
                        {'default': []}, {'default': ['missing']}, {'default': ['python-3.12'] * 2},
                        {'runtimes': {}}, {'runtimes': {'python-3.12': dict(self.entry, abi_generation=0)}},
                        {'runtimes': {'python-3.12': dict(self.entry, artifact=None)}}]:
            self.register(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.cross()
        for text in ('{', '[]', '{"kind":"port","kind":"runtimes"}'):
            self.registry.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.cross()

    def test_header_macros_and_sdk_api(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        self.package.write_text('{"apiVersion": 25}')
        self.patchlevel.write_text('#define PY_MAJOR_VERSION 3\n#define PY_MINOR_VERSION 12\n'
                                   '#define PY_MICRO_VERSION 10\n')
        runtime = self.cross()
        self.assertEqual(runtime['version'], '3.12.10')
        self.assertEqual(runtime['api_level'], 25)
        for text in ('', '#define PY_VERSION "3.13.0"', '#define PY_VERSION "3.12"',
                     self.patchlevel.read_text() + '#define PY_VERSION "3.12.9"'):
            self.patchlevel.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.cross()
        self.patchlevel.unlink()
        with self.assertRaises(ValueError):
            self.cross()

    def test_invalid_sdk(self):
        for api in (None, True, 0, -1, 26.5, '26.0.1'):
            self.package.write_text(json.dumps({'apiVersion': api}))
            with self.subTest(api=api), self.assertRaises(ValueError):
                self.cross()
        self.package.unlink()
        with self.assertRaises(ValueError):
            self.cross()

    def test_compiler_rechecks_target_and_headers(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        runtime = self.cross()
        self.package.write_text('{"apiVersion": 27}')
        with self.assertRaisesRegex(ValueError, 'api_level'):
            compiler_env('cross', runtime, self.sdk, self.headers)
        runtime = self.cross()
        (self.headers / 'pyconfig.h').unlink()
        with self.assertRaisesRegex(ValueError, 'headers'):
            compiler_env('cross', runtime, self.sdk, self.headers)

    def test_modes_and_inputs(self):
        for mode, sdk, headers in [('unknown', None, None), ('host', self.sdk, self.headers),
                                   ('cross', self.sdk, None), ('cross', None, self.headers)]:
            with self.subTest(mode=mode, sdk=sdk), self.assertRaises(ValueError):
                resolve_runtime(self.registry, None, mode, sdk, headers)
        with patch('sys.platform', 'darwin'), self.assertRaisesRegex(ValueError, 'Linux'):
            resolve_runtime(self.registry, None, 'host', None, None)

    def test_linux_is_not_native_even_with_ohos_registry(self):
        if OHOS_PC:
            self.skipTest('前提是构建主机不是鸿蒙 PC；真机请用 test_native 覆盖 native 分支')
        for registered in (False, True):
            if registered:
                self.register()
            with self.subTest(registered=registered), self.assertRaisesRegex(ValueError, 'HarmonyOS/OHOS'):
                resolve_runtime(self.registry, None, 'native', None, None)
        with self.assertRaisesRegex(ValueError, 'HarmonyOS/OHOS'):
            compiler_env('native', self.entry, None, None)

    def test_native_probe_uses_running_interpreter(self):
        with patch('sys.platform', 'ohos'), patch('platform.machine', return_value='aarch64'):
            runtime = resolve_runtime(self.registry, None, 'native', None, None)
            self.assertEqual(runtime['version'], platform.python_version())
            self.assertEqual(runtime['arch'], 'aarch64')
            self.assertIsNone(runtime['api_level'])
            self.assertNotIn('OHOS_CROSS_COMPILE', compiler_env('native', runtime, None, None))


if __name__ == '__main__':
    unittest.main()

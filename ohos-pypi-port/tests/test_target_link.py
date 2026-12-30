"""Tests for the optional strict link mode: builders/common/target_link.py and its wiring into
the plan, compiler environment, sandbox and executor. No target runtime is available here: the
library below is a stand-in built for these tests, and nothing claims a device result.
Run from the repository root:

    python -I -m unittest discover -s tests
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from common import target_link as tl  # noqa: E402
from common.target_link import LIBRARY_DIR, LINK_ARGS, LINK_NAME, SONAME, REQUIRED  # noqa: E402
from core import context as context_module  # noqa: E402
from core.context import BuildContext  # noqa: E402
from core.executor import check_support  # noqa: E402
from core.plan import create_plan  # noqa: E402
from core.runtime import compiler_env  # noqa: E402

# The compiler environment and the sandbox serve a Linux build host only; on a HarmonyOS PC the
# interpreter is itself the native environment. Decided the same way as core.runtime._probe.
OHOS_PC = (sys.platform.lower() in ('ohos', 'openharmony', 'harmonyos')
           or platform.system().lower() in ('ohos', 'openharmony', 'harmonyos'))
LINUX_BUILD_HOST = sys.platform == 'linux' and not OHOS_PC

RUNTIME = {'key': 'python-3.12', 'name': 'python', 'version': '3.12.9',
           'arch': 'aarch64', 'abi_generation': 1, 'api_level': 26}
EXTENSION = 'demo/_demo.cpython-312-aarch64-linux-ohos.so'
STRICT_FLAGS = ('-L/target-python -Wl,--push-state -Wl,--no-as-needed -lpython3.12 '
                '-Wl,--pop-state -Wl,--no-undefined')
SDK = Path(os.environ.get('OHOS_NATIVE', str(Path.home() / 'command-line-tools/sdk/default/openharmony/native')))
HOST_LIB = Path(sys.base_prefix) / 'lib' / __import__('sysconfig').get_config_var('INSTSONAME')


def elf(*, machine=183, kind=3, wide=2, endian=1, soname=SONAME, needed=('libc.so',), symbols=None,
        py_version=(3, 12, 9), interp=False, rpath=None):
    """A minimal ELF64 shared object: one PT_LOAD, PT_DYNAMIC, DT_HASH and a dynamic symbol table."""
    symbols = ([(name, 2) for name in sorted(REQUIRED)] + [(f'Py_stub{i}', 2) for i in range(600)]
               if symbols is None else symbols)
    strings = bytearray(b'\0')

    def string(text):
        if not text:
            return 0
        index = len(strings)
        strings.extend(text.encode() + b'\0')
        return index

    names = [(string(name), typ) for name, typ in symbols]
    version = string('Py_Version') if py_version else 0
    interp_index = string('/loader') if interp else 0
    entries = [(14, string(soname)), *((1, string(name)) for name in needed), (15, string(rpath))]
    entries = [(tag, value) for tag, value in entries if value] + [(0, 0)]
    dynamic = [(4, 'hash'), (5, 'str'), (6, 'sym'), (10, len(strings)), (11, 24)]  # STRSZ: every string
    count = 1 + len(names) + bool(py_version)
    phnum = 2 + interp
    str_off = 64 + 56 * phnum
    hash_off = (str_off + len(strings) + 3) & ~3
    sym_off = (hash_off + 8 + 4 * (1 + count) + 7) & ~7
    data_off = sym_off + 24 * count
    code_off = data_off + 8
    dyn_off = (code_off + 4 + 7) & ~7
    total = dyn_off + 16 * (len(dynamic) + len(entries))
    header = (b'\x7fELF' + bytes((wide, endian, 1)) + bytes(9)
              + struct.pack('<HHIQQQIHHHHHH', kind, machine, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0))
    assert len(header) == 64
    segments = [(1, 5, 0, 0, total), (2, 6, dyn_off, dyn_off, 16 * (len(dynamic) + len(entries)))]
    if interp:
        segments.append((3, 4, str_off + interp_index, str_off + interp_index + 1, 8))
    data = bytearray(total)
    data[:64] = header
    for i, (typ, flags, offset, address, size) in enumerate(segments):
        struct.pack_into('<IIQQQQQQ', data, 64 + 56 * i, typ, flags, offset, address, 0, size, size, 0x1000)
    data[str_off:str_off + len(strings)] = strings
    struct.pack_into('<II', data, hash_off, 1, count)
    struct.pack_into('<I', data, hash_off + 8, 1)
    for i, (name, typ) in enumerate([*names, (version, 1)], 1):
        value, size = (data_off, 8) if typ == 1 else (code_off, 4)
        struct.pack_into('<IBBHQQ', data, sym_off + 24 * i, name, 0x10 | typ, 0, 1, value, size)
    struct.pack_into('<Q', data, data_off, 0 if py_version is None else
                     (py_version[0] << 24) | (py_version[1] << 16) | (py_version[2] << 8))
    struct.pack_into('<I', data, code_off, 0xd65f03c0)
    offsets = {'hash': hash_off, 'str': str_off, 'sym': sym_off}
    for i, (tag, value) in enumerate([*dynamic, *entries]):
        struct.pack_into('<QQ', data, dyn_off + 16 * i, tag, offsets.get(value, value))
    return bytes(data)


def wheel(path, members):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return path


class SyntheticCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.library = self.base / 'lib' / SONAME
        self.library.parent.mkdir()
        self.library.write_bytes(elf())


class ValidateLibraryTests(SyntheticCase):
    def test_accepts_a_target_runtime_file(self):
        data = self.library.read_bytes()
        self.assertEqual(tl.validate_library(data, '3.12.9'),
                         {'soname': SONAME, 'version': '3.12.9', 'sha256': hashlib.sha256(data).hexdigest()})
        # The CPython release level and serial do not take part in the version.
        self.assertEqual(tl.validate_library(elf(py_version=(3, 12, 9)), '3.12.9')['version'], '3.12.9')

    def test_rejects_wrong_architecture_class_and_type(self):
        for data, pattern in ((elf(machine=62), 'AArch64'), (elf(machine=183, wide=1), 'ELF64'),
                             (elf(endian=2), 'ELF64'), (elf(kind=2), 'ET_DYN'),
                             (elf(interp=True), 'PT_INTERP'), (elf()[:200], 'truncated'),
                             (b'not an ELF', 'ELF64')):
            with self.subTest(pattern=pattern, size=len(data)), self.assertRaisesRegex(ValueError, pattern):
                tl.validate_library(data, '3.12.9')

    def test_rejects_wrong_version(self):
        for data, pattern in ((elf(py_version=(3, 12, 14)), '3.12.14 differs from the target runtime 3.12.9'),
                             (elf(py_version=(3, 11, 9)), 'not a CPython 3.12 runtime'),
                             (elf(py_version=None), 'Py_Version')):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                tl.validate_library(data, '3.12.9')

    def test_rejects_files_that_are_not_the_target_runtime(self):
        few = [(name, 2) for name in sorted(REQUIRED)] + [(f'Py_stub{i}', 2) for i in range(3)]
        for data, pattern in ((elf(soname='libpython3.12.so'), 'DT_SONAME'),
                             (elf(soname=None), 'DT_SONAME.*None'),
                             (elf(needed=('libc.so.6',)), 'expected a dependency on the target libc\\.so'),
                             (elf(needed=('libc.so.6', 'libc.so')), 'DT_NEEDED.*libc\\.so\\.6'),
                             (elf(symbols=few), 'not a CPython runtime'),
                             (elf(symbols=[s for s in few if s[0] != 'Py_GetVersion']), 'Py_GetVersion')):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                tl.validate_library(data, '3.12.9')

    @unittest.skipUnless(HOST_LIB.is_file(), 'needs the build interpreter itself to use a shared libpython')
    def test_rejects_the_build_interpreters_own_libpython(self):
        if OHOS_PC:
            self.skipTest('真机的构建解释器就是目标架构，拒绝路径只在交叉主机上有意义')
        with self.assertRaisesRegex(ValueError, 'AArch64'):
            tl.validate_library(HOST_LIB.read_bytes(), platform.python_version())


class TargetLinkTests(SyntheticCase):
    def test_without_a_library_the_pilot_is_marked_not_equivalent(self):
        link = tl.target_link(None, RUNTIME)
        self.assertEqual(link, {'status': 'experimental', 'equivalent': False, 'reason': tl.PILOT_REASON,
                                'library': None, 'path': None, 'link_args': []})
        self.assertEqual(tl.check_link(link), link)

    def test_names_the_real_runtime_file_for_strict_mode(self):
        link = tl.target_link(self.library, RUNTIME)
        self.assertEqual(link, {'status': 'strict', 'equivalent': False, 'reason': tl.STRICT_REASON,
                                'library': {'soname': SONAME, 'version': '3.12.9',
                                            'sha256': hashlib.sha256(self.library.read_bytes()).hexdigest()},
                                'path': str(self.library), 'link_args': shlex.split(STRICT_FLAGS)})
        self.assertEqual(tl.check_link(link), link)
        self.assertEqual(tl.library_file(link), (self.library, LIBRARY_DIR / LINK_NAME))

    def test_rejects_legacy_unscoped_or_incomplete_strict_flags(self):
        link = tl.target_link(self.library, RUNTIME)
        flags = shlex.split(STRICT_FLAGS)
        for args in (['-L/target-python', '-lpython3.12'],
                     [arg for arg in flags if arg not in ('-Wl,--push-state', '-Wl,--pop-state')],
                     [arg for arg in flags if arg != '-Wl,--no-as-needed'],
                     [arg for arg in flags if arg != '-Wl,--pop-state'],
                     [arg for arg in flags if arg != '-Wl,--no-undefined'],
                     [*flags, '-Wl,-z,undefs']):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'invalid target link description'):
                tl.check_link(dict(link, link_args=args))

    def test_rejects_paths_that_are_not_that_file(self):
        link = self.base / 'link'
        link.mkdir()
        os.symlink(self.library, link / SONAME)
        for bad, pattern in (('lib/libpython3.12.so.1.0', 'absolute'), (self.base, SONAME),
                             (self.base / 'lib/libpython3.12.so', 'libpython3.12\\.so$'),
                             (link / SONAME, 'real path'), (self.base / 'missing' / SONAME, 'regular file')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, pattern):
                tl.target_link(bad, RUNTIME)

    def test_rejects_a_changed_or_inconsistent_description(self):
        link = tl.target_link(self.library, RUNTIME)
        with self.assertRaisesRegex(ValueError, 'differs from the target runtime'):
            tl.target_link(self.library, dict(RUNTIME, version='3.12.14'))
        self.library.write_bytes(elf(py_version=(3, 12, 9), needed=('libc.so', 'libm.so')))
        with self.assertRaisesRegex(ValueError, 'changed since it was validated'):
            tl.library_file(link)
        with self.assertRaisesRegex(ValueError, 'no target libpython'):
            tl.library_file(tl.target_link(None, RUNTIME))
        for change, pattern in (('status', 'description'), ('equivalent', 'description'),
                                ('path', 'inconsistent'), ('library', 'library record')):
            for value in ({'status': 'verified'}, {'equivalent': True}, {'path': None},
                          {'library': {'soname': SONAME, 'version': '3.12.9', 'sha256': 'abc'}},
                          {'path': '/x/other.so'}):
                with self.subTest(change=change, value=value), self.assertRaises(ValueError):
                    tl.check_link(dict(link, **value))
        pilot = dict(tl.target_link(None, RUNTIME), link_args=list(LINK_ARGS))
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            tl.check_link(pilot)
        with self.assertRaisesRegex(ValueError, 'must not name a library'):
            tl.check_link(dict(pilot, link_args=[], library=link['library']))


class CheckWheelTests(SyntheticCase):
    """Wheel members: a CPython extension, a SQLite-style tool without PyInit_ and a non-ELF file."""
    def setUp(self):
        super().setUp()
        self.init = [('PyInit_demo', 2)]
        self.wheel = self.base / 'demo-1.0-cp312-cp312-ohos_aarch64.whl'

    def members(self, extension_needed=(SONAME, 'libc.so'), tool=True, rpath=None):
        return {'demo/__init__.py': b'', EXTENSION: elf(symbols=self.init, needed=extension_needed, rpath=rpath),
                **({'demo/sqlite_extra_binaries/tool': elf(interp=True, needed=extension_needed,
                                                          symbols=[('sqlite3_extension_init', 2)])}
                   if tool else {})}

    def test_strict_mode_requires_every_extension_to_link_the_soname(self):
        strict = tl.target_link(self.library, RUNTIME)
        wheel(self.wheel, self.members())
        self.assertEqual(tl.check_wheel(self.wheel, strict),
                         {'elf_members': 2, 'extensions': 1, 'linked_extensions': 1, 'linked_others': 1, 'rpath': {}})
        wheel(self.wheel, self.members(extension_needed=('libc.so',)))
        with self.assertRaisesRegex(ValueError, f'{EXTENSION}: expected DT_NEEDED {SONAME}.*libc\\.so'):
            tl.check_wheel(self.wheel, strict)

    def test_strict_mode_rejects_search_paths_into_the_sandbox(self):
        strict = tl.target_link(self.library, RUNTIME)
        wheel(self.wheel, self.members(rpath='$ORIGIN/../demo.libs'))
        self.assertEqual(tl.check_wheel(self.wheel, strict)['rpath'], {EXTENSION: ['$ORIGIN/../demo.libs']})
        wheel(self.wheel, self.members(rpath='/target-python'))
        with self.assertRaisesRegex(ValueError, 'sandbox link directory'):
            tl.check_wheel(self.wheel, strict)

    def test_pilot_mode_refuses_any_unvalidated_libpython(self):
        pilot = tl.target_link(None, RUNTIME)
        wheel(self.wheel, self.members(extension_needed=('libc.so',), tool=False))
        report = tl.check_wheel(self.wheel, pilot)
        self.assertEqual((report['extensions'], report['linked_extensions'], report['linked_others']), (1, 0, 0))
        wheel(self.wheel, self.members())
        with self.assertRaisesRegex(ValueError, 'demo/sqlite_extra_binaries/tool: DT_NEEDED.*without --target-libpython'):
            tl.check_wheel(self.wheel, pilot)
        wheel(self.wheel, self.members(tool=False))
        with self.assertRaisesRegex(ValueError, f'{EXTENSION}: DT_NEEDED'):
            tl.check_wheel(self.wheel, pilot)

    def test_reports_the_member_of_a_malformed_elf(self):
        pilot = tl.target_link(None, RUNTIME)
        wheel(self.wheel, {EXTENSION: elf()[:-32]})
        with self.assertRaisesRegex(ValueError, f'{EXTENSION}: .*truncated ELF'):
            tl.check_wheel(self.wheel, pilot)
        wheel(self.wheel, {'demo/plain.so': b'\x7fELF' + bytes(70)})
        with self.assertRaisesRegex(ValueError, 'demo/plain.so: .*ELF64'):
            tl.check_wheel(self.wheel, tl.target_link(None, RUNTIME))


class WiringTests(SyntheticCase):
    def setUp(self):
        super().setUp()
        self.sdk = self.base / 'native'
        self.sdk.mkdir()
        (self.sdk / 'oh-uni-package.json').write_text('{"apiVersion":"26"}')
        self.headers = self.base / 'python-dev'
        self.headers.mkdir()
        for name in ('Python.h', 'pyconfig.h'):
            (self.headers / name).touch()
        (self.headers / 'patchlevel.h').write_text('#define PY_VERSION "3.12.9"\n')
        self.strict = tl.target_link(self.library, RUNTIME)
        self.pilot = tl.target_link(None, RUNTIME)
        self.recipe = self.base / 'a/aiocsv/1.4.1'
        self.recipe.mkdir(parents=True)
        (self.recipe / 'port.json').write_text(json.dumps({
            'schema_version': 1, 'kind': 'port', 'name': 'aiocsv', 'version': '1.4.1', 'patches': [],
            'provides': ['aiocsv'], 'platform_tag': 'ohos_aarch64', 'source': {'type': 'sdist'},
            'requirements': {'build': [], 'run': []},
            'ecosystem': {'name': 'python', 'backend': 'setuptools'}, 'test': {'commands': ['python tests/t.py']}}))

    def test_plan_states_the_link_mode_and_real_arguments(self):
        self.assertEqual(create_plan(self.recipe, RUNTIME, 'cross')['target_link'], self.pilot)
        self.assertEqual(create_plan(self.recipe, RUNTIME, 'cross', target_libpython=self.library)['target_link'],
                         self.strict)
        self.assertIsNone(create_plan(self.recipe, RUNTIME, 'host')['target_link'])
        with self.assertRaisesRegex(ValueError, 'cross builds only'):
            create_plan(self.recipe, RUNTIME, 'host', target_libpython=self.library)

    def test_compiler_environment_adds_link_flags_only_in_strict_mode(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        base = compiler_env('cross', RUNTIME, self.sdk, self.headers)
        self.assertNotIn('LDFLAGS', base)
        self.assertEqual(compiler_env('cross', RUNTIME, self.sdk, self.headers, self.pilot), base)
        self.assertEqual(compiler_env('cross', RUNTIME, self.sdk, self.headers, self.strict),
                         dict(base, LDFLAGS=STRICT_FLAGS))
        host = dict(RUNTIME, version=platform.python_version(), arch=platform.machine(), api_level=None,
                    abi_generation=None)
        self.assertEqual(compiler_env('host', host, None, None, self.strict), compiler_env('host', host, None, None))

    def test_support_rejects_recipe_link_flags_and_tampered_link_description(self):
        plan = create_plan(self.recipe, RUNTIME, 'cross', target_libpython=self.library)
        check_support(plan)
        with self.assertRaisesRegex(ValueError, 'cannot set LDFLAGS'):
            check_support(dict(plan, env={'LDFLAGS': '-L/x -lpython3.12'}))
        # A plan that states nothing is an ordinary pilot build, never a strict one. Its recipe
        # may set LDFLAGS; any resulting libpython linkage is then refused by check_wheel().
        check_support(dict(plan, target_link=None, env={'LDFLAGS': '-L/x'}))
        for change in ({'status': 'experimental'}, {'equivalent': True}, {'library': None}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'target link|target library'):
                check_support(dict(plan, target_link=dict(self.strict, **change)))

    def commands(self, plan, mode, sdk, headers):
        work = self.base / 'work'
        work.mkdir(exist_ok=True)
        ctx = BuildContext(self.base, work, work / 'src', dict(plan, mode=mode), sdk, headers)
        with mock.patch.object(context_module.subprocess, 'run') as run:
            ctx.run(['true'])
        cmd = run.call_args.args[0]
        return ([cmd[i + 1: i + 3] for i, part in enumerate(cmd) if part == '--ro-bind'],
                {cmd[i + 1]: cmd[i + 2] for i, part in enumerate(cmd) if part == '--setenv'})

    def test_sandbox_mounts_the_library_only_for_strict_cross_builds(self):
        if not LINUX_BUILD_HOST:
            self.skipTest('需要 Linux 构建主机')
        for mode, link, sdk, headers, selected in (('cross', self.strict, self.sdk, self.headers, True),
                                                   ('cross', self.pilot, self.sdk, self.headers, False),
                                                   ('host', self.strict, None, None, False)):
            with self.subTest(mode=mode, status=link['status']):
                runtime = (RUNTIME if mode == 'cross' else dict(RUNTIME, version=platform.python_version(),
                                                                arch=platform.machine(), api_level=None,
                                                                abi_generation=None))
                plan = {'mode': mode, 'runtime': runtime, 'env': {}, 'port': {'test': {}}, 'target_link': link}
                binds, env = self.commands(plan, mode, sdk, headers)
                self.assertEqual([b for b in binds if str(b[1]).startswith(str(LIBRARY_DIR))],
                                 [[str(self.library), str(LIBRARY_DIR / LINK_NAME)]] if selected else [])
                self.assertEqual('LDFLAGS' in env, selected)
                self.assertEqual(env.get('LDFLAGS'), STRICT_FLAGS if selected else None)
                # The real path of the library never enters the sandbox environment.
                self.assertNotIn(str(self.library), ' '.join(env.values()))

    def test_invalid_library_stops_before_bubblewrap_runs(self):
        self.library.write_bytes(elf(machine=62))
        plan = {'mode': 'cross', 'runtime': RUNTIME, 'env': {}, 'port': {'test': {}}, 'target_link': self.strict}
        work = self.base / 'work'
        work.mkdir(exist_ok=True)
        ctx = BuildContext(self.base, work, work / 'src', plan, self.sdk, self.headers)
        with mock.patch.object(context_module.subprocess, 'run') as run, self.assertRaisesRegex(ValueError, 'changed'):
            ctx.run(['true'])
        run.assert_not_called()


@unittest.skipUnless(LINUX_BUILD_HOST and SDK.joinpath('llvm/bin/clang').is_file() and shutil.which('bwrap')
                     and SDK.joinpath('sysroot').is_dir(),
                     'needs a Linux build host with the OHOS SDK clang, sysroot and bwrap')
class RealToolchainTests(SyntheticCase):
    """Links with the SDK inside the real sandbox against a stand-in library compiled here."""

    def setUp(self):
        super().setUp()
        self.headers = self.base / 'python-dev'
        self.headers.mkdir()
        for name in ('Python.h', 'pyconfig.h'):
            (self.headers / name).touch()
        (self.headers / 'patchlevel.h').write_text('#define PY_VERSION "3.12.9"\n')
        names = sorted(REQUIRED) + [f'Py_stub{i}' for i in range(600)]
        source = self.base / 'stub.c'
        source.write_text('const unsigned long Py_Version = (3ul << 24) | (12ul << 16) | (9ul << 8) | 0xFu;\n'
                          + ''.join(f'long {name}(long x) {{ return x; }}\n' for name in names))
        clang = SDK / 'llvm/bin/clang'
        subprocess.run([str(clang), '--target=aarch64-linux-ohos', f'--sysroot={SDK}/sysroot', '-shared', '-fPIC',
                        f'-Wl,-soname,{SONAME}', '-o', str(self.library), str(source)],
                       check=True, timeout=120, env={'PATH': '/usr/bin:/bin'}, capture_output=True)
        self.strict = tl.target_link(self.library, RUNTIME)
        self.assertEqual(self.strict['library']['version'], '3.12.9')

    def link(self, link, source, *, before=(), after=(), executor_flags=True):
        """Compose a distutils-style link command from the real compiler environment and run it.

        `before` is the caller's own state ahead of the executor's LDFLAGS; `after` follows them,
        where a recipe's additional libraries would appear. `executor_flags=False` keeps the
        library mounted but leaves out the executor's LDFLAGS, for a control that differs only
        in those flags.
        """
        env = compiler_env('cross', RUNTIME, SDK, self.headers, link)
        work = Path(tempfile.mkdtemp(prefix=f"work-{link['status']}-", dir=self.base))
        script = work / 'ext.c'
        script.write_text(source)
        output = work / '_demo.cpython-312-aarch64-linux-ohos.so'
        plan = {'mode': 'cross', 'runtime': RUNTIME, 'env': {}, 'port': {'test': {}}, 'target_link': link}
        ctx = BuildContext(self.base, work, work, plan, SDK, self.headers)
        flags = shlex.split(env.get('LDFLAGS', '')) if executor_flags else []
        ctx.run([*shlex.split(env['LDSHARED']), *before, *flags, *after,
                 '-o', str(output), str(script)], timeout=180)
        return output.read_bytes()

    def test_strict_flags_link_the_mounted_library_and_pilot_flags_do_not(self):
        needs_python = 'extern void *PyLong_FromLong(long);\nvoid *PyInit_demo(void) { return PyLong_FromLong(1); }\n'
        strict = self.link(self.strict, needs_python)
        self.assertEqual(tl.libpython(tl.DynamicELF(strict).needed), [SONAME])
        self.assertEqual(tl.DynamicELF(strict).rpath(), [])
        pilot = self.link(tl.target_link(None, RUNTIME), 'void *PyInit_demo(void) { return 0; }\n')
        self.assertEqual(tl.libpython(tl.DynamicELF(pilot).needed), [])

        def checked(data, link):
            return tl.check_wheel(wheel(self.base / f"{link['status']}-{len(data)}.whl", {EXTENSION: data}), link)

        self.assertEqual(checked(strict, self.strict)['linked_extensions'], 1)
        with self.assertRaisesRegex(ValueError, 'without --target-libpython'):
            checked(strict, tl.target_link(None, RUNTIME))
        self.assertEqual(checked(pilot, tl.target_link(None, RUNTIME))['linked_extensions'], 0)
        with self.assertRaisesRegex(ValueError, f'{EXTENSION}: expected DT_NEEDED {SONAME}'):
            checked(pilot, self.strict)

    def test_no_as_needed_keeps_libpython_without_a_direct_reference(self):
        # The extension never calls into libpython. ld.lld defaults to --no-as-needed, so the
        # scoped flag only proves itself against a caller state of --as-needed: distutils and
        # CMake recipes may both set it. The scoped --no-as-needed must keep DT_NEEDED anyway,
        # and the trailing --no-undefined must still be satisfied because nothing is unresolved.
        source = 'void *PyInit_demo(void) { return 0; }\n'
        as_needed = ('-Wl,--as-needed',)
        self.assertEqual(tl.libpython(tl.DynamicELF(self.link(self.strict, source, before=as_needed)).needed),
                         [SONAME])
        # Control: the same mounted library under the same caller state, without the executor's
        # scoped flags, is dropped, so the assertion above really depends on --no-as-needed.
        control = self.link(self.strict, source, before=as_needed, executor_flags=False,
                            after=('-L/target-python', '-lpython3.12'))
        self.assertEqual(tl.libpython(tl.DynamicELF(control).needed), [])

    def test_no_undefined_rejects_an_unresolved_symbol(self):
        # PyLong_FromLong is resolved by libpython; missing_demo_symbol is resolved nowhere.
        # --allow-shlib-undefined is the shared library default and would silently produce an
        # extension that fails to load; the executor's --no-undefined must fail the link.
        unresolved = ('extern void *PyLong_FromLong(long);\nextern void missing_demo_symbol(void);\n'
                      'void *PyInit_demo(void) { missing_demo_symbol(); return PyLong_FromLong(1); }\n')
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.link(self.strict, unresolved)
        self.assertNotEqual(raised.exception.returncode, 0)
        # Control: the same mounted library and source without the executor's flags pass under
        # the toolchain's shared library default, so the failure above came from --no-undefined.
        self.link(self.strict, unresolved, executor_flags=False,
                  after=('-L/target-python', '-lpython3.12'))

    def test_push_state_scopes_no_as_needed_to_libpython_only(self):
        # Under the caller's --as-needed state, libpython is kept by the scoped --no-as-needed.
        # A second library named after libpython is linked after --pop-state, inside the restored
        # caller state: with no reference to it the linker must drop it, proving that the scope
        # ended before any later input instead of leaking into the recipe's own libraries.
        extra = self.base / 'lib' / 'libpython-demo.so'
        extra_source = self.base / 'extra.c'
        extra_source.write_text('long demo_unused(long x) { return x; }\n')
        subprocess.run([str(SDK / 'llvm/bin/clang'), '--target=aarch64-linux-ohos', f'--sysroot={SDK}/sysroot',
                        '-shared', '-fPIC', '-o', str(extra), str(extra_source)],
                       check=True, timeout=120, env={'PATH': '/usr/bin:/bin'}, capture_output=True)
        needs_python = 'extern void *PyLong_FromLong(long);\nvoid *PyInit_demo(void) { return PyLong_FromLong(1); }\n'
        data = self.link(self.strict, needs_python, before=('-Wl,--as-needed',),
                         after=(f'-L{extra.parent}', '-lpython-demo'))
        self.assertEqual(tl.libpython(tl.DynamicELF(data).needed), [SONAME])
        self.assertNotIn('libpython-demo.so', tl.DynamicELF(data).needed)


if __name__ == '__main__':
    unittest.main()

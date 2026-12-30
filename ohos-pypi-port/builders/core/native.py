"""Native builds on a HarmonyOS PC: build, install and test on the device itself.

The running interpreter supplies the headers, the ABI and libpython3.12.so.1.0. Its sysconfig
build-tree values (the clang-signed.sh CC wrapper, LIBDIR, the -L directories of another machine,
an $$ORIGIN rpath and -fuse-ld=bfd) are never used: every compile and link command is assembled
here from the SDK tools that were resolved. Clang comes from the OpenHarmony SDK llvm root named
by OHOS_NATIVE_LLVM, or else from the real PATH; every missing piece is listed once and the build
is refused, nothing is substituted. There is no bubblewrap on HiShell: run_native() starts each
step from a whitelist environment that inherits nothing from the invoking shell. PATH is the
SDK's llvm/bin, the system directories and, when the operator's PATH has git, the directory of
that git: git applies the recipe patches, and only a recipe with patches requires it. umask,
PYTHONHASHSEED, TZ, LANG, LC_ALL and SOURCE_DATE_EPOCH are fixed, no step writes bytecode caches,
and the frontend runs without -I or
-E so the seed reaches setuptools. Compile flags are fixed and carry no debug information, because
debug information embeds the build directory and makes two builds differ; the flags actually used
are written into the record. clang's random seed is fixed as well and __DATE__ and __TIME__ are
refused; __TIMESTAMP__ is the modification time of the source file, which unpack() fixes to a
constant, so no compile result can depend on the path or the moment of a build.
The interpreter's header directory is mapped to the historical builds' /__migbot__/python/include
in the same way: the CPython headers embed __FILE__ in their assertions, and with any other prefix
the strings grow, .text shifts and the linker inserts a Cortex-A53 843419 erratum stub, so the code
would no longer be laid out as in the historical wheels.
A recipe may append CFLAGS, CXXFLAGS and CPPFLAGS after the builder's own flags, nothing else of
the toolchain.
The device's linker writes a deterministic .codesign section into every .so whether or not
LLD_AUTOSIGN is set; it is left to finalize_native. The wheel's platform tag is fixed to
ohos_aarch64 by the builder rather than read from the device. The network cannot be blocked here:
the frontend builds without isolation and pip never indexes. A native result is a local,
unofficial record, not an equivalence statement.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from common.reproducible import DEFAULT_EPOCH, EXTENSION
from common.resources import fetch, prepare_inputs, relative, unpack, verify
from common.target_link import DynamicELF, SONAME, elf_members, libpython, validate_library
from .context import checked_env
from .runtime import _header_version, _require

# Operator inputs, none of them a personal directory. The llvm root is <sdk>/openharmony/native/llvm,
# the sysroot is optional and defaults to the directory beside it, and so is the runtime library.
LLVM_VARIABLE = 'OHOS_NATIVE_LLVM'
SYSROOT_VARIABLE = 'OHOS_NATIVE_SYSROOT'
LIBRARY_VARIABLE = 'OHOS_NATIVE_LIBPYTHON'
TARGET = 'aarch64-linux-ohos'
PLATFORM_VARIABLE = '_PYTHON_HOST_PLATFORM'
HOST_PLATFORM = 'ohos-aarch64'
SOABI = 'cpython-312-aarch64-linux-ohos'
# Fixed compile flags, the ones the historical builds passed through the CFLAGS environment
# variable, which distutils uses in place of the sysconfig value. Debug information is dropped:
# it embeds the build directory and would make two builds differ. The build step appends
# -Werror=date-time, refusing __DATE__ and __TIME__ (the SDK's clang 15.0.4 does not know
# -Werror=timestamp; the time in __TIMESTAMP__ is fixed by unpack() instead), a fixed random seed,
# and the -ffile-prefix-map options for __FILE__.
FLAGS = '-fPIC -O2 -g0'
# clang names some internal symbols from a seed that it derives from the main source file unless
# it is given one, so a recipe compiling from absolute paths would name them differently in every
# work directory. distutils compiles every source with the same flags, so the seed is one fixed
# string; the option is valid for C and C++ alike. Keep it free of whitespace: it joins a
# space-separated flag line.
RANDOM_SEED = 'ohos-native'
# The interpreter's header directory is reported under this path, the one the historical builds
# used. CPython's headers embed __FILE__ in assertion messages; with the device's real prefix the
# strings are longer, .rodata grows, .text shifts onto a 4 KiB page boundary and the linker inserts
# a Cortex-A53 843419 erratum stub, so the code no longer lies as it does in the historical wheels.
# Device experiment exp9: with this mapping .rodata and the instruction stream match them.
HISTORICAL_HEADERS = '/__migbot__/python/include'
UMASK = 0o022
# The only directories after the SDK's llvm/bin on a native PATH.
SYSTEM_PATH = ('/usr/local/bin', '/usr/bin', '/bin')
# Each tool and the argument lists of the version probes recorded for it.
TOOLS = {'clang': [('--version',), (f'--target={TARGET}', '-dumpmachine')],
         'clang++': [('--version',)], 'llvm-ar': [('--version',)], 'ld.lld': [('--version',)]}
# Flag variables a recipe may set. They are appended after the builder's own flags, which stay
# first; the recipe is part of the hashed build inputs, so this does not affect reproducibility.
RECIPE_FLAGS = ('CFLAGS', 'CXXFLAGS', 'CPPFLAGS')
# Everything else of the toolchain stays the executor's; checked_env() covers CC, CXX, AR, LDSHARED ...
TOOLCHAIN_VARIABLES = {'LDFLAGS', 'LIBS', 'CPATH', 'C_INCLUDE_PATH',
                       'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH', 'SOURCE_DATE_EPOCH',
                       'MACOSX_DEPLOYMENT_TARGET', 'ARCHFLAGS', 'SHLIB_SUFFIX'}
# git applies the recipe patches. It is looked up on the PATH the builder was started with, the
# operator's, and only its directory joins the native PATH, after the system directories. A
# recipe without patches does not need it.
GIT_PROBES = {'git': [('--version',)]}
GIT_REQUIRED = '配方带补丁，需要 git；请把 git 所在目录加入 PATH'


def _native():
    system = os.uname()
    _require(system.sysname.lower() in ('ohos', 'openharmony', 'harmonyos')
             and system.machine.lower() in ('aarch64', 'arm64') and sys.byteorder == 'little',
             'native mode requires HarmonyOS/OHOS AArch64')
    _require(sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12),
             'native mode requires CPython 3.12')


def _path(value, what):
    _require(isinstance(value, str) or isinstance(value, os.PathLike), f'{what} must be a path')
    text = str(value)
    _require(text.startswith('/') and '\0' not in text, f'{what} must be an absolute path: {value!r}')
    return Path(text)


def _directory(value, what):
    path = _path(value, what)
    _require(path.is_dir(), f'{what} is not a directory: {path}')
    return path.resolve()


def _tool(path, what):
    """A tool binary: follow links to the real file, which must then be regular and executable."""
    path = Path(path)
    _require(path.is_file() and os.access(path, os.X_OK), f'missing executable {what}: {path}')
    real = path.resolve()
    _require(real.is_file() and os.access(real, os.X_OK), f'{what} is not an executable file: {path}')
    return real


def _sysroot(value, what):
    path = _directory(value, what)
    _require((path / 'usr/include/stdio.h').is_file(), f'{what} is not a sysroot (no usr/include/stdio.h): {path}')
    return path


def _interpreter(version):
    """Headers and ABI of the running interpreter; a different version is refused."""
    executable = _path(sys.executable, 'the running interpreter')
    _require(executable.is_file() and os.access(executable, os.X_OK),
             f'the running interpreter is not an executable file: {sys.executable}')
    # The installation may select the version through a link (python/current/bin/python3).
    real = executable.resolve()
    _require(real.is_file() and os.access(real, os.X_OK),
             f'the running interpreter does not resolve to an executable file: {sys.executable}')
    include = _path(sysconfig.get_path('include'), 'the interpreter include directory').resolve()
    _require(include.is_dir(), f'missing interpreter headers: {include}')
    found = _header_version(include)
    _require(found == version, f'interpreter headers are CPython {found}, the runtime is {version}')
    for name in ('Python.h', 'pyconfig.h'):
        _require((include / name).is_file(), f'missing interpreter header: {include / name}')
    suffix, soabi = sysconfig.get_config_var('EXT_SUFFIX'), sysconfig.get_config_var('SOABI')
    _require(suffix == EXTENSION and soabi == SOABI,
             f'interpreter ABI is EXT_SUFFIX={suffix!r} SOABI={soabi!r}, expected {EXTENSION} {SOABI}')
    return {'executable': str(executable), 'real_executable': str(real), 'headers': str(include),
            'ext_suffix': suffix, 'soabi': soabi, 'platform': sysconfig.get_platform(),
            'python_build': list(platform.python_build()), 'shared': sysconfig.get_config_var('Py_ENABLE_SHARED')}


def _libpython(version, executable, override):
    """The interpreter's own libpython3.12.so.1.0, identified by static ELF inspection only."""
    candidates = []
    if override:
        path = _path(override, LIBRARY_VARIABLE)
        _require(path.name == SONAME, f'{LIBRARY_VARIABLE} must name the file {SONAME}: {path}')
        candidates.append(path)
    else:
        # sysconfig LIBDIR is the build-tree path; the installation keeps the library beside bin/.
        for base in (executable.parent.parent, Path(sys.base_prefix), Path(sys.prefix)):
            candidates.extend((base / 'lib' / SONAME, base / SONAME))
        for entry in os.environ.get('LD_LIBRARY_PATH', '').split(':'):
            if entry:
                candidates.append(Path(entry) / SONAME)
        libdir = sysconfig.get_config_var('LIBDIR')
        if libdir:
            candidates.append(Path(libdir) / SONAME)
    found, problems = [], []
    for path in dict.fromkeys(candidates):
        try:
            real = path.resolve()
            _require(real.name == SONAME and real.is_file(), f'not a regular {SONAME}: {path}')
            with real.open('rb') as stream:
                data = stream.read()
            library = validate_library(data, version)
            found.append((real, dict(library, directory=str(real.parent))))
        except (ValueError, OSError) as exc:
            problems.append(f'{path}: {exc}')
    _require(found, ('no CPython ' + version + ' runtime library ' + SONAME + ' for this interpreter; tried '
                     + '; '.join(problems)) if problems else f'no {SONAME} candidate for this interpreter')
    libraries = found[0][1]
    _require(all(info['sha256'] == libraries['sha256'] for _, info in found),
             f'different {SONAME} files serve this interpreter: ' + ', '.join(str(p) for p, _ in found))
    real, libraries = found[0]
    return dict(libraries, path=str(real), candidates=[str(p) for p, _ in found])


def _toolchain():
    """Clang from the named llvm root, else each tool from the real PATH. Returns record and problems."""
    record, problems, tools, llvm = {}, [], {}, None
    named = os.environ.get(LLVM_VARIABLE)
    if named:
        try:
            llvm = _directory(named, LLVM_VARIABLE)
        except ValueError as exc:
            problems.append(f'{exc}; the tools were not looked up on PATH')
    record['source'] = LLVM_VARIABLE if named else 'PATH'
    for name in TOOLS:
        if named and not llvm:
            continue
        path = llvm / 'bin' / name if llvm else shutil.which(name)
        if path is None:
            problems.append(f'{name} is not on PATH; set {LLVM_VARIABLE}=<sdk>/openharmony/native/llvm')
            continue
        try:
            tools[name] = str(_tool(Path(path), name))
        except ValueError as exc:
            problems.append(str(exc))
    record['tools'] = tools
    try:
        if os.environ.get(SYSROOT_VARIABLE):
            record['sysroot'] = str(_sysroot(os.environ[SYSROOT_VARIABLE], SYSROOT_VARIABLE))
        else:
            # The OpenHarmony SDK keeps the sysroot beside llvm/; clang's own default applies otherwise.
            beside = llvm.parent / 'sysroot' if llvm else None
            record['sysroot'] = (str(_sysroot(beside, 'the sysroot beside the llvm root'))
                                 if beside and (beside / 'usr/include/stdio.h').is_file() else None)
    except ValueError as exc:
        problems.append(str(exc))
        record['sysroot'] = None
    return record, problems


def _versions(tools, env, probes=TOOLS):
    """Run the version probes of every tool that was found; return their output and the failures."""
    versions, problems = {}, []
    for name, flags in probes.items():
        if name not in tools:
            continue
        versions[name] = {}
        for probe in flags:
            try:
                result = subprocess.run([tools[name], *probe], env=env, capture_output=True, text=True,
                                        timeout=60, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                problems.append(f'{name} {" ".join(probe)} failed: {exc}')
                break
            versions[name][' '.join(probe)] = result.stdout.strip()
    return versions, problems


def _digests(tools):
    """SHA-256 of every resolved tool file, so two builds can be compared; return them and failures."""
    digests, problems = {}, []
    for name, path in sorted(tools.items()):
        try:
            with open(path, 'rb') as stream:
                digests[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
        except OSError as exc:
            problems.append(f'{name} {path}: {exc}')
    return digests, problems


def _git():
    """The operator's git: shutil.which() on the PATH the builder was started with. None without one."""
    found = shutil.which('git')
    return str(Path(found).absolute()) if found else None


def _native_path(tools, git=None):
    """The native PATH: the directory of the resolved clang (the SDK's llvm/bin), then the system
    directories, then the directory of the operator's git when one was found."""
    directories = [str(Path(tools['clang']).parent), *SYSTEM_PATH]
    if git:
        directories.append(str(Path(git['path']).parent))
    return ':'.join(directories)


def _epoch():
    """The epoch finalize_native will apply to the finished wheel: the invoking value, else its default."""
    return os.environ.get('SOURCE_DATE_EPOCH') or str(DEFAULT_EPOCH)


def _whitelist(native, work):
    """The environment every native step starts from. Nothing of the invoking shell is inherited:
    PATH is fixed, the loader path is the validated runtime library alone, and the locale, time
    zone, hash seed and epoch are fixed so two builds see the same inputs. No step writes
    bytecode caches: the frontend's -B does not reach the setuptools subprocesses it starts, and
    a cache file carries the modification time of the freshly unpacked source."""
    return {'PATH': _native_path(native['toolchain']['tools'], native['toolchain'].get('git')),
            'LD_LIBRARY_PATH': native['libpython']['directory'],
            'HOME': str(work / 'home'), 'TMPDIR': str(work / 'tmp'), 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'TZ': 'UTC', 'PYTHONHASHSEED': '0', 'SOURCE_DATE_EPOCH': _epoch(), 'PIP_NO_INDEX': '1',
            'PYTHONDONTWRITEBYTECODE': '1'}


def _commands(toolchain, library):
    """The compiler commands of a native build, assembled from the resolved SDK tools.

    They replace the unusable sysconfig commands: no -L directory of another machine, no rpath,
    and the SDK's own ld.lld instead of -fuse-ld=bfd. No build-id: none is needed and a default
    one would only add a per-link digest.
    """
    sysroot = f' --sysroot={toolchain["sysroot"]}' if toolchain['sysroot'] else ''
    cc = f'{toolchain["tools"]["clang"]} --target={TARGET}{sysroot}'
    cxx = f'{toolchain["tools"]["clang++"]} --target={TARGET}{sysroot}'
    # Link the interpreter's own runtime library by its real path, as the historical wheels did,
    # and resolve every symbol at link time (-Wl,--no-undefined), as their LDFLAGS required.
    link = (f' -shared -fuse-ld={toolchain["tools"]["ld.lld"]} -Wl,--build-id=none -Wl,--no-undefined '
            f'{library["path"]}')
    return {'CC': cc, 'CXX': cxx, 'AR': toolchain['tools']['llvm-ar'],
            'LDSHARED': cc + link, 'LDCXXSHARED': cxx + link}


def _flags(headers, work, source):
    """The compile flags of one build: fixed, without debug information, refusing the macros that
    name the moment of a build, seeded for clang, the paths of this build and of the interpreter
    mapped out of __FILE__, and the interpreter's headers from its sysconfig.

    -Werror=date-time refuses __DATE__ and __TIME__. __TIMESTAMP__ is not refused here: the SDK's
    clang 15.0.4 reports -Werror=timestamp as an unknown warning option. It carries the
    modification time of the source file, which unpack() fixes to a constant instead.
    -frandom-seed keeps the names of clang's internal symbols independent of the source path a
    recipe may pass. The unpacked source root is mapped to the empty string, so __FILE__ is the
    path relative to the package directory, as it was when distutils compiled the historical
    wheels; the work directory is mapped to "." for every other path under it. The interpreter's
    header directory is mapped to HISTORICAL_HEADERS: the __FILE__ strings that the CPython headers
    embed then keep the length they have in the historical wheels, which leaves .rodata and the
    code layout unchanged as well.
    """
    flag_line = (f'{FLAGS} -Werror=date-time -frandom-seed={RANDOM_SEED} '
                 f'-ffile-prefix-map={work}=. -ffile-prefix-map={source}/= '
                 f'-ffile-prefix-map={headers}={HISTORICAL_HEADERS}')
    return {'CFLAGS': flag_line, 'CXXFLAGS': flag_line, 'CPPFLAGS': f'-I{headers}'}


def recipe_env(env):
    """Validate the environment a recipe declares for a native build.

    CFLAGS, CXXFLAGS and CPPFLAGS are accepted: they are appended after the builder's own flags.
    Every other variable goes through the common protection, and the toolchain and link variables
    stay forbidden because the executor owns them.
    """
    _require(isinstance(env, dict), 'expected environment object')
    checked_env({key: value for key, value in env.items() if key not in RECIPE_FLAGS})
    for key in RECIPE_FLAGS:
        if key in env:
            _require(isinstance(env[key], str) and '\0' not in env[key], f'invalid recipe environment value: {key}')
    for key in TOOLCHAIN_VARIABLES & env.keys():
        raise ValueError(f'the recipe cannot set {key} in native mode; the executor owns the toolchain')
    return env


def preflight(plan):
    """Record the real interpreter, runtime library and toolchain before anything is fetched."""
    _native()
    _require(plan.get('mode') == 'native', 'preflight requires a native plan')
    version = plan['runtime']['version']
    _require(isinstance(version, str) and re.fullmatch(r'3\.12\.[0-9]+', version),
             f'native builds require a CPython 3.12 runtime, got {version!r}')
    recipe_env(plan['env'])
    requires = plan['build_config'].get('toolchain', {}).get('requires', [])
    _require(not requires, f'native mode does not install toolchain.requires: {requires}')
    _require(not plan.get('target_link'), 'native mode does not accept a cross link plan')
    # Every missing piece is collected first, so one refusal names all of them.
    problems, interpreter, library = [], None, None
    try:
        interpreter = _interpreter(version)
    except (ValueError, OSError) as exc:
        problems.append(str(exc))
    if interpreter:
        try:
            library = _libpython(version, Path(interpreter['real_executable']), os.environ.get(LIBRARY_VARIABLE))
        except (ValueError, OSError) as exc:
            problems.append(str(exc))
    toolchain, found = _toolchain()
    problems += found
    # git applies the recipe patches. It is looked up on the operator's PATH, never substituted,
    # and recorded with its version; a recipe without patches does not need it.
    toolchain['git'] = None
    found = _git()
    if found:
        toolchain['git'] = {'path': found, 'version': None}
    if plan['patches'] and not found:
        problems.append(f'git is needed for {len(plan["patches"])} patch(es) but is not on PATH: {GIT_REQUIRED}')
    # The device's own commands, recorded verbatim for comparison and diagnosis; never used.
    toolchain['sysconfig'] = {name: sysconfig.get_config_var(name) for name in ('CC', 'CFLAGS', 'LDSHARED')}
    if library and set(toolchain['tools']) == set(TOOLS):
        probes = {'PATH': _native_path(toolchain['tools'], toolchain['git']),
                  'LD_LIBRARY_PATH': library['directory'], 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'TZ': 'UTC'}
        toolchain['versions'], failed = _versions(toolchain['tools'], probes)
        problems += failed
        toolchain['sha256'], failed = _digests(toolchain['tools'])
        problems += failed
        version = toolchain['versions'].get('clang', {}).get('--version')
        if version:
            toolchain['clang_version'] = version.partition('\n')[0]
        toolchain['commands'] = _commands(toolchain, library)
        if found:
            versions, failed = _versions({'git': found}, probes, GIT_PROBES)
            problems += failed
            toolchain['git']['version'] = versions['git'].get('--version')
    _require(not problems, 'native toolchain incomplete; nothing is substituted:\n  ' + '\n  '.join(problems))
    return {'interpreter': interpreter, 'libpython': library, 'toolchain': toolchain}


def _record(plan):
    native = plan.get('native')
    _require(isinstance(native, dict) and native.get('libpython') and native.get('toolchain', {}).get('commands'),
             'native build without a completed toolchain preflight')
    return native


def prepare_source(recipe, plan, work, cache):
    """Fetch from the verified cache, unpack, prepare resources and patch; return the source root."""
    native = _record(plan)
    archive = fetch(plan['port']['source'], cache)
    source = unpack(archive, work / 'unpacked')
    (work / 'resources').mkdir()
    prepare_inputs(plan['build_config'], work, source, cache)
    # The preflight record names the operator's git; the whitelist below puts its directory on PATH.
    git = native['toolchain'].get('git')
    _require(git or not plan['patches'], GIT_REQUIRED)
    (work / 'home').mkdir(exist_ok=True)
    for patch in plan['patches']:
        path = relative(recipe, patch['file'])
        verify(path, patch['sha256'])
        print(f'Patch: {patch["file"]}', flush=True)
        subprocess.run([git['path'], 'apply', '--no-index', '-p1', f'--directory={source.relative_to(work)}', path],
                       cwd=work, env=_whitelist(native, work), stdin=subprocess.DEVNULL, check=True, timeout=600,
                       umask=UMASK)
    return source


def build_setuptools(ctx):
    """Build one wheel with the PEP 517 frontend, setuptools and the running interpreter."""
    from backends.pep517 import _check_project

    if ctx.plan['mode'] != 'native' or ctx.plan['port']['ecosystem'].get('backend') != 'setuptools':
        raise ValueError('native builds are limited to plain setuptools recipes')
    _check_project(ctx.source, 'setuptools')
    dist = ctx.work / 'dist'
    dist.mkdir()  # Starts empty, so the backend cannot pass off a planted file as its output.
    # Not -I: it implies -E and would drop the fixed PYTHONHASHSEED before setuptools sees it.
    # -P keeps the current directory off sys.path, -s the user site, -B the bytecode caches of the
    # frontend itself; PYTHONDONTWRITEBYTECODE in the whitelist covers the subprocesses it starts.
    ctx.run([sys.executable, '-P', '-s', '-B', '-m', 'build', '--wheel', '--no-isolation', '--outdir', dist,
             ctx.source])
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError('expected a regular dist directory')
    wheels = list(dist.glob('*.whl'))
    if len(wheels) != 1 or not wheels[0].is_file() or wheels[0].is_symlink():
        raise ValueError('expected exactly one regular wheel under dist/')
    return wheels[0]


def _linkage(wheel):
    """Dynamic linkage of every ELF member: libpython dependencies and search paths."""
    report = {'elf_members': 0, 'extensions': 0, 'libpython': {}, 'rpath': {}}
    for name, data in elf_members(wheel).items():
        try:
            elf = DynamicELF(data, library=False)
        except ValueError as exc:
            raise ValueError(f'{Path(wheel).name}: {name}: {exc}') from exc
        report['elf_members'] += 1
        if '.cpython-' in name.rsplit('/', 1)[-1] or name.endswith('.abi3.so'):
            report['extensions'] += 1
            needed = ', '.join(libpython(elf.needed)) or 'none'
            report['libpython'][needed] = report['libpython'].get(needed, 0) + 1
        rpath = elf.rpath()
        if rpath:
            report['rpath'][name] = rpath
    return report


def check_linkage(plan, original, final):
    """Record how the native extensions link libpython; refuse search paths into the build tree.

    The extensions were linked against the interpreter's own validated runtime library, so the
    result is recorded rather than validated against a historical wheel.
    """
    before = _linkage(original)
    work = original.parent.parent
    leaks = [f'{name}: {rpath}' for name, rpath in before['rpath'].items()
             if any(Path(entry).is_absolute() and Path(entry).is_relative_to(work) for entry in rpath)]
    if leaks:
        raise ValueError(f'{original.name}: search paths point into the temporary build tree: ' + '; '.join(leaks))
    result = {'status': 'native', 'equivalent': False, 'before_sign': before,
              'reason': 'Extensions were linked by the OHOS interpreter against its own validated '
                        f'{SONAME}; recorded, not validated against a historical wheel'}
    if plan['self_sign']:
        result['after_sign'] = _linkage(final)
        if result['after_sign'] != before:
            raise ValueError(f'{final.name}: native self-sign changed the extension linkage')
    elif final != original:
        raise ValueError(f'unsigned native wheel must stay in dist/: {final}')
    return result


def run_native(ctx, argv, stage, timeout):
    """Run one step directly on the device from the whitelist environment.

    Nothing of the invoking shell is inherited: no LLD_AUTOSIGN, DIST_EXTRA_CONFIG or CCACHE* variable
    reaches a build. The build step records the fixed inputs together with its flags.
    """
    plan, work = ctx.plan, ctx.work
    native = _record(plan)
    toolchain = native['toolchain']
    env = _whitelist(native, work)
    for directory in ('home', 'tmp'):
        (work / directory).mkdir(exist_ok=True)
    if stage == 'build':
        # The preflight record could be stale: re-check the tools right before they are used.
        for name, path in toolchain['tools'].items():
            _require(_tool(Path(path), name) == Path(path), f'{name} changed since the preflight: {path}')
        headers = native['interpreter']['headers']
        flags = _flags(headers, work, ctx.source)
        env.update(toolchain['commands'], **flags, XDG_CACHE_HOME=str(work / 'resources'))
        # The builder fixes the platform tag of the wheel; the device default is not consulted.
        env[PLATFORM_VARIABLE] = HOST_PLATFORM
        recipe = recipe_env(plan['env'])
        env.update({key: value for key, value in recipe.items() if key not in RECIPE_FLAGS})
        # The recipe's flag variables follow the builder's own flags; the record must not carry
        # this build's directories, or two normal builds would compare unequal, so it names them
        # by placeholders while the environment above keeps the real paths. The source root lies
        # inside the work directory and is therefore replaced first. The interpreter's header
        # directory is a property of the installation, kept in interpreter.headers; the flags name
        # it by a placeholder too.
        recorded = {key: value.replace(f'{ctx.source}/', '<source>/').replace(str(work), '<work>')
                    .replace(headers, '<headers>')
                    for key, value in flags.items()}
        for key in RECIPE_FLAGS:
            if key in recipe:
                env[key] = f'{env[key]} {recipe[key]}'
                recorded[key] = f'{recorded[key]} {recipe[key]}'
        toolchain['flags'] = recorded
        toolchain['fixed'] = {key: env[key] for key in ('PATH', 'PYTHONHASHSEED', 'TZ', 'LANG', 'LC_ALL',
                                                        'SOURCE_DATE_EPOCH')}
        toolchain['fixed']['umask'] = f'{UMASK:03o}'
        _require(str(work) not in json.dumps(toolchain, sort_keys=True),
                 f'the native record carries the build directory {work}')
        cwd = work
    elif stage == 'install':
        # Fresh and empty: pip starts from no directory the build could have planted.
        cwd = work / 'install-cwd'
        cwd.mkdir()
        # pip must accept ohos_aarch64 whatever the device's default platform says.
        env[PLATFORM_VARIABLE] = HOST_PLATFORM
    elif stage == 'test':
        env.update(checked_env(plan['port']['test'].get('env', {})))
        cwd = ctx.recipe
    else:
        raise ValueError(f'unknown native stage: {stage}')
    subprocess.run([*argv], cwd=cwd, env=env, check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                   umask=UMASK)

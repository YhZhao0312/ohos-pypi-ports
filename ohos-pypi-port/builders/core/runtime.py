"""Resolve a Python pilot runtime against the local interpreter or OHOS inputs."""
import json
from pathlib import Path
import platform
import re
import sys

from common.target_link import LINK_ARGS


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_object)
    except (OSError, ValueError) as exc:
        raise ValueError(f'cannot read {path}: {exc}') from exc
    _require(isinstance(data, dict), f'expected JSON object in {path}')
    return data


def _header_version(headers):
    path = headers / 'patchlevel.h'
    _require(path.is_file(), f'missing OHOS header: {path}')
    text = path.read_text(encoding='utf-8')
    versions = re.findall(r'^\s*#\s*define\s+PY_VERSION\s+"([^"]+)"', text, re.M)
    parts = re.findall(r'^\s*#\s*define\s+PY_(MAJOR|MINOR|MICRO)_VERSION\s+(\d+)\b', text, re.M)
    if parts:
        numbers = dict(parts)
        _require(len(parts) == 3 and len(numbers) == 3, f'incomplete version in {path}')
        numeric = '.'.join(numbers[field] for field in ('MAJOR', 'MINOR', 'MICRO'))
        _require(not versions or versions == [numeric], f'inconsistent PY_VERSION in {path}')
        return numeric
    _require(len(versions) == 1 and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', versions[0]),
             f'invalid PY_VERSION in {path}')
    return versions[0]


def _probe(mode, sdk, headers):
    _require(mode in ('host', 'cross', 'native'), f'unknown build mode: {mode}')
    ohos = ('ohos', 'openharmony', 'harmonyos')
    native = sys.platform.lower() in ohos or platform.system().lower() in ohos
    if mode == 'native':
        _require(native, 'native mode requires HarmonyOS/OHOS')
    else:
        _require(sys.platform == 'linux' and not native, f'{mode} mode requires Linux')
    _require(sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12),
             'pilot requires CPython 3.12')

    if mode == 'cross':
        _require(sdk is not None and headers is not None, 'cross mode requires SDK and headers')
        api = _read_json(sdk / 'oh-uni-package.json').get('apiVersion')
        _require(re.fullmatch(r'[1-9][0-9]*', str(api)), 'invalid SDK apiVersion')
        api = int(api)
        version = _header_version(headers)
        _require(version.split('.')[:2] == ['3', '12'], f'expected CPython 3.12 headers, got {version}')
        arch = 'aarch64'
    else:
        _require(sdk is None and headers is None, 'SDK and headers are for cross mode only')
        version = platform.python_version()
        arch = platform.machine()
        _require(arch, 'cannot determine runtime architecture')
        if mode == 'native':
            _require(arch.lower() in ('aarch64', 'arm64') and sys.byteorder == 'little',
                     'native mode requires little-endian AArch64')
            arch = 'aarch64'
        api = None
    return {'name': 'python', 'version': version, 'arch': arch, 'api_level': api, 'abi_tag': 'cp312'}


def _validate_entry(key, entry):
    _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', key), f'invalid runtime key: {key}')
    required = {'name', 'version', 'arch', 'api_level', 'abi_generation', 'artifact'}
    optional = {'abi_tag', 'kernel', 'linkage', 'bundled_libs'}
    _require(isinstance(entry, dict) and required <= entry.keys() <= required | optional,
             f'invalid runtime fields: {key}')
    for field in ('name', 'version', 'abi_tag', 'kernel'):
        value = entry.get(field)
        if field in optional and value is None:
            continue
        _require(isinstance(value, str) and '\n' not in value and '\r' not in value
                 and (value or field in optional), f'invalid {field}: {key}')
    _require(isinstance(entry['arch'], str) and re.fullmatch('[a-z0-9_]+', entry['arch']),
             f'invalid arch: {key}')
    for field in ('api_level', 'abi_generation'):
        _require(type(entry[field]) is int and entry[field] > 0, f'invalid {field}: {key}')
    artifact = entry['artifact']
    _require(isinstance(artifact, dict) and artifact.keys() == {'url', 'sha256'}
             and isinstance(artifact['url'], str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*:\S+', artifact['url'])
             and isinstance(artifact['sha256'], str) and re.fullmatch('[0-9a-f]{64}', artifact['sha256']),
             f'invalid runtime artifact: {key}')
    if 'linkage' in entry:
        _require(isinstance(entry['linkage'], str) and entry['linkage'], f'invalid linkage: {key}')
    libs = entry.get('bundled_libs', [])
    _require(isinstance(libs, list) and all(isinstance(lib, str) and lib for lib in libs)
             and len(set(libs)) == len(libs), f'invalid bundled_libs: {key}')


def _registry(path):
    data = _read_json(path)
    _require(data.keys() == {'schema_version', 'kind', 'ecosystem', 'default', 'runtimes'}
             and type(data['schema_version']) is int and data['schema_version'] == 1
             and data['kind'] == 'runtimes' and data['ecosystem'] == 'python',
             f'expected schema_version 1 Python runtimes registry: {path}')
    entries, defaults = data['runtimes'], data['default']
    _require(isinstance(entries, dict) and entries, 'expected runtime entries')
    _require(isinstance(defaults, list) and defaults and all(isinstance(k, str) and k in entries for k in defaults)
             and len(set(defaults)) == len(defaults), 'invalid default runtime matrix')
    for key, entry in entries.items():
        _validate_entry(key, entry)
    return entries, defaults


def _mismatch(key, entry, actual):
    # Registry keys can be aliases, but a versioned Python key must tell the truth.
    match = re.fullmatch(r'python-([0-9]+\.[0-9]+(?:\.[0-9]+)?)', key)
    if match and match[1] not in (actual['version'], actual['version'].rsplit('.', 1)[0]):
        return f'key {key} does not match Python {actual["version"]}'
    for field, value in actual.items():
        if value is None or (field == 'abi_tag' and entry.get(field) in (None, 'abi3')):
            continue
        if entry.get(field) != value:
            return f'{key}: {field} mismatch: expected {value}, got {entry.get(field)}'
    return None


def resolve_runtime(registry: Path, key: str | None, mode: str, sdk: Path | None, headers: Path | None) -> dict:
    """Choose the first compatible default, or require an exact explicit selection."""
    actual = _probe(mode, sdk, headers)
    if not registry.exists() and not registry.is_symlink():
        local_key = 'python-' + actual['version'].rsplit('.', 1)[0]
        _require(key is None or key == local_key, f'runtime {key} does not match local {local_key}')
        return dict(actual, key=local_key, source='local-probe', abi_generation=None, artifact=None, kernel=None)

    entries, defaults = _registry(registry)
    _require(key is None or key in entries, f'unknown runtime key: {key}')
    errors = []
    for candidate in defaults if key is None else [key]:
        entry = entries[candidate]
        error = _mismatch(candidate, entry, actual)
        if not error:
            return dict(entry, key=candidate, source='registry')
        errors.append(error)
    raise ValueError('no matching runtime: ' + '; '.join(errors))


def compiler_env(mode: str, runtime: dict, sdk: Path | None, headers: Path | None,
                 target_link: dict | None = None) -> dict[str, str]:
    """Return only the compiler variables for the existing pilot sandbox."""
    actual = _probe(mode, sdk, headers)
    error = _mismatch(runtime['key'], runtime, actual)
    if error:
        raise ValueError(error)
    if mode == 'native':
        # Native compiler paths and flags are resolved in core.native, never from host defaults.
        if target_link is not None:
            raise ValueError('native mode does not accept a cross link plan')
        return {}
    env = {'CC': 'gcc', 'AR': 'ar', 'LDSHARED': 'gcc -shared', 'CFLAGS': '-fPIC -O2'}
    if mode == 'cross':
        _require((headers / 'Python.h').is_file() and (headers / 'pyconfig.h').is_file(), 'missing OHOS headers')
        clang = sdk / 'llvm/bin/clang'
        target = f'{clang} --target=aarch64-linux-ohos --sysroot={sdk}/sysroot'
        env.update(OHOS_CROSS_COMPILE='1', CC=target, LDSHARED=target + ' -shared', AR=str(sdk / 'llvm/bin/llvm-ar'),
                   CPPFLAGS=f'-I{headers}', _PYTHON_HOST_PLATFORM='ohos-aarch64',
                   SETUPTOOLS_EXT_SUFFIX='.cpython-312-aarch64-linux-ohos.so')
        if target_link is not None and target_link.get('status') == 'strict':
            # distutils appends LDFLAGS to its C and C++ link commands; CMake reads it as linker flags.
            env['LDFLAGS'] = ' '.join(LINK_ARGS)
    return env

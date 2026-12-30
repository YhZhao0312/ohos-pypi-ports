"""Resolve one already selected runtime into an offline, JSON-serializable plan."""
import hashlib
import json
from pathlib import Path
import re

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from common.target_link import target_link

from .conditions import matches_when


_PATCH = re.compile(r'patches/([0-9]{4})-[A-Za-z0-9][A-Za-z0-9._-]*\.patch')


def _unique_object(pairs):
    # A duplicate key could silently replace the patch series or a runtime gate.
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f'non-JSON constant: {value}')


def _read_object(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'expected a regular file: {path}')
    try:
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_object,
                          parse_constant=_invalid_constant)
    except ValueError as exc:
        raise ValueError(f'invalid JSON in {path}: {exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'expected a JSON object: {path}')
    return data


def _local_file(recipe, directory, name):
    if not isinstance(name, str) or not name.startswith(directory + '/'):
        raise ValueError(f'expected path under {directory}/: {name!r}')
    path = recipe
    for part in name.split('/'):
        if part in ('', '.', '..') or not re.fullmatch(r'[A-Za-z0-9._-]+', part):
            raise ValueError(f'unsafe path: {name!r}')
        path /= part
        if path.is_symlink():
            raise ValueError(f'symlink not allowed: {name}')
    if not path.is_file():
        raise ValueError(f'missing file: {name}')
    return path


def _load_recipe(recipe):
    if not recipe.is_dir() or recipe.absolute() != recipe.resolve():
        raise ValueError(f'expected a canonical version directory: {recipe}')
    files = [recipe / name for name in ('port.json', 'compat.json')]
    found = [path for path in files if path.is_symlink() or path.exists()]
    if len(found) != 1:
        raise ValueError('expected exactly one of port.json and compat.json')
    path = found[0]
    port = _read_object(path)
    schema_version = port.get('schema_version')
    if type(schema_version) is not int or schema_version != 1:
        raise ValueError(f'{path.name}: schema_version must be the integer 1')
    if port.get('kind') != path.stem:
        raise ValueError(f'kind does not match {path.name}')
    name, version = port.get('name'), port.get('version')
    if (not isinstance(name, str) or not name or canonicalize_name(name, validate=True) != name
            or recipe.parent.name != name or recipe.parent.parent.name != name[0]):
        raise ValueError(f'noncanonical package name or directory: {name!r} at {recipe}')
    if (not isinstance(version, str) or str(Version(version)) != version
            or recipe.name != version.replace('!', '_')):
        raise ValueError(f'noncanonical version or directory: {version!r} at {recipe}')
    for directory in ('patches', 'build', 'tests'):
        child = recipe / directory
        if child.is_symlink() or (child.exists() and not child.is_dir()):
            raise ValueError(f'expected a regular directory: {child}')
    return port


def _check_runtime(port, runtime):
    for field in ('key', 'name', 'version', 'arch'):
        if not isinstance(runtime.get(field), str) or not runtime[field]:
            raise ValueError(f'missing or invalid runtime {field}')
    for field in ('abi_generation', 'api_level'):
        if runtime.get(field) is not None and type(runtime[field]) is not int:
            raise ValueError(f'invalid runtime {field}')
    # The runtime resolver owns registry defaults. Here we enforce a package's restriction.
    if 'matrix' in port:
        keys = port['matrix'].get('runtimes') if isinstance(port['matrix'], dict) else None
        if not isinstance(keys, list) or runtime['key'] not in keys:
            raise ValueError(f'runtime {runtime["key"]!r} not in matrix.runtimes')
    version = Version(runtime['version'])
    if 'requires_runtime' in port:
        spec = port['requires_runtime']
        if not isinstance(spec, str) or not spec.strip() or version not in SpecifierSet(spec):
            raise ValueError(f'runtime {version} does not satisfy requires_runtime {spec!r}')
    if port.get('blockers'):
        raise ValueError(f'cannot plan {port["name"]}: blockers: {port["blockers"]}')


def _applies(item, runtime):
    return 'when' not in item or matches_when(item['when'], runtime)


def _patches(recipe, items, runtime):
    selected, skipped = [], []
    registered = set()
    # Numbering and integrity apply to the original series, not its runtime subset.
    for number, item in enumerate(items, 1):
        name = item.get('file')
        match = _PATCH.fullmatch(name) if isinstance(name, str) else None
        if not match or int(match[1]) != number:
            raise ValueError(f'expected patch patches/{number:04d}-*.patch, got {name!r}')
        path = _local_file(recipe, 'patches', name)
        registered.add(path)
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != item.get('sha256'):
                raise ValueError(f'patch sha256 mismatch: {name}')
        if _applies(item, runtime):
            selected.append(item)
        else:
            skipped.append({'file': name, 'reason': f'when is false: {item["when"]}'})
    directory = recipe / 'patches'
    if directory.is_dir():
        for path in directory.iterdir():
            if path not in registered:
                raise ValueError(f'unregistered patch entry: {path.name}')
    return selected, skipped


def create_plan(recipe: Path, runtime: dict, mode: str, self_sign: bool = False,
                target_libpython: Path | None = None) -> dict:
    """Read only recipe-local inputs; schema and resource validation belong to the caller."""
    if mode not in ('host', 'cross', 'native'):
        raise ValueError(f'unsupported mode: {mode}')
    if not isinstance(self_sign, bool):
        raise ValueError('self_sign must be a boolean')
    if target_libpython is not None and mode != 'cross':
        raise ValueError('--target-libpython is for cross builds only')
    port = _load_recipe(recipe)
    _check_runtime(port, runtime)
    if mode == 'host':
        provides = port.get('provides')
        if not isinstance(provides, list) or not provides or not all(
            isinstance(name, str) and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', name, re.ASCII)
            for name in provides
        ):
            raise ValueError('current host verification requires provides to be a non-empty list of '
                             'valid Python module names; this is not an official Schema requirement')
    ecosystem = port['ecosystem']
    test = port['test']
    for key in ('script', 'cross_file'):
        if key in ecosystem:
            _local_file(recipe, 'build', ecosystem[key])
    if 'script' in test:
        _local_file(recipe, 'tests', test['script'])
    config = recipe / 'build/build.json'
    build_config = {}
    if config.is_symlink() or config.exists():
        build_config = _read_object(config)
        if not build_config:
            raise ValueError(f'empty build configuration: {config}')
    patches, skipped = _patches(recipe, port.get('patches', []), runtime)

    env = dict(ecosystem.get('env', {}))
    for override in ecosystem.get('env_overrides', []):
        if matches_when(override['when'], runtime):
            env.update(override['env'])
    commands = []
    for command in test['commands']:
        if isinstance(command, str):
            commands.append(command)
        elif _applies(command, runtime):
            commands.append(command['run'])
    failures = [item for item in test.get('known_failures', []) if _applies(item, runtime)]
    return {
        'port': port, 'kind': port['kind'], 'runtime': dict(runtime), 'mode': mode,
        'self_sign': self_sign, 'patches': patches, 'patches_skipped': skipped,
        'env': env, 'build_config': build_config, 'commands': commands,
        'known_failures': failures,
        # Cross builds carry their libpython linkage; it is validated before any input is fetched.
        'target_link': target_link(target_libpython, runtime) if mode == 'cross' else None,
    }

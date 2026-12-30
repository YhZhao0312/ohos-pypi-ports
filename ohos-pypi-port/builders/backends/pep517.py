"""Check the assembled PEP 517 project and run the frontend in the caller's sandbox."""
from importlib import metadata
import sys
import tomllib

from packaging.requirements import Requirement


_LEGACY = 'setuptools.build_meta:__legacy__'
# Recipe/distribution name -> accepted PEP 517 entry points. Native build files
# (e.g. CMakeLists.txt under a setuptools project) never choose the backend.
_BACKENDS = {
    'setuptools': ('setuptools.build_meta', _LEGACY),
    'meson-python': ('mesonpy',),
    'scikit-build-core': ('scikit_build_core.build',),
    'maturin': ('maturin',),
}


def check_requirements(items, group):
    """Validate host requirements without importing packages or installing anything."""
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ValueError(f'{group} requirements must be a list of strings')
    for item in items:
        req = Requirement(item)
        if req.marker and not req.marker.evaluate():
            continue
        if req.url or req.extras:
            raise ValueError(f'unsupported {group} dependency: {item}')
        try:
            version = metadata.version(req.name)
        except metadata.PackageNotFoundError as exc:
            raise ValueError(f'missing {group} dependency: {item}') from exc
        if not req.specifier.contains(version, prereleases=True):
            raise ValueError(f'unsatisfied {group} dependency: {item} (installed {version})')


def check_backend(backend, mode):
    if not isinstance(backend, str) or backend not in _BACKENDS:
        raise ValueError(f'unsupported PEP 517 backend: {backend!r}')
    if mode != 'host' and not (mode == 'cross' and backend == 'setuptools'):
        raise ValueError(f'{backend} is host-only; {mode} is not verified')


def _check_project(source, backend):
    project = source / 'pyproject.toml'
    if project.is_symlink() or (project.exists() and not project.is_file()):
        raise ValueError('pyproject.toml must be a regular file')
    data = {}
    if project.exists():
        with project.open('rb') as stream:
            data = tomllib.load(stream)
    system = data.get('build-system', {'requires': ['setuptools>=40.8.0']})
    if not isinstance(system, dict) or 'backend-path' in system:
        raise ValueError('invalid build-system or unsupported backend-path in pyproject.toml')
    actual = system.get('build-backend', _LEGACY)
    if actual not in _BACKENDS[backend]:
        raise ValueError(f'backend mismatch: recipe declares {backend}, pyproject.toml selects {actual!r}')
    check_requirements(system.get('requires'), 'build-system.requires')


def config_args(settings):
    if not isinstance(settings, dict):
        raise ValueError('config_settings must be an object')
    options = []
    for key, value in settings.items():
        values = value if isinstance(value, list) else [value]
        if not key or '=' in key or '\0' in key or not values or not all(
                isinstance(v, str) and '\0' not in v for v in values):
            raise ValueError(f'invalid config_settings entry: {key}')
        options.extend(f'--config-setting={key}={v}' for v in values)
    return options


def build_wheel(ctx):
    ecosystem = ctx.plan['port']['ecosystem']
    backend = ecosystem['backend']
    check_backend(backend, ctx.plan['mode'])
    _check_project(ctx.source, backend)
    options = config_args(ecosystem.get('config_settings', {}))
    dist = ctx.work / 'dist'
    ctx.run([sys.executable, '-I', '-m', 'build', '--wheel', '--no-isolation',
             '--outdir', dist, *options, ctx.source])
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError('expected a regular dist directory')
    wheels = list(dist.glob('*.whl'))
    if len(wheels) != 1 or not wheels[0].is_file() or wheels[0].is_symlink():
        raise ValueError('expected exactly one regular wheel under dist/')
    return wheels[0]

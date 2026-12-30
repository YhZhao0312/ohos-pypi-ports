"""Host-only custom builds: the recipe's declared build/build.py runs inside the sandbox."""
import json
from pathlib import Path
import shutil
import sys

from common.resources import validate_config

RUNNER = Path(__file__).with_name('custom_runner.py')
SCRIPT = 'build/build.py'


def _script(ctx):
    """The recipe's build/build.py, the only script the executor admits; links are refused."""
    ecosystem = ctx.plan['port']['ecosystem']
    script = ecosystem.get('script')
    if ecosystem.get('backend') != 'custom' or script != SCRIPT:
        raise ValueError(f'custom builds need ecosystem.backend "custom" and ecosystem.script "{SCRIPT}"')
    path = ctx.recipe
    for part in script.split('/'):
        path = path / part
        if path.is_symlink():
            raise ValueError(f'unsafe custom script path: {script!r}')
    if not path.is_file():
        raise ValueError(f'missing custom build script: {script}')
    return path


def _resource_files(config):
    """Destinations under resources/ of every resource a copy step prepares there: {name: [path]}."""
    files = {}
    for step in config.get('prepare', []):
        if step['action'] == 'copy' and step['target'] == 'resources':
            files.setdefault(step['resource'], []).append(step['destination'])
    return files


def build_custom(ctx):
    """Run prepare(ctx) and build(ctx) from the recipe in the sandbox; return the single wheel.

    Recipe code is loaded only by the trusted runner inside `ctx.run`, never in this process.
    """
    if ctx.plan['mode'] != 'host':
        raise ValueError('custom builds are limited to host mode')
    script = _script(ctx)
    config = ctx.plan.get('build_config', {})
    validate_config(config)
    custom = ctx.work / 'custom'
    (custom / 'build').mkdir(parents=True)
    # The sandbox sees the work directory, not this repository: copy the trusted runner there.
    runner = custom / 'custom_runner.py'
    shutil.copyfile(RUNNER, runner)
    dist = ctx.work / 'dist'
    dist.mkdir()  # Starts empty, so a hook cannot pass off an existing file as its result.
    spec = {'script': str(script), 'source': str(ctx.source), 'work': str(ctx.work),
            'build_dir': str(custom / 'build'), 'dist': str(dist), 'resources': _resource_files(config)}
    print(f'Custom: {script.relative_to(ctx.recipe)}', flush=True)
    ctx.run([sys.executable, '-I', '-B', str(runner), json.dumps(spec)])
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError('expected a regular dist directory')
    wheels = list(dist.glob('*.whl'))
    if len(wheels) != 1 or not wheels[0].is_file() or wheels[0].is_symlink():
        raise ValueError('expected exactly one regular wheel under dist/')
    return wheels[0]

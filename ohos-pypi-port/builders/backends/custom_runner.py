"""Trusted helper executed inside the build sandbox by backends.custom.build_custom.

It loads the recipe's declared build/build.py there and calls its optional prepare(ctx) and
required build(ctx). The host process never imports recipe code. Invocation:

    python -I -B custom_runner.py '<spec as JSON>'

The context given to the hooks offers:
    ctx.python                    interpreter of this sandbox, for commands passed to ctx.run()
    ctx.source_dir, ctx.source    unpacked and patched sdist to build from
    ctx.work_dir, ctx.work        work directory; every path a hook uses must stay inside it
    ctx.build_dir                 empty directory for the hook's own files
    ctx.dist_dir, ctx.dist        directory that receives the wheel
    ctx.resource(name)            file prepared under resources/ for a build/build.json resource
    ctx.run(argv, cwd=...)        command inside the same sandbox; a non-zero exit fails the build
    ctx.build_wheel()             standard setuptools wheel build from ctx.source_dir
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys


class HookError(Exception):
    """A hook used the context incorrectly."""


class HookContext:
    """What a custom build may do: paths inside the work directory, prepared resources,
    commands inside the same sandbox and the standard setuptools wheel build."""

    def __init__(self, spec):
        self.source = self.source_dir = Path(spec['source'])
        self.work = self.work_dir = Path(spec['work'])
        self.build_dir = Path(spec['build_dir'])
        self.dist = self.dist_dir = Path(spec['dist'])
        self.python = sys.executable
        self.resources = spec.get('resources', {})

    def _inside(self, path):
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(self.work):
            raise HookError(f'path outside the work directory is not allowed: {path}')
        return resolved

    def resource(self, name):
        """The file that a build/build.json copy step prepared under resources/ for `name`.

        The name is the resource's key in build/build.json. Resources that are not copied to
        the resources directory, or copied to several destinations, are refused like links and
        destinations outside the work directory.
        """
        destinations = self.resources.get(name, ()) if isinstance(name, str) else ()
        if not destinations:
            raise HookError(f'unknown resource or none copied to the resources directory: {name!r}')
        if len(destinations) != 1:
            raise HookError(f'ambiguous resource copied to several destinations: {name!r}')
        parts = destinations[0].split('/')
        if any(part in ('', '.', '..') for part in parts):
            raise HookError(f'unsafe resource destination: {destinations[0]!r}')
        path = self.work
        for part in ('resources', *parts):
            path = path / part
            if path.is_symlink():
                raise HookError(f'resource path contains a link: {name!r}')
        if not path.is_file() or not path.resolve().is_relative_to(self.work):
            raise HookError(f'resource is not a prepared regular file: {name!r}')
        return path

    def run(self, argv, *, cwd=None, timeout=600):
        """Run a command in the sandbox; a non-zero exit status fails the custom build."""
        if not argv or not all(isinstance(argument, str) and '\0' not in argument for argument in argv):
            raise HookError('run() expects a list of argument strings')
        directory = self._inside(cwd or self.work)
        if not directory.is_dir():
            raise HookError(f'working directory does not exist: {cwd}')
        subprocess.run(argv, cwd=directory, check=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def build_wheel(self):
        """Build a wheel from the assembled source with the standard setuptools frontend."""
        self.dist.mkdir(exist_ok=True)
        self.run([sys.executable, '-I', '-m', 'build', '--wheel', '--no-isolation', '--outdir', str(self.dist),
                  str(self.source)])
        return self.dist


def main(argv):
    spec = json.loads(argv[1])
    path = Path(spec['script'])
    module_spec = importlib.util.spec_from_file_location('recipe_custom_build', path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    context = HookContext(spec)
    for name, required in (('prepare', False), ('build', True)):
        hook = getattr(module, name, None)
        if hook is None:
            if required:
                raise HookError(f'{path.name} must define build(ctx)')
            continue
        if not callable(hook):
            raise HookError(f'{name} must be a function')
        print(f'Custom: {name}', flush=True)
        hook(context)


if __name__ == '__main__':
    try:
        main(sys.argv)
    except Exception as error:  # Report the failing hook; the non-zero exit status is what matters.
        print(f'Custom build failed: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
        raise

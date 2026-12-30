"""Per-build paths and isolated Linux runner."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from common.target_link import library_file
from .runtime import compiler_env


SANDBOX_PATH = f'{sys.prefix}/bin:/usr/bin:/bin'
CXX_VARIABLE = 'OHOS_HOST_CXX_BIN'


def host_cxx(value):
    """The C++ compiler a maintainer preinstalled for host builds, or None when not named.

    Only the invoking environment's OHOS_HOST_CXX_BIN selects it, never a recipe: one executable
    file and the host-tools directory beside its own directory are mounted read-only at their
    own paths. Nothing is downloaded, installed or copied.
    """
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or ':' in value or '\0' in value:
        raise ValueError(f'{CXX_VARIABLE} must be one absolute path')
    if path.resolve() != path or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f'{CXX_VARIABLE} is not an executable regular file at its real path: {value}')
    tools = path.parent.parent / 'host-tools'
    if tools.resolve() != tools or not tools.is_dir():
        raise ValueError(f'missing host-tools directory beside the compiler directory: {tools}')
    return path, tools


def require_tools(names):
    """Check executable names on the build PATH, never run a recipe-supplied probe."""
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+-]*', name):
            raise ValueError(f'invalid tool name: {name!r}')
        if shutil.which(name, path=SANDBOX_PATH) is None:
            raise ValueError(f'missing build tool on sandbox PATH: {name}')


def checked_env(values):
    if not isinstance(values, dict):
        raise ValueError('expected environment object')
    for key, value in values.items():
        if (not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', key) or not isinstance(value, str) or '\0' in value
                or key in {'PATH', 'HOME', 'CC', 'CXX', 'AR', 'LD', 'LDSHARED', 'CPPFLAGS',
                           'XDG_CACHE_HOME', 'BASH_ENV', 'ENV', 'VIRTUAL_ENV'}
                or key.startswith(('LD_', 'PYTHON', '_PYTHON', 'PIP_', 'OHOS_', 'SETUPTOOLS_'))):
            raise ValueError(f'invalid or protected environment key: {key}')
    return values


@dataclass
class BuildContext:
    recipe: Path
    work: Path
    source: Path
    plan: dict
    sdk: Path | None
    headers: Path | None

    def run(self, argv, *, stage='build', timeout=600):
        if self.plan['mode'] == 'native':
            from .native import run_native
            return run_native(self, argv, stage, timeout)
        cmd = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
               '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
               '--symlink', 'usr/bin', '/bin', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp']
        for path in dict.fromkeys((sys.base_prefix, sys.prefix)):
            if path != '/usr':
                cmd.extend(['--ro-bind', path, path])
        env = {'PATH': SANDBOX_PATH, 'HOME': '/tmp', 'LANG': 'C.UTF-8', 'PIP_NO_INDEX': '1'}
        installed = self.work / 'installed'
        if stage == 'build':
            for path in (self.recipe, self.sdk, self.headers):
                if path:
                    cmd.extend(['--ro-bind', path, path])
            # Host builds only: cross, pip and tests never see the maintainer's compiler.
            cxx = host_cxx(os.environ.get(CXX_VARIABLE)) if self.plan['mode'] == 'host' else None
            if cxx:
                for path in cxx:
                    cmd.extend(['--ro-bind', str(path), str(path)])
                env['CXX'] = str(cxx[0])
            cmd.extend(['--bind', self.work, self.work])
            cwd = self.work
            env.update(HOME=str(self.work), XDG_CACHE_HOME=str(self.work / 'resources'))
            link = self.plan.get('target_link')
            if self.plan['mode'] == 'cross' and link is not None and link['status'] == 'strict':
                # Strict link mode: the validated target library, read-only at one fixed sandbox path.
                cmd.extend(['--ro-bind', *map(str, library_file(link))])
            env.update(compiler_env(self.plan['mode'], self.plan['runtime'], self.sdk, self.headers, link))
            env.update(checked_env(self.plan['env']))
        elif stage == 'install':
            dist = self.work / 'dist'
            cmd.extend(['--ro-bind', dist, dist, '--bind', installed, installed])
            cwd = '/tmp'
        elif stage == 'test':
            cmd.extend(['--ro-bind', self.recipe, self.recipe, '--ro-bind', installed, installed])
            cwd = self.recipe
            env.update(checked_env(self.plan['port']['test'].get('env', {})))
        else:
            raise ValueError(f'unknown sandbox stage: {stage}')
        for key, value in env.items():
            cmd.extend(['--setenv', key, value])
        subprocess.run([*cmd, '--chdir', cwd, '--', *argv], check=True, timeout=timeout,
                       env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL)

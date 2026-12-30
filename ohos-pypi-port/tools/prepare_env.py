"""Prepare a fresh, in-place CPython 3.12 host venv from a repository profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = {'abess': '0.4.11', 'orjson': '3.13.0'}
BWRAP = '/usr/bin/bwrap'
PIN = re.compile(r'([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([0-9][A-Za-z0-9._+!-]*)'
                 r'[ \t]+--hash=sha256:([a-fA-F0-9]{64})')
PIP = ['-m', 'pip', '--isolated', '--disable-pip-version-check', '--no-input', '--no-cache-dir']
WHEEL_FLAGS = ['--require-hashes', '--only-binary=:all:', '--no-deps']


def checked_path(path):
    path = Path(path).absolute()
    if '..' in path.parts or any(part.is_symlink() for part in (*path.parents, path)):
        raise ValueError(f'unsafe path (symlink or ..): {path}')
    return path


def trusted_file(relative):
    path = checked_path(ROOT / relative)
    if not path.is_file():
        raise ValueError(f'missing repository file: {path}')
    return path


def check_paths(dest, cache):
    dest, cache = checked_path(dest), checked_path(cache)
    if dest.exists():
        raise ValueError(f'destination must not exist: {dest}')
    if dest.is_relative_to(cache) or cache.is_relative_to(dest):
        raise ValueError('destination and cache must not overlap')
    for path in (dest, cache):
        if ROOT.is_relative_to(path) or (path.is_relative_to(ROOT) and not path.is_relative_to(ROOT / 'out')):
            raise ValueError(f'use a separate directory outside the repository or under out/: {path}')
        if any((parent / 'pyvenv.cfg').exists() for parent in (path, *path.parents)):
            raise ValueError(f'path inside an existing virtual environment: {path}')
        if path.exists() and not path.is_dir():
            raise ValueError(f'not a directory: {path}')
    if os.pathsep in str(dest):
        raise ValueError('destination cannot contain the PATH separator')
    return dest, cache


def read_lock(path):
    """Allow only single, exact wheel pins. In particular, no pip directives or URLs."""
    pins = {}
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError(f'{path}:{number}: expected name==version --hash=sha256:HEX')
        name = re.sub(r'[-_.]+', '-', match[1]).lower()
        if name in pins:
            raise ValueError(f'{path}:{number}: duplicate pin for {name}')
        pins[name] = (match[3].lower(), line)
    if not pins:
        raise ValueError(f'empty requirements lock: {path}')
    return pins


def cached_wheels(wheels, pins):
    """Never expose unrelated cache files (including HTML links) to pip."""
    found = {}
    if not wheels.exists():
        return found
    if not wheels.is_dir():
        raise ValueError(f'not a wheel directory: {wheels}')
    for wheel in wheels.iterdir():
        if wheel.is_symlink() or not wheel.is_file():
            raise ValueError(f'expected flat regular wheel files: {wheel}')
        if not wheel.name.endswith('.whl'):
            continue
        name = re.sub(r'[-_.]+', '-', wheel.name.split('-', 1)[0]).lower()
        if name not in pins:
            continue
        with wheel.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest == pins[name][0]:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+!-]*\.whl', wheel.name) or name in found:
                raise ValueError(f'ambiguous or unsafe cached wheel: {wheel.name}')
            found[name] = wheel
    return found


def run(argv, dest, cache, scratch, offline, *, capture=False):
    env = {'PATH': f'{dest}/bin:/usr/bin:/bin', 'HOME': str(scratch), 'TMPDIR': str(scratch),
           'LANG': 'C.UTF-8', 'PIP_CONFIG_FILE': os.devnull}
    # Keep the host and existing venv read-only. In offline mode the network namespace
    # also covers install.py and its children, independently of pip's --no-index.
    if offline:
        env['PIP_NO_INDEX'] = '1'
    argv = [BWRAP, '--die-with-parent', '--unshare-pid', *(['--unshare-net'] if offline else []),
            '--ro-bind', '/', '/', '--bind', dest, dest, '--bind', cache, cache,
            '--dev', '/dev', '--proc', '/proc', '--', *argv]
    return subprocess.run(argv, cwd=scratch, env=env, stdin=subprocess.DEVNULL, check=True,
                          stdout=subprocess.PIPE if capture else None, text=True, timeout=1800)


def checked_cxx(value):
    """A trusted preinstalled C++ executable for the abess preflight; nothing is installed or copied."""
    if value is None:
        return None
    path = Path(value)
    if (not path.is_absolute() or ':' in str(value) or '\0' in str(value)
            or not path.is_file() or not os.access(path, os.X_OK)):
        raise ValueError(f'--cxx-bin must be an absolute executable file: {value}')
    return path


def prepare(profile, dest, cache, offline=False, cxx_bin=None):
    if (sys.implementation.name != 'cpython' or sys.version_info[:2] != (3, 12)
            or sys.platform != 'linux' or platform.machine() != 'x86_64'):
        raise ValueError('requires CPython 3.12 on Linux x86_64')
    if profile not in VERSIONS:
        raise ValueError(f'unsupported profile: {profile}')
    if cxx_bin is not None and profile != 'abess':
        raise ValueError('--cxx-bin is only used by the abess profile')
    # Only abess/install.py's read-only preflight receives it; nothing is installed here.
    cxx_bin = checked_cxx(cxx_bin)
    version = VERSIONS[profile]
    dest, cache = check_paths(dest, cache)
    directory = Path('builders/profiles') / profile
    lock = trusted_file(directory / 'requirements.lock')
    installer = trusted_file(directory / 'install.py')
    builder = trusted_file('builders/build.py')
    pins = read_lock(lock)
    wheels = checked_path(cache / 'wheels' / profile)
    found = cached_wheels(wheels, pins)
    missing = [name for name in pins if name not in found]
    if offline and missing:
        raise ValueError(f'offline: missing or SHA256-mismatched wheels in {wheels}: {", ".join(missing)}')
    if not os.access(BWRAP, os.X_OK):
        raise ValueError(f'environment isolation requires {BWRAP}')

    # Reserve the final location exclusively. Moving the venv later breaks entry-point shebangs.
    wheels.mkdir(parents=True, exist_ok=True)
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    python = dest / 'bin/python'
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=dest) as tmp:
        scratch = Path(tmp)

        def invoke(*args, capture=False):
            return run([python, '-I', *args], dest, cache, scratch, offline, capture=capture)

        run([sys.executable, '-I', '-m', 'venv', dest], dest, cache, scratch, offline)
        if missing:
            pending = scratch / 'missing.lock'
            pending.write_text(''.join(pins[name][1] + '\n' for name in missing), encoding='utf-8')
            # Download separately so a partial download cannot overwrite an existing cache entry.
            with tempfile.TemporaryDirectory(prefix='.download-', dir=cache) as staging:
                invoke(*PIP, 'download', *WHEEL_FLAGS, '--index-url', 'https://pypi.org/simple',
                       '--dest', staging, '-r', pending)
                fetched = cached_wheels(Path(staging), pins)
                for name in missing:
                    if name not in fetched:
                        raise ValueError(f'missing verified download: {name}')
                    wheel = fetched[name]
                    (wheels / wheel.name).hardlink_to(wheel)
                    found[name] = wheels / wheel.name

        # Install only local, hash-checked wheels, even when online filling was enabled.
        links = scratch / 'wheels'
        links.mkdir()
        for wheel in found.values():
            (links / wheel.name).symlink_to(wheel)
        invoke(*PIP, 'install', *WHEEL_FLAGS, '--no-index', '--find-links', links, '-r', lock)
        invoke(installer, '--cache', cache, *(['--offline'] if offline else []),
               *(['--cxx-bin', cxx_bin] if cxx_bin is not None else []))
        invoke(*PIP, 'check')
        result = invoke(builder, '--package', profile, '--version', version, '--mode', 'host', '--plan',
                        capture=True)
        plan = json.loads(result.stdout)
        if (not isinstance(plan, dict) or plan.get('mode') != 'host' or plan.get('kind') != 'port'
                or not isinstance(plan.get('port'), dict) or plan['port'].get('name') != profile
                or plan['port'].get('version') != version):
            raise ValueError('unexpected host plan identity')
    print(f'READY: {profile}=={version} (host plan only): {python}')
    return python


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', required=True, choices=VERSIONS)
    parser.add_argument('--dest', type=Path, required=True, help='new venv directory (must not exist)')
    parser.add_argument('--cache', type=Path, required=True, help='shared wheel and toolchain cache root')
    parser.add_argument('--offline', action='store_true', help='require cached inputs and disable networking')
    parser.add_argument('--cxx-bin', type=Path,
                        help='trusted preinstalled c++ executable, only checked by the abess preflight')
    args = parser.parse_args()
    try:
        prepare(args.profile, args.dest, args.cache, args.offline, args.cxx_bin)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'prepare_env: {exc}\n')


if __name__ == '__main__':
    main()

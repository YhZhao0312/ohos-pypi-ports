"""Restore the orjson host Rust toolchain inside a fresh CPython venv, without rustup."""
import argparse
import hashlib
from pathlib import Path
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request


# xz_hash values from https://static.rust-lang.org/dist/channel-rust-1.95.0.toml
DIST = 'https://static.rust-lang.org/dist/2026-04-16/'
TARGET = 'x86_64-unknown-linux-gnu'
VERSION = '1.95.0'
DIGESTS = {
    'rustc': '8426a3d170a5879f5682f5fbdd024a1779b3951e7baba685af2d6dc32a6dfc15',
    'cargo': 'e74edd2cf7d0f1f1383b4f00eb90c843750bc489e2ccf7214e6476678a907425',
    'rust-std': '047ea7098803d3500fa1072e9cee5392697e21525559e4458128a2bf874aa382',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def no_links(path):
    for part in (path, *path.parents):
        require(not part.is_symlink(), f'symlink not allowed: {part}')


def verify(path, digest):
    no_links(path)
    require(path.is_file(), f'missing Rust archive: {path}')
    with path.open('rb') as stream:
        require(hashlib.file_digest(stream, 'sha256').hexdigest() == digest, f'hash mismatch: {path}')


def fetch(directory, component, digest, offline):
    path = directory / f'{component}-{VERSION}-{TARGET}.tar.xz'
    no_links(path)
    if not path.exists():
        require(not offline, f'offline: missing Rust archive: {path.name}')
        directory.mkdir(parents=True, exist_ok=True)
        url = DIST + path.name
        with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
            download = Path(tmp) / path.name
            with urllib.request.urlopen(url, timeout=120) as response, download.open('xb') as out:
                require(response.url == url, 'unexpected Rust download redirect')
                shutil.copyfileobj(response, out)
            verify(download, digest)
            try:
                path.hardlink_to(download)
            except FileExistsError:
                pass
    verify(path, digest)
    return path


def extract(archive, component, dest):
    # Do not run install.sh or copy the distribution's shell helpers into bin/.
    root = archive.name.removesuffix('.tar.xz')
    package = 'rust-std-' + TARGET if component == 'rust-std' else component
    dest.mkdir()
    with tarfile.open(archive, 'r|xz') as tar:
        for member in tar:
            parts = member.name.split('/')
            require(parts[0] == root and all(s not in ('', '.', '..') and '\\' not in s for s in parts)
                    and (member.isfile() or member.isdir()), f'unsafe Rust member: {member.name}')
            if member.isdir() or len(parts) < 4 or parts[1] != package:
                continue
            if parts[2:] not in (['bin', 'rustc'], ['bin', 'cargo'], ['bin', 'rustdoc']) and parts[2] != 'lib':
                continue
            target = dest.joinpath(*parts[2:])
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, target.open('xb') as out:
                shutil.copyfileobj(src, out)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)


def install(cache, offline):
    prefix = Path(sys.prefix)
    require(sys.platform == 'linux' and platform.machine() == 'x86_64' and sys.implementation.name == 'cpython'
            and sys.version_info[:2] == (3, 12), 'expected Linux x86_64 CPython 3.12')
    require(prefix.resolve() != Path(sys.base_prefix).resolve() and (prefix / 'pyvenv.cfg').is_file(),
            'a fresh virtual environment is required')
    for folder in (prefix / 'bin', prefix / 'lib'):
        no_links(folder)
        require(folder.is_dir(), f'missing venv directory: {folder}')
    require(Path('/usr/bin/gcc').is_file(), 'missing host gcc')
    for binary in ('rustc', 'rustdoc', 'cargo', 'cc'):
        path = prefix / 'bin' / binary
        require(not path.exists() and not path.is_symlink(), f'not overwriting: {path}')
    directory = cache.absolute() / 'toolchains' / 'orjson'
    archives = {name: fetch(directory, name, digest, offline) for name, digest in DIGESTS.items()}
    with tempfile.TemporaryDirectory(dir=prefix) as tmp:
        staging = Path(tmp)
        for name, archive in archives.items():
            # Verify a private snapshot: the shared cache may change after fetch().
            snapshot = staging / archive.name
            shutil.copyfile(archive, snapshot)
            verify(snapshot, DIGESTS[name])
            extract(snapshot, name, staging / name)
        # Stage a complete file list before writing anything to bin/ or lib/.
        files = {}
        for name in archives:
            base = staging / name
            for src in base.rglob('*'):
                if src.is_file():
                    target = prefix / src.relative_to(base)
                    no_links(target)
                    require(not target.exists() and target not in files, f'not overwriting: {target}')
                    files[target] = src
        for name in ('rustc', 'cargo'):
            require(prefix / 'bin' / name in files, f'missing {name}')
        require(any(p.name.startswith('libstd-') and p.suffix == '.rlib' for p in files), 'missing Rust std')
        # /usr/bin/cc often points into /etc/alternatives, not mounted in the build sandbox.
        cc = prefix / 'bin/cc'
        require(not cc.exists() and not cc.is_symlink(), f'not overwriting: {cc}')
        for target, src in files.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.hardlink_to(src)
        cc.symlink_to('/usr/bin/gcc')
    print(f'Installed Rust {VERSION} ({TARGET}) in {prefix}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    try:
        install(args.cache, args.offline)
    except (ValueError, OSError, tarfile.TarError) as exc:
        parser.exit(1, f'orjson profile: {exc}\n')


if __name__ == '__main__':
    main()

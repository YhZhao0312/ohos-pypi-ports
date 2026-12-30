"""Read-only checks for the pilot's native CPython 3.12 wheels."""
import base64
import csv
from email.parser import HeaderParser
import hashlib
import io
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _filename(filename, port, tag):
    # Check the literal tag too: packaging expands compressed tags into a set,
    # which would hide duplicates such as cp312.cp312.
    _require(filename.endswith(f'-{tag}.whl'), f'unexpected wheel tag: {filename}')
    name, version, build, _ = parse_wheel_filename(filename)
    parts = filename.split('-')
    _require(parts[1] == parts[1].strip(), f'invalid wheel filename: {filename}')
    if build:
        _require(re.fullmatch(r'[0-9][a-zA-Z0-9_.]*', parts[2]), f'invalid wheel build tag: {filename}')
    _require(name == canonicalize_name(port['name'], validate=True), f'wheel name mismatch: {filename}')
    _require(version == Version(port['version']), f'wheel version mismatch: {filename}')
    return name, version, f'{parts[0]}-{parts[1]}.dist-info'


def _members(archive, root):
    infos = archive.infolist()
    _require(len({info.filename for info in infos}) == len(infos), 'duplicate zip entries')
    files = {info.filename for info in infos if not info.is_dir()}
    for info in infos:
        name = info.filename
        path = name.removesuffix('/')
        parts = path.split('/')
        _require(info.orig_filename == name and not re.search(r'[\\:\x00-\x1f\x7f]', path)
                 and all(part not in ('', '.', '..') for part in parts), f'unsafe member path: {name!r}')
        kind = stat.S_IFMT(info.external_attr >> 16)
        _require(kind in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG),
                 f'link or invalid member type: {name}')
        _require(not info.flag_bits & 1, f'encrypted member: {name}')
        if info.is_dir():
            _require(not info.file_size and path not in files, f'invalid directory entry: {name}')
            # Check the local header against the central directory for directories too.
            archive.read(info)
        _require(not any(str(parent) in files for parent in PurePosixPath(path).parents),
                 f'file used as directory: {name}')
        for index, part in enumerate(parts):
            if part.lower().endswith('.dist-info'):
                _require(index == 0 and part == root, f'unexpected .dist-info directory: {name}')
    _require({f'{root}/{field}' for field in ('METADATA', 'WHEEL', 'RECORD')} <= files,
             f'expected METADATA, WHEEL and RECORD in {root}')
    return files


def _record(archive, record, files):
    listed = {}
    with archive.open(record) as stream, io.TextIOWrapper(stream, encoding='utf-8', newline='') as text:
        for row in csv.reader(text, strict=True):
            _require(len(row) == 3 and row[0], 'invalid RECORD row: expected path,hash,size')
            name, digest, size = row
            # Exact membership also rules out path aliases in RECORD.
            _require(name in files and name not in listed, f'unknown or duplicate RECORD path: {name!r}')
            listed[name] = (digest, size)
    _require(listed.keys() == files, 'RECORD does not list every file')
    _require(listed.pop(record) == ('', ''), 'RECORD must have empty hash and size for itself')
    return listed


def _metadata(archive, root, name, version, tag):
    metadata = HeaderParser().parsestr(archive.read(f'{root}/METADATA').decode())
    names = metadata.get_all('Name', [])
    versions = metadata.get_all('Version', [])
    _require(not metadata.defects, 'invalid METADATA headers')
    _require(len(names) == 1 and canonicalize_name(names[0].strip(), validate=True) == name,
             'METADATA name mismatch')
    _require(len(versions) == 1 and Version(versions[0]) == version, 'METADATA version mismatch')
    wheel = HeaderParser().parsestr(archive.read(f'{root}/WHEEL').decode())
    tags = [value.strip() for value in wheel.get_all('Tag', [])]
    _require(not wheel.defects and not wheel.get_payload().strip() and tags == [tag], 'invalid internal wheel tag')


def _check_files(archive, listed, machine, suffix):
    count = 0
    modules = []
    for name, fields in listed.items():
        with archive.open(name) as stream:
            header = stream.read(20)
            digest = hashlib.sha256(header)
            size = len(header)
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        encoded = base64.urlsafe_b64encode(digest.digest()).rstrip(b'=').decode('ascii')
        _require(fields == (f'sha256={encoded}', str(size)), f'RECORD mismatch: {name}')

        # APSW includes both ordinary shared libraries and extensionless ELF tools.
        if not header.startswith(b'\x7fELF') and not name.endswith('.so'):
            continue
        _require(len(header) == 20 and header[:6] == b'\x7fELF\x02\x01'
                 and int.from_bytes(header[18:20], 'little') == machine, f'wrong ELF architecture: {name}')
        count += 1
        basename = name.rsplit('/', 1)[-1]
        if '.cpython-' in basename or basename.endswith('.abi3.so'):
            stem = basename.removesuffix(suffix)
            _require(stem and stem != basename and '.cpython-' not in stem, f'wrong ABI suffix: {name}')
            modules.append(name)
    _require(modules, 'no native extension; pure Python fallback is not accepted')
    return count, sorted(modules)


def audit(wheel: Path, port: dict, cross: bool) -> dict:
    """Validate a pilot wheel without extracting or executing it; return a JSON summary."""
    if cross:
        _require(port['platform_tag'] == 'ohos_aarch64', 'expected ohos_aarch64 platform tag')
        target, machine, suffix = 'ohos_aarch64', 183, '.cpython-312-aarch64-linux-ohos.so'
    else:
        target, machine, suffix = 'linux_x86_64', 62, '.cpython-312-x86_64-linux-gnu.so'
    tag = f'cp312-cp312-{target}'
    name, version, root = _filename(wheel.name, port, tag)
    with wheel.open('rb') as source:
        try:
            with zipfile.ZipFile(source) as archive:
                files = _members(archive, root)
                listed = _record(archive, f'{root}/RECORD', files)
                _metadata(archive, root, name, version, tag)
                count, modules = _check_files(archive, listed, machine, suffix)
        except (zipfile.BadZipFile, csv.Error) as exc:
            raise ValueError(f'invalid wheel ZIP or RECORD CSV: {exc}') from exc
        source.seek(0)
        sha256 = hashlib.file_digest(source, 'sha256').hexdigest()
    return {'tag': tag, 'machine': machine, 'elf_count': count, 'modules': modules, 'sha256': sha256}

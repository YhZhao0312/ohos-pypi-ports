"""Finalize a freshly built native wheel. Never substitute historical payloads or signatures."""
import base64
import csv
from datetime import datetime, timezone
from email.parser import HeaderParser
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
import sysconfig
import tempfile
import zipfile


PLATFORM = 'ohos_aarch64'
TAG = 'cp312-cp312-' + PLATFORM
EXTENSION = '.cpython-312-aarch64-linux-ohos.so'
DEFAULT_EPOCH = 315532800  # 1980-01-01 UTC, the first ZIP timestamp.
# Description content types by README suffix; the only offline evidence besides PKG-INFO.
README_TYPES = {'rst': 'text/x-rst', 'md': 'text/markdown', 'markdown': 'text/markdown', 'txt': 'text/plain'}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _native():
    system = os.uname()
    _require(system.sysname.lower() in ('ohos', 'openharmony', 'harmonyos')
             and system.machine.lower() in ('aarch64', 'arm64') and sys.byteorder == 'little',
             'native finalization requires HarmonyOS/OHOS AArch64')
    _require(sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12),
             'native finalization requires CPython 3.12')


def _timestamp():
    value = os.environ.get('SOURCE_DATE_EPOCH', str(DEFAULT_EPOCH))
    _require(re.fullmatch('[0-9]{1,10}', value) and DEFAULT_EPOCH <= int(value) <= 4354819199,
             'SOURCE_DATE_EPOCH must be a ZIP timestamp in 1980..2107 UTC')
    return datetime.fromtimestamp(int(value) & ~1, timezone.utc).timetuple()[:6]


def _identity(wheel, port):
    name, version = port['name'], port['version']
    _require(re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name)
             and re.fullmatch(r'[0-9][a-zA-Z0-9_.+!]*', version), 'invalid native package identity')
    _require(port.get('platform_tag') == PLATFORM and port.get('ecosystem', {}).get('abi', 'cp') == 'cp',
             'expected an ohos_aarch64 CPython port')
    stem = f"{name.replace('-', '_')}-{version}"
    target = f'{stem}-{TAG}.whl'
    source_tag = TAG
    if wheel.name != target:
        alias = port.get('retag_from')
        _require(alias in ('ohos_arm64', 'harmonyos_aarch64', 'openharmony_aarch64')
                 and alias == sysconfig.get_platform().replace('-', '_').lower(),
                 'foreign wheel or undeclared native platform alias')
        source_tag = 'cp312-cp312-' + alias
        _require(wheel.name == f'{stem}-{source_tag}.whl', 'wheel identity or ABI mismatch')
    return target, stem + '.dist-info', source_tag


def _field(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=')
    return 'sha256=' + digest.decode('ascii'), str(len(data))


def _check_record(files, record):
    listed = {}
    try:
        for row in csv.reader(io.StringIO(files[record].decode(), newline=''), strict=True):
            _require(len(row) == 3 and row[0] not in listed, 'invalid or duplicate RECORD row')
            listed[row[0]] = tuple(row[1:])
    except csv.Error as exc:
        raise ValueError(f'invalid RECORD: {exc}') from exc
    _require(listed.keys() == files.keys(), 'RECORD file list mismatch')
    for name, data in files.items():
        _require(listed[name] == (('', '') if name == record else _field(data)), f'RECORD mismatch: {name}')


def _load(wheel, root, port, source_tag):
    files, executable, seen = {}, set(), set()
    with zipfile.ZipFile(wheel) as archive:
        _require(len(archive.infolist()) <= 50000 and sum(i.file_size for i in archive.infolist()) <= 512 << 20,
                 'wheel exceeds native packaging limits')
        paths = {i.filename for i in archive.infolist() if not i.is_dir()}
        for info in archive.infolist():
            name = info.filename
            parts = name.removesuffix('/').split('/')
            mode = info.external_attr >> 16
            _require(info.orig_filename == name and name not in seen and not re.search(r'[\\:\x00-\x1f\x7f]', name)
                     and all(p not in ('', '.', '..') for p in parts)
                     and not any(str(p) in paths for p in PurePosixPath(name).parents),
                     f'unsafe or duplicate wheel member: {name!r}')
            seen.add(name)
            _require(not info.flag_bits & 1 and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                     and stat.S_IFMT(mode) in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG),
                     f'unsupported wheel entry: {name!r}')
            _require(all(i == 0 and part == root for i, part in enumerate(parts)
                         if part.lower().endswith('.dist-info')), f'foreign dist-info: {name}')
            _require(not name.lower().endswith(('.dist-info/record.jws', '.dist-info/record.p7s')),
                     'refusing a signed wheel RECORD')
            data = archive.read(info)
            if info.is_dir():
                _require(not data and name[:-1] not in paths, f'invalid directory member: {name}')
                continue
            files[name] = data
            if mode & 0o111:
                executable.add(name)
    metadata, headers, record = (f'{root}/{key}' for key in ('METADATA', 'WHEEL', 'RECORD'))
    _require({metadata, headers, record} <= files.keys(), 'missing required wheel metadata')
    _check_record(files, record)
    meta = HeaderParser().parsestr(files[metadata].decode())
    names = meta.get_all('Name', [])
    _require(not meta.defects and len(names) == 1 and re.sub('[-_.]+', '-', names[0].lower()) == port['name']
             and meta.get_all('Version') == [port['version']], 'METADATA identity mismatch')
    tags = HeaderParser().parsestr(files[headers].decode())
    _require(not tags.defects and not tags.get_payload().strip() and tags.get_all('Tag') == [source_tag]
             and tags.get_all('Wheel-Version') == ['1.0'] and tags.get_all('Root-Is-Purelib') == ['false'],
             'invalid WHEEL format, platform tag or purelib flag')
    if source_tag != TAG:
        pattern = rb'(?im)^(Tag:[ \t]*)' + re.escape(source_tag.encode()) + rb'(?=\r?$)'
        files[headers], count = re.subn(pattern, rb'\g<1>' + TAG.encode(), files[headers])
        _require(count == 1, 'ambiguous native WHEEL tag')
    return files, executable, record


def _check_payloads(files):
    # The initial native route only accepts unstripped section tables with an OHOS note.
    # The device linker writes a .codesign section into every .so it links. It is kept as is in
    # dist-raw/ and dist/ and never interpreted or rewritten here: only the SDK tool's
    # display-sign text (sign_wheel.signature_status) decides whether a member is signed.
    extensions = 0
    for name, data in files.items():
        if not data.startswith(b'\x7fELF') and not name.endswith('.so'):
            continue
        _require(len(data) >= 64 and data[:7] == b'\x7fELF\x02\x01\x01'
                 and struct.unpack_from('<HHI', data, 16) in ((2, 183, 1), (3, 183, 1)),
                 f'expected AArch64 ELF: {name}')
        offset, = struct.unpack_from('<Q', data, 40)
        size, count, index = struct.unpack_from('<HHH', data, 58)
        _require(size == 64 and 0 < index < count and offset >= 64 and offset + count * size <= len(data),
                 f'invalid ELF section table: {name}')
        strings, length = struct.unpack_from('<QQ', data, offset + index * size + 24)
        _require(strings + length <= len(data), f'invalid ELF string table: {name}')
        table = data[strings:strings + length]
        found = False
        for i in range(count):
            pos = offset + i * size
            start, kind = struct.unpack_from('<II', data, pos)
            end = table.find(b'\0', start)
            _require(end >= 0, f'invalid ELF section name: {name}')
            section = table[start:end]
            if section == b'.note.ohos.ident':
                address, length = struct.unpack_from('<QQ', data, pos + 24)
                _require(kind == 7 and length and address + length <= len(data), f'invalid OHOS note: {name}')
                found = True
        _require(found, f'missing OHOS identification note: {name}')
        if '.cpython-' in name.rsplit('/', 1)[-1] or name.endswith('.abi3.so'):
            _require(name.endswith(EXTENSION) and data[16:18] == b'\x03\0', f'unexpected extension ABI: {name}')
            extensions += 1
    _require(extensions, 'no OHOS CPython 3.12 extension')


def _order(files, record):
    # Keep .dist-info last, with RECORD itself after every payload it describes.
    prefix = record.rsplit('/', 1)[0] + '/'
    return sorted(files.keys() - {record}, key=lambda name: (name.startswith(prefix), name))


def _description_type(source):
    """(content type, where it came from) for a description body, from offline evidence only:
    PKG-INFO in the source root first, then the suffix of a README there. (None, reason) otherwise."""
    if source is None:
        return None, 'no source directory was given'
    source = Path(source)
    pkg_info = source / 'PKG-INFO'
    if pkg_info.is_file():
        try:
            headers = HeaderParser().parsestr(pkg_info.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError):
            headers = None
        value = headers.get('Description-Content-Type', '').strip() if headers else ''
        if re.fullmatch(r'[^\s;]+(?:;.*)?', value):
            return value, 'PKG-INFO'
    found = {}
    try:
        entries = sorted(source.iterdir())
    except OSError:
        entries = []
    for path in entries:
        stem, dot, suffix = path.name.partition('.')
        kind = README_TYPES.get(suffix.lower())
        if dot and stem.lower() == 'readme' and kind and path.is_file():
            found.setdefault(kind, path.name)
    if len(found) == 1:
        return next(iter(found.items()))
    if found:
        return None, 'ambiguous README suffixes: ' + ', '.join(sorted(found.values()))
    return None, ('PKG-INFO has no Description-Content-Type and the source root has no README '
                  'with a known suffix')


def _fix_metadata(files, metadata, source):
    """Give a METADATA without Description-Content-Type the one the old build scripts inserted.

    Like them, the header goes right before the first Summary: line (after the header fields
    when there is none), and only when a non-empty description body follows the headers. The
    content type comes from offline evidence and is never guessed. The member is changed in
    place, before RECORD is rebuilt. None means nothing needed doing; otherwise the result
    names the member, the inserted line and the evidence, or the reason nothing was inserted.
    """
    if source is None:
        return None
    try:
        lines = files[metadata].decode('utf-8').splitlines(keepends=True)
    except UnicodeDecodeError:
        return {'member': metadata, 'inserted': None, 'reason': 'METADATA is not valid UTF-8'}
    end = next((i for i, line in enumerate(lines) if not line.strip()), len(lines))
    if (any(line.lower().startswith('description-content-type:') for line in lines[:end])
            or not ''.join(lines[end:]).strip()):
        return None
    kind, origin = _description_type(source)
    if kind is None:
        return {'member': metadata, 'inserted': None, 'reason': origin}
    inserted = f'Description-Content-Type: {kind}'
    index = next((i for i, line in enumerate(lines[:end]) if line.lower().startswith('summary:')), end)
    ending = '\r\n' if lines[index].endswith('\r\n') else '\n'
    lines.insert(index, inserted + ending)
    files[metadata] = ''.join(lines).encode('utf-8')
    return {'member': metadata, 'inserted': inserted, 'source': origin}


def _write_archive(path, files, executable, record, timestamp):
    order = _order(files, record)
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, lineterminator='\n')
    for name in order:
        writer.writerow((name, *_field(files[name])))
    writer.writerow((record, '', ''))
    files[record] = buffer.getvalue().encode('utf-8')
    # Stored entries avoid differences between compressor implementations.
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_STORED) as archive:
        for name in [*order, record]:
            info = zipfile.ZipInfo(name, timestamp)
            info.create_system = 3
            mode = 0o755 if name in executable else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, files[name])


def _check_archive(path, timestamp, executable, record):
    """Re-read a published wheel and require exactly the container _write_archive produces."""
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        _require(archive.comment == b'' and names == [*_order(dict.fromkeys(names), record), record],
                 'signed wheel member order or archive comment is not normalized')
        for info in infos:
            mode = 0o755 if info.filename in executable else 0o644
            _require(info.date_time == timestamp and info.compress_type == zipfile.ZIP_STORED
                     and info.create_system == 3 and info.external_attr == (stat.S_IFREG | mode) << 16
                     and not info.comment and not info.extra, f'signed wheel entry is not normalized: {info.filename!r}')


def _check_signed(original, signed, record):
    """A signed copy may differ from the dist/ wheel in ELF bytes and RECORD only."""
    _require(signed.keys() == original.keys(), 'signing changed the member list')
    elves = {name for name, data in original.items() if data.startswith(b'\x7fELF')}
    changed = {name for name in original if signed[name] != original[name]}
    _require(elves and changed == elves | {record}, 'self-signature must change exactly every ELF member and RECORD')


def _sign_tool():
    # The same trusted module the cross builder loads; never a module from sys.path or the wheel.
    path = Path(__file__).resolve().parents[2] / 'tools' / 'sign_wheel.py'
    _require(path.resolve() == path and path.is_file(), f'expected the trusted signing tool module: {path}')
    spec = importlib.util.spec_from_file_location('sign_wheel', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _move(source, target):
    """Move a finished file into place without ever replacing `target`.

    The user storage of the device refuses rename (EPERM, EXDEV, EACCES, PermissionError). Then
    the file is copied into an exclusively created target, read back and compared with the
    source, and only afterwards is the source removed. An existing target is an error, and a
    copy that fails to verify is removed while the source stays intact.
    """
    try:
        source.rename(target)
        return
    except OSError as exc:
        if not isinstance(exc, PermissionError) and exc.errno not in (errno.EPERM, errno.EXDEV, errno.EACCES):
            raise
    data = source.read_bytes()
    created = False
    try:
        with open(target, 'xb') as stream:
            created = True
            stream.write(data)
        target.chmod(stat.S_IMODE(source.stat().st_mode))
        _require(target.read_bytes() == data, f'copied file differs from its source: {target}')
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise
    source.unlink()


def _write_sign_record(path, signer_info, members):
    """Acceptance record next to the signed wheel: the tool that ran and every ELF it changed."""
    document = {'tool': signer_info, 'elf_members': [
        {'name': name, 'sha256_before': _digest(before), 'sha256_after': _digest(after)}
        for name, before, after in members]}
    with open(path, 'x', encoding='utf-8') as stream:
        stream.write(json.dumps(document, indent=2, sort_keys=True) + '\n')
    path.chmod(0o644)


def _publish_signed(dist, original_wheel, target, root, port, timestamp, files, executable, record,
                    tool, signer, signer_info):
    # signed_members validates the dist/ wheel, requires the SDK to report every ELF signable,
    # signs each one, then requires the self-sign status and changed bytes. Only member bytes
    # come back; nothing is published there.
    _, original, signed = tool.signed_members(original_wheel, signer)
    _require(original == files, 'the signing tool read a different wheel than the normalization pass')
    _check_payloads(signed)
    _check_signed(files, signed, record)
    destination = dist.parent / 'dist-signed'
    with tempfile.TemporaryDirectory(dir=dist, prefix='.sign-') as tmp:
        staged = Path(tmp) / target
        _write_archive(staged, signed, executable, record, timestamp)
        staged.chmod(0o644)
        # Exclusive like dist-raw/: a previous run's signatures are never replaced or reused.
        destination.mkdir()
        final = destination / target
        if final.exists() or final.is_symlink():
            raise FileExistsError(final)
        _move(staged, final)
    # Confirm the published bytes, not the in-memory copy: layout, RECORD and SDK status per ELF.
    published, modes, published_record = _load(final, root, port, TAG)
    _require(published_record == record and modes == executable
             and {name: data for name, data in published.items() if name != record}
             == {name: data for name, data in signed.items() if name != record},
             'signed wheel changed during publication')
    _check_payloads(published)
    _check_archive(final, timestamp, executable, record)
    tool.check_wheel(final, signer)
    _write_sign_record(destination / 'sign-record.json', signer_info,
                       [(name, files[name], published[name]) for name in files if files[name].startswith(b'\x7fELF')])
    return final


def finalize_native(wheel: Path, port: dict, sign: bool, *, source=None, report=None) -> Path:
    """Preserve the fresh backend output in dist-raw/ and return the normalized wheel.

    The unsigned result is dist/<name>. With sign=True every ELF member of that wheel is signed
    again with the device's SDK binary-sign-tool and the result is dist-signed/<name>, together
    with dist-signed/sign-record.json naming the tool and every ELF member's hash before and after.
    dist/ and dist-raw/ keep the linker output as is, including the .codesign section it always
    carries. A METADATA member with a description body but no Description-Content-Type gets one
    from `source`, the unpacked source root, before RECORD is rebuilt; `report`, when given,
    receives it as `metadata_fix` (None when nothing was done). Signing requires the HarmonyOS
    target itself, and no signature is reused, substituted or altered. A failure raises; an
    unsigned wheel is never returned for sign=True. A successful return does not certify
    reproducibility across independent builds.
    """
    _native()
    _require(type(sign) is bool, 'sign must be a boolean')
    wheel = Path(wheel).absolute()
    dist = wheel.parent
    _require(dist.name == 'dist' and wheel.resolve() == wheel and wheel.is_file()
             and wheel.stat().st_nlink == 1, 'expected a fresh regular file in dist/')
    _require(list(dist.glob('*.whl')) == [wheel], 'expected exactly one wheel in dist/')
    target, root, source_tag = _identity(wheel, port)
    timestamp = _timestamp()
    signer = signer_info = None
    if sign:
        # Fail before touching the build output when no trusted device tool can be located.
        tool = _sign_tool()
        tool_path = tool.find_sign_tool()
        signer = tool.DeviceSigner(tool_path)
        signer_info = {'path': str(tool_path), 'sha256': _digest(Path(tool_path).read_bytes())}
    try:
        try:
            files, executable, record = _load(wheel, root, port, source_tag)
        except zipfile.BadZipFile as exc:
            raise ValueError(f'invalid native wheel: {exc}') from exc
        _check_payloads(files)
        # Before _write_archive() rebuilds RECORD, so its digest covers the patched member.
        fix = _fix_metadata(files, f'{root}/METADATA', source)
        if report is not None:
            report['metadata_fix'] = fix
        raw = dist.parent / 'dist-raw'
        result = dist / target
        with tempfile.TemporaryDirectory(dir=dist, prefix='.normalize-') as tmp:
            staged = Path(tmp) / target
            _write_archive(staged, files, executable, record, timestamp)
            staged.chmod(0o644)
            # Reserve evidence exclusively. Never overwrite a previous run or link a file
            # into the backend's writable tree. Keep the raw file even on publication failure.
            raw.mkdir(mode=0o700)
            _move(wheel, raw / wheel.name)
            if result.exists() or result.is_symlink():
                raise FileExistsError(result)
            _move(staged, result)
        if not sign:
            return result
        return _publish_signed(dist, result, target, root, port, timestamp, files, executable, record,
                               tool, signer, signer_info)
    finally:
        if signer is not None:
            signer.close()

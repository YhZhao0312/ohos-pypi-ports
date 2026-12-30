"""Compare two same-stage wheels without executing members. Exit 0: byte-identical; 1: different; 2: invalid input or baseline.

With --template PACKAGE, OLD is the pinned legacy build/build.sh of PACKAGE: its embedded wheel
template is the baseline and the script is only read as text, never executed.

ELF facts are read with readelf, found in this order: the environment variable COMPARE_READELF,
then shutil.which('readelf'), then /usr/bin/readelf. The binary runs under LC_ALL=C with a fixed
PATH and only ever sees a copy of the member; nothing from a wheel is executed.

Two signature-neutral digests are recorded for every ELF member. Both are null, with a note, when
the member has no .codesign section.

codesign_neutral_sha256 zeroes the .codesign section bytes and hashes the whole member. This is the
digest the legacy template records, so it is the one that can be compared with the old wheels.

sign_neutral_sha256 additionally zeroes the p_align field of the PT_GNU_RELRO program header before
hashing. The signing tool changes that field from 1 to 8 besides writing .codesign, so this is the
digest that stays equal between the unsigned and the signed file of one build."""
import argparse
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib


FIXTURE = Path(__file__).resolve().parents[1] / 'tests/fixtures/historical-wheel-members.json'
FIXTURE_SHA256 = '6836af5ac65c63d44cf5aacdc327a3179ca5e36b2b99a384df90b172a172e250'
HEX = re.compile(r'[0-9a-f]{64}')
# The host objdump has no AArch64 support; the SDK's LLVM disassembler is used read-only.
SDK = Path(os.environ.get('OHOS_NATIVE', str(Path.home() / 'command-line-tools/sdk/default/openharmony/native')))
OBJDUMP = SDK / 'llvm/bin/llvm-objdump'
INSN = re.compile(r'^\s*([0-9a-f]+):\s+(\S+)\s*(.*?)\s*(?:<[^>]*>)?\s*$')


class BaselineMismatch(Exception):
    """The given baseline is not the pinned one; fields is the report."""

    def __init__(self, **fields):
        super().__init__(fields['error'])
        self.fields = fields


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'expected a regular file: {path}')
    with path.open('rb') as stream:
        data = stream.read((256 << 20) + 1)
    if len(data) > 256 << 20:
        raise ValueError(f'file exceeds 256 MiB: {path}')
    return data


SECTION = re.compile(r'^\s*\[\s*(\d+)\]\s+(\S*)\s+(\S+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)'
                     r'\s*([A-Za-z]*)\s+(\d+)\s+(\d+)\s+(\d+)\s*$', re.MULTILINE)
DYNSYM = re.compile(r'^\s*\d+:\s+([0-9a-fA-F]+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*(.*)$', re.MULTILINE)


def text_opcodes(data):
    """The .text instruction sequence with addresses and immediates factored out.

    AArch64 code is position dependent in two ways: pc-relative literals (adrp/add pairs, branch
    targets, ldr literals) and absolute immediates. Disassemble and keep opcode + register operands,
    replacing every immediate and every branch target with a placeholder so two builds of the same
    source compare equal when only their layout differs. Returns None when no disassembler is available.
    """
    if not OBJDUMP.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix='wheel-text-') as tmp:
        file = Path(tmp) / 'member'
        file.write_bytes(data)
        file.chmod(0o400)
        result = subprocess.run([str(OBJDUMP), '-d', '--no-show-raw-insn', '-j', '.text', 'member'], cwd=tmp,
                                env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors='replace', timeout=60)
    if result.returncode or result.stderr:
        raise ValueError(f'llvm-objdump failed: {result.stderr[:400]}')
    sequence = []
    for line in result.stdout.splitlines():
        match = INSN.match(line)
        if not match:
            continue  # headers, labels and blank lines carry no instruction
        opcode, operands = match[2], match[3]
        operands = re.sub(r'<[^>]*>', '', operands)           # symbol+offset annotations
        operands = re.sub(r'#-?0x[0-9a-f]+|#-?\d+', '#IMM', operands)   # immediates
        # A memory operand without an offset is an offset of zero; write it the same way as a
        # nonzero one so "ldr x1, [x8]" and "ldr x1, [x8, #8]" differ only where they really do.
        operands = re.sub(r'\[([wx]\d+|sp)\]', r'[\1, #IMM]', operands)
        operands = re.sub(r'(?<![\w#])0x[0-9a-f]+', 'ADDR', operands)   # bare branch targets
        operands = re.sub(r'\s+', ' ', operands).strip().rstrip(',')
        sequence.append(f'{opcode} {operands}'.rstrip())
    return sequence


def readelf():
    """The readelf binary: $COMPARE_READELF, then shutil.which('readelf'), then /usr/bin/readelf.

    A bare COMPARE_READELF name is resolved through the caller's PATH here, because elf_details()
    runs the binary under a fixed PATH.
    """
    configured = os.environ.get('COMPARE_READELF')
    if configured:
        return shutil.which(configured) or configured
    return shutil.which('readelf') or '/usr/bin/readelf'


def elf_details(data):
    """Read-only ELF facts through readelf under LC_ALL=C. Nothing from the member is executed."""
    # Never use a ZIP member name as a path or command-line argument.
    with tempfile.TemporaryDirectory(prefix='wheel-elf-') as tmp:
        file = Path(tmp) / 'member'
        file.write_bytes(data)
        file.chmod(0o400)
        result = subprocess.run([readelf(), '-W', '-S', '-d', '--dyn-syms', 'member'], cwd=tmp,
                                env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors='replace', timeout=15)
    if result.returncode or result.stderr:
        raise ValueError(f'readelf failed: {result.stderr[:400]}')
    out = result.stdout
    needed = re.findall(r'\(NEEDED\)\s+Shared library: \[(.*?)\]', out)
    sections = []
    for match in SECTION.finditer(out):
        index, name, kind, _address, offset, size, _entsize, flags, _link, _info, align = match.groups()
        sections.append({'index': int(index), 'name': name, 'type': kind, 'flags': flags, 'align': int(align)})
    texts = [section for section in sections if section['name'] == '.text']
    if len(texts) > 1:
        raise ValueError('ambiguous ELF .text section')
    text = None
    # Digest of every file-backed section, by name: the legacy template records the same map.
    section_sha256 = {}
    for match in SECTION.finditer(out):
        index, name, _kind, _address, offset, size, _entsize, _flags, _link, _info, _align = match.groups()
        if not name or name in section_sha256:
            continue
        start, length = int(offset, 16), int(size, 16)
        if start + length > len(data):
            raise ValueError(f'truncated ELF section: {name}')
        section_sha256[name] = sha256(data[start:start + length])
        if name == '.text':
            text = section_sha256[name]
    exported = set()
    for match in DYNSYM.finditer(out):
        _value, _size, _type, bind, _vis, ndx, rest = match.groups()
        if bind == 'GLOBAL' and ndx != 'UND':
            # Keep the versioned name itself; drop the trailing "(N)" version index readelf appends.
            exported.add(re.sub(r'\s+\(\d+\)$', '', rest.strip()))
    dynamic = {}
    for tag, key, pattern in (('SONAME', 'soname', r'\(SONAME\)\s+Library soname: \[(.*?)\]'),
                              ('RUNPATH', 'runpath', r'\(RUNPATH\)\s+Library runpath: \[(.*?)\]'),
                              ('RPATH', 'rpath', r'\(RPATH\)\s+Library rpath: \[(.*?)\]')):
        found = re.findall(pattern, out)
        if found:
            dynamic[key] = found[0] if key == 'soname' else found
    return {'needed': needed, 'text_sha256': text, 'sections': sections, 'exported': sorted(exported),
            'section_sha256': section_sha256, **dynamic}


def section_span(data, wanted):
    """File offset and size of the ELF section named `wanted`, read from the section headers the way
    the legacy restorer script reads them. None when the image is not a little-endian ELF64 file or
    has no such section; two sections of that name are an error."""
    if len(data) < 64 or data[:4] != b'\x7fELF' or data[4:6] != b'\x02\x01':
        return None
    try:
        shoff = struct.unpack_from('<Q', data, 40)[0]
        entsize, count, str_index = struct.unpack_from('<HHH', data, 58)
        headers = [struct.unpack_from('<IIQQQQIIQQ', data, shoff + index * entsize) for index in range(count)]
        strings = headers[str_index]
        names = data[strings[4]:strings[4] + strings[5]]
        spans = []
        for header in headers:
            end = names.find(b'\0', header[0])
            if names[header[0]:end if end >= 0 else len(names)] == wanted.encode('ascii'):
                spans.append((int(header[4]), int(header[5])))
    except (IndexError, struct.error):
        return None
    if len(spans) > 1:
        raise ValueError(f'ambiguous ELF {wanted} section')
    return spans[0] if spans else None


PT_GNU_RELRO = 0x6474e552


def _signature_neutral(data, relro_align):
    """SHA-256 of the whole member with the .codesign section zeroed and, when relro_align is set,
    the p_align field of every PT_GNU_RELRO program header zeroed as well. None without .codesign."""
    span = section_span(data, '.codesign')
    if span is None:
        return None
    offset, size = span
    if offset + size > len(data):
        raise ValueError('truncated ELF section: .codesign')
    neutral = bytearray(data)
    neutral[offset:offset + size] = bytes(size)
    if relro_align:
        if len(data) >= 64 and data[:4] == b'\x7fELF' and data[4:6] == b'\x02\x01':
            phoff = struct.unpack_from('<Q', data, 32)[0]
            phentsize, phnum = struct.unpack_from('<HH', data, 54)
            for index in range(phnum):
                start = phoff + index * phentsize
                if struct.unpack_from('<I', data, start)[0] == PT_GNU_RELRO:
                    # Elf64_Phdr: p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align.
                    neutral[start + 48:start + 56] = bytes(8)
    return sha256(neutral)


def codesign_neutral(data):
    """The legacy template's signature-neutral digest: SHA-256 of the whole ELF member with its
    .codesign section bytes zeroed. None when there is no .codesign section to zero."""
    return _signature_neutral(data, relro_align=False)


def sign_neutral(data):
    """Equal for the unsigned and the signed file of one build: like codesign_neutral(), and the
    PT_GNU_RELRO p_align the signing tool rewrites from 1 to 8 is zeroed too."""
    return _signature_neutral(data, relro_align=True)


def members(data):
    entries = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            name = info.filename
            mode = info.external_attr >> 16
            if (name != info.orig_filename or re.search(r'[\\:\x00-\x1f\x7f]', name)
                    or any(part in ('', '.', '..') for part in name.removesuffix('/').split('/'))
                    or stat.S_IFMT(mode) not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)):
                raise ValueError(f'unsafe member: {name!r}')
            if name in entries:
                raise ValueError(f'duplicate member: {name!r}')
            total += info.file_size
            if total > 512 << 20 or info.file_size > 128 << 20 or len(entries) >= 50000:
                raise ValueError('wheel member limits exceeded')
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError(f'unsupported compression: {name!r}')
            content = archive.read(info)
            if len(content) != info.file_size:
                raise ValueError(f'truncated member: {name!r}')
            entry = {'sha256': sha256(content), 'mode': f'{stat.S_IMODE(mode):04o}', 'size': len(content),
                     'external_attr': info.external_attr, 'timestamp': list(info.date_time),
                     'compression': info.compress_type}
            if content.startswith(b'\x7fELF'):
                try:
                    details = elf_details(content)
                except ValueError as exc:
                    raise ValueError(f'{name}: {exc}') from exc
                entry.update(details)
                # The same field the legacy template records: the digest of the .codesign section.
                if '.codesign' in details['section_sha256']:
                    entry['codesign_sha256'] = details['section_sha256']['.codesign']
                # Its signature-neutral digest of the whole member: null, and a note saying so, when
                # the member has no .codesign section to zero.
                try:
                    entry['codesign_neutral_sha256'] = codesign_neutral(content)
                    # The same with the PT_GNU_RELRO p_align the signer rewrites zeroed as well: the
                    # digest that holds between the unsigned and the signed file of one build.
                    entry['sign_neutral_sha256'] = sign_neutral(content)
                except ValueError as exc:
                    raise ValueError(f'{name}: {exc}') from exc
                if entry['codesign_neutral_sha256'] is None:
                    entry['codesign_neutral_note'] = 'no .codesign section'
                    entry['sign_neutral_note'] = 'no .codesign section'
                opcodes = text_opcodes(content)
                if opcodes is not None:
                    entry['text_opcodes'] = len(opcodes)
                    entry['text_opcodes_sha256'] = sha256('\n'.join(opcodes).encode())
            entries[name] = entry
    if sum(name.endswith('.dist-info/RECORD') for name in entries) != 1:
        raise ValueError('expected one .dist-info/RECORD')
    return entries


def changes_between(left, right, partial=False):
    """Field changes per common member; partial keeps only the fields the baseline records.

    A partial baseline such as the legacy template records a subset of some mappings (only the
    section digests it happened to list). Those are compared key by key, so a section the
    baseline never recorded cannot show up as a change.
    """
    changes = {}
    for name in sorted(left.keys() & right.keys()):
        keys = left[name].keys() if partial else left[name].keys() | right[name].keys()
        fields = {}
        for key in sorted(keys):
            old, new = left[name].get(key), right[name].get(key)
            if partial and isinstance(old, dict) and isinstance(new, dict):
                old, new = old, {k: new.get(k) for k in old}
            if old != new:
                fields[key] = {'old': old, 'new': new}
        if fields:
            changes[name] = fields
    return changes


def verdict(left, right, after, identical, expected, old_hash, partial=False, **extra):
    return {'status': 'byte_identical' if identical else 'different', 'byte_identical': identical,
            'expected_old_sha256': expected, 'old_sha256': old_hash, 'new_sha256': sha256(after),
            'old_members': left, 'new_members': right, 'order_changed': list(left) != list(right),
            'removed': sorted(left.keys() - right.keys()), 'added': sorted(right.keys() - left.keys()),
            'changed': changes_between(left, right, partial), **extra}


def check_expected(expected):
    if expected is not None and not re.fullmatch(r'[0-9a-fA-F]{64}', expected):
        raise ValueError('expected-old-sha256 must be 64 hexadecimal digits')


# Same rules as ohos-pypi-port/builders/common/reproducible.py: the first ZIP timestamp, one
# member order, stored entries, create_system 3 and fixed modes. RECORD is rebuilt from content.


def normalized_order(files, record):
    """Keep .dist-info last, with RECORD itself after every payload it describes."""
    prefix = record.rsplit('/', 1)[0] + '/'
    return sorted(files.keys() - {record}, key=lambda name: (name.startswith(prefix), name))


def record_field(data):
    """One RECORD column pair: the hash column and the size column, as reproducible.py writes them."""
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=')
    return f'sha256={digest.decode("ascii")}', str(len(data))


def normalize(data):
    """The in-memory view a reproducible rebuild would have; the input bytes are never rewritten.

    A member's logical content is its decompressed bytes. Container facts (order, timestamps,
    modes, compression, comments, extra fields) are discarded here and reported separately.
    """
    files, executable, record = {}, set(), None
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename
            content = archive.read(info)
            files[name] = content
            if (info.external_attr >> 16) & 0o111:
                executable.add(name)
            if name.endswith('.dist-info/RECORD'):
                if record is not None:
                    raise ValueError('expected one .dist-info/RECORD')
                record = name
    if record is None:
        raise ValueError('expected one .dist-info/RECORD')
    order = normalized_order(files, record)
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, lineterminator='\n')
    for name in order:
        writer.writerow((name, *record_field(files[name])))
    writer.writerow((record, '', ''))
    files[record] = buffer.getvalue().encode('utf-8')
    return {'files': files, 'order': [*order, record], 'executable': sorted(executable), 'record': record}


def layer(status, **fields):
    return {'status': status, **fields}


def compare_layers(before, after, left, right):
    """Per-layer verdicts on the two normalized views; container and RECORD are judged on their own."""
    old, new = normalize(before), normalize(after)
    common = sorted(old['files'].keys() & new['files'].keys())
    removed = sorted(old['files'].keys() - new['files'].keys())
    added = sorted(new['files'].keys() - old['files'].keys())
    record = old['record'] if old['record'] == new['record'] else None
    content_diff = [name for name in common if old['files'][name] != new['files'][name]]
    # A RECORD difference explained by payload or member-set changes is reported under record.
    payload_diff = [name for name in content_diff if name != record]
    same_set = not removed and not added

    layers = {}
    layers['container'] = layer(
        'same' if old['order'] == new['order'] and old['executable'] == new['executable'] and same_set else 'different',
        order_equal=old['order'] == new['order'], executable_equal=old['executable'] == new['executable'],
        same_member_set=same_set,
        note='member order, executable bits and member set after normalization; timestamps, modes, '
             'compression, extra fields and comments are discarded by the normalized view')
    layers['record'] = layer(
        'same' if record is not None and old['files'][record] == new['files'][record] else 'different',
        rebuilt_from_content=True, differs_because=sorted(set(payload_diff) | set(removed) | set(added)),
        note='RECORD is rebuilt from content; a difference here follows a payload or member-set change')
    layers['metadata'] = metadata_layer(old['files'], new['files'], record)
    layers['elf'] = elf_layer(left, right)
    layers['signature'] = signature_layer(old['files'], new['files'], common)
    summary = {
        'normalized_equal': not payload_diff and same_set and layers['container']['status'] == 'same',
        'member_content_equal': not payload_diff and same_set,
        'content_differences': payload_diff, 'removed': removed, 'added': added,
        'record_only_differences': [name for name in content_diff if name == record],
        # Only timestamps, modes other than the executable bit, compression, extra fields and
        # comments: a changed executable bit is a functional change and keeps this False.
        'container_only_differences': (before != after and not payload_diff and same_set
                                       and old['executable'] == new['executable']),
    }
    return layers, summary


def metadata_layer(old, new, record):
    """WHEEL and METADATA: compare the header lines, ignoring trailing blank lines."""
    root = record.rsplit('/', 1)[0]
    result = {}
    for key in ('WHEEL', 'METADATA'):
        name = f'{root}/{key}'
        if name not in old or name not in new:
            result[key] = layer('not_applicable', note=f'{key} missing on one side')
            continue
        a = [line.rstrip() for line in old[name].decode('utf-8', 'replace').splitlines() if line.strip()]
        b = [line.rstrip() for line in new[name].decode('utf-8', 'replace').splitlines() if line.strip()]
        diff = [{'old': x, 'new': y} for x, y in zip(a, b) if x != y]
        if len(a) != len(b):
            diff.append({'old': f'{len(a)} lines', 'new': f'{len(b)} lines'})
        result[key] = layer('different' if diff else 'same', differences=diff)
    return result


def elf_layer(left, right):
    """Every ELF member on both sides, compared on the fields both sides record."""
    result = {}
    for name in sorted(n for n in left.keys() | right.keys() if 'text_sha256' in left.get(n, {}) or 'text_sha256' in right.get(n, {})):
        a, b = left.get(name, {}), right.get(name, {})
        if not a or not b:
            result[name] = layer('different', note='ELF member present on one side only')
            continue
        fields = {}
        for key in ('text_sha256', 'exported', 'needed', 'runpath', 'rpath', 'soname', 'sections'):
            if key in a and key in b:
                fields[key] = 'same' if a[key] == b[key] else 'different'
            else:
                fields[key] = 'not_applicable'
        status = 'different' if any(value == 'different' for value in fields.values()) else 'same'
        result[name] = layer(status, fields=fields,
                             exported_only_old=sorted(set(a.get('exported', [])) - set(b.get('exported', []))),
                             exported_only_new=sorted(set(b.get('exported', [])) - set(a.get('exported', []))),
                             pyinit_only_old=sorted(n for n in a.get('exported', []) if n.startswith('PyInit_')
                                                    and n not in b.get('exported', [])),
                             pyinit_only_new=sorted(n for n in b.get('exported', []) if n.startswith('PyInit_')
                                                    and n not in a.get('exported', [])))
    return result


def signature_layer(old, new, common):
    """.codesign sections: compared by presence and digest, never interpreted."""
    def digest(files):
        found = {}
        for name in common:
            data = files.get(name, b'')
            if not data.startswith(b'\x7fELF'):
                continue
            try:
                details = elf_details(data)
            except ValueError:
                continue
            for section in details['sections']:
                if section['name'] == '.codesign':
                    found[name] = section
        return found
    a, b = digest(old), digest(new)
    if not a and not b:
        return layer('not_applicable', note='no .codesign section on either side')
    changed = [name for name in sorted(a.keys() & b.keys()) if a[name] != b[name]]
    status = 'same' if not changed and a.keys() == b.keys() else 'different'
    return layer(status, members=sorted(a.keys() | b.keys()), only_old=sorted(a.keys() - b.keys()),
                 only_new=sorted(b.keys() - a.keys()), changed=changed,
                 note='section presence, flags and alignment only; signature bytes are not verified')


def compare(old, new, expected, normalized=False):
    check_expected(expected)
    before = snapshot(old)
    old_hash = sha256(before)
    if expected and old_hash != expected.lower():
        raise BaselineMismatch(status='baseline_mismatch', error='old wheel SHA256 does not match the baseline',
                               expected_old_sha256=expected.lower(), old_sha256=old_hash)
    after = snapshot(new)
    left, right = members(before), members(after)
    extra = {}
    if normalized:
        extra['layers'], extra['normalization'] = compare_layers(before, after, left, right)
    return verdict(left, right, after, before == after, expected, old_hash, **extra)


def strict_decoder(what):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'{what}: duplicate JSON key {key!r}')
            result[key] = value
        return result

    def constant(name):
        raise ValueError(f'{what}: invalid JSON constant {name}')

    return json.JSONDecoder(object_pairs_hook=unique, parse_constant=constant)


def objects(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from objects(value)
    elif isinstance(node, list):
        for item in node:
            yield from objects(item)


def template_object(window, first_line):
    """The unique JSON object holding member_order whose opening brace lies in the pinned lines."""
    decoder = strict_decoder('legacy template')
    roots, position, spans = [], 0, []
    while (brace := window.find('{', position)) != -1:
        try:
            document, end = decoder.raw_decode(window, brace)
        except json.JSONDecodeError:
            # Not JSON text (for example a shell parameter expansion); duplicate keys still fail above.
            position = brace + 1
            continue
        found = [node for node in objects(document) if 'member_order' in node]
        if found:
            roots.extend(found)
            spans.append((first_line + window.count('\n', 0, brace), first_line + window.count('\n', 0, end - 1)))
            position = end
        else:
            position = brace + 1
    if len(roots) != 1:
        raise ValueError(f'expected one wheel template object in the pinned lines, found {len(roots)}')
    return roots[0], spans[0]


def legacy_members(text, first_line, last_line):
    """Template records in the same shape as members(), limited to what the template records.

    The real template (wheel-archive-template/v1) lists members as objects inside member_order;
    each carries its own sha256 and, for ELF members, elf_needed, elf_rpath, elf_rpath_tag,
    elf_section_sha256 (every named section, not only .text) and the codesign digests.
    """
    root, span = template_object('\n'.join(text.split('\n')[first_line - 1:last_line]), first_line)
    order = root['member_order']
    if not isinstance(order, list) or not order:
        raise ValueError('legacy template member_order must be a nonempty list')
    names = []
    for item in order:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not item['name']:
            raise ValueError('legacy template member_order must list member objects with a name')
        names.append(item['name'])
    if len(set(names)) != len(names):
        raise ValueError('legacy template member_order lists duplicate member names')
    if root.get('record_name') is not None and root['record_name'] not in names:
        raise ValueError('legacy template record_name is not among its members')
    left = {}
    for record in order:
        name = record['name']
        if not isinstance(record.get('sha256'), str) or not HEX.fullmatch(record['sha256']):
            raise ValueError(f'legacy template sha256 for {name!r} is not a SHA-256 digest')
        entry = {'sha256': record['sha256']}
        if 'date_time' in record:
            if not (isinstance(record['date_time'], list) and len(record['date_time']) == 6
                    and all(type(value) is int for value in record['date_time'])):
                raise ValueError(f'legacy template date_time for {name!r} is not a 6-tuple')
            entry['timestamp'] = list(record['date_time'])
        if 'external_attr' in record:
            if type(record['external_attr']) is not int:
                raise ValueError(f'legacy template external_attr for {name!r} is not an integer')
            entry['external_attr'] = record['external_attr']
            entry['mode'] = f'{stat.S_IMODE(record["external_attr"] >> 16):04o}'
        if 'compress_type' in record:
            if type(record['compress_type']) is not int:
                raise ValueError(f'legacy template compress_type for {name!r} is not an integer')
            entry['compression'] = record['compress_type']
        if 'elf_needed' in record:
            if not isinstance(record['elf_needed'], list) or not all(isinstance(item, str) and item
                                                                     for item in record['elf_needed']):
                raise ValueError(f'legacy template elf_needed for {name!r} is not a list of names')
            entry['needed'] = record['elf_needed']
        if record.get('elf_rpath') is not None:
            if not isinstance(record['elf_rpath'], str):
                raise ValueError(f'legacy template elf_rpath for {name!r} is not a string')
            tag = record.get('elf_rpath_tag')
            if tag not in ('RUNPATH', 'RPATH'):
                raise ValueError(f'legacy template elf_rpath_tag for {name!r} must be RUNPATH or RPATH')
            entry['runpath' if tag == 'RUNPATH' else 'rpath'] = [record['elf_rpath']]
        if 'elf_section_sha256' in record:
            sections = record['elf_section_sha256']
            if not isinstance(sections, dict) or not all(isinstance(value, str) and HEX.fullmatch(value)
                                                         for value in sections.values()):
                raise ValueError(f'legacy template elf_section_sha256 for {name!r} is not a digest map')
            entry['section_sha256'] = dict(sections)
            if '.text' in sections:
                entry['text_sha256'] = sections['.text']
        if 'codesign_sha256' in record:
            if not isinstance(record['codesign_sha256'], str) or not HEX.fullmatch(record['codesign_sha256']):
                raise ValueError(f'legacy template codesign_sha256 for {name!r} is not a SHA-256 digest')
            entry['codesign_sha256'] = record['codesign_sha256']
        # The template's signature-neutral digest: what remains after the signature is set aside.
        if record.get('codesign_neutral_sha256') is not None:
            if not isinstance(record['codesign_neutral_sha256'], str) or not HEX.fullmatch(record['codesign_neutral_sha256']):
                raise ValueError(f'legacy template codesign_neutral_sha256 for {name!r} is not a SHA-256 digest')
            entry['codesign_neutral_sha256'] = record['codesign_neutral_sha256']
        left[name] = entry
    return left, span


def assignment(text, key):
    """Values of standalone literal assignments; text inside heredocs is not an assignment."""
    values = set()
    pattern = rf"""^{key}=(?:'([^']*)'|"([^"]*)"|([^\s'\"#]*))\r?$"""
    for match in re.finditer(pattern, text, re.MULTILINE):
        values.add(next(group for group in match.groups() if group is not None))
    return values


def text_sequence_report(left, right, reference):
    """Compare the normalized .text instruction sequence of every extension on both sides.

    The template has no .text bytes, so the old side comes from `reference`: a wheel whose .text
    digest equals the template's for that member, checked here before anything is disassembled.
    """
    report = {}
    for name, entry in left.items():
        if 'text_sha256' not in entry or name not in right:
            continue
        new = right[name]
        if reference is None or name not in reference:
            report[name] = {'status': 'different', 'reason': 'no reference wheel with the template .text digest'}
            continue
        old = reference[name]
        if old.get('text_sha256') != entry['text_sha256']:
            report[name] = {'status': 'different',
                            'reason': 'reference wheel .text digest does not match the template',
                            'reference_text_sha256': old.get('text_sha256'), 'template_text_sha256': entry['text_sha256']}
            continue
        if 'text_opcodes_sha256' not in old or 'text_opcodes_sha256' not in new:
            report[name] = {'status': 'different', 'reason': 'disassembler unavailable'}
            continue
        same = old['text_opcodes_sha256'] == new['text_opcodes_sha256']
        report[name] = {'status': 'same' if same else 'different',
                        'old_instructions': old['text_opcodes'], 'new_instructions': new['text_opcodes'],
                        'old_opcodes_sha256': old['text_opcodes_sha256'], 'new_opcodes_sha256': new['text_opcodes_sha256'],
                        'note': 'opcodes with immediates and branch targets replaced by placeholders; '
                                'same means the instruction sequence is identical up to addresses'}
    return report


def compare_template(package, script, new, expected, reference=None):
    """The pinned legacy script supplies the baseline; nothing from it runs or gets extracted to disk."""
    check_expected(expected)
    raw = snapshot(FIXTURE)
    if sha256(raw) != FIXTURE_SHA256:
        raise ValueError('historical fixture digest mismatch')
    fixture = strict_decoder('historical fixture').decode(raw.decode('utf-8'))
    if not isinstance(fixture, dict) or not isinstance(fixture.get(package), dict):
        raise ValueError(f'no pinned legacy script for package: {package!r}')
    pin = fixture[package]
    data = snapshot(script)
    script_hash = sha256(data)
    if script_hash != pin.get('build_sh_sha256'):
        raise BaselineMismatch(status='baseline_mismatch',
                               error='legacy script SHA256 does not match the pinned build_sh_sha256',
                               expected_script_sha256=pin.get('build_sh_sha256'), script_sha256=script_hash)
    try:
        text = data.decode('utf-8')
        first, last = pin['template_lines']
        if not (isinstance(first, int) and isinstance(last, int) and 1 <= first <= last):
            raise ValueError('invalid template_lines in the fixture')
        left, span = legacy_members(text, first, last)
        if sorted(left) != sorted(pin['members']):
            raise ValueError('legacy template member_order disagrees with the fixture')
        elves = sorted(name for name, entry in left.items() if 'needed' in entry or 'text_sha256' in entry)
        if elves != sorted(pin['elf_members']):
            raise ValueError('legacy template ELF members disagree with the fixture')
        digests = assignment(text, 'EXPECTED_WHEEL_SHA256')
        if len(digests) != 1 or not HEX.fullmatch(next(iter(digests))):
            raise ValueError('expected one literal EXPECTED_WHEEL_SHA256 in the legacy script')
        names = assignment(text, 'EXPECTED_WHEEL')
        if len(names) > 1:
            raise ValueError('ambiguous EXPECTED_WHEEL in the legacy script')
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError(f'malformed legacy baseline: {exc!r}') from exc
    baseline = next(iter(digests))
    if expected is not None and expected.lower() != baseline:
        raise ValueError('--expected-old-sha256 disagrees with EXPECTED_WHEEL_SHA256 in the legacy script')
    if names and new.name != next(iter(names)):
        raise ValueError(f'legacy script expects wheel {next(iter(names))!r}, got {new.name!r}')
    after = snapshot(new)
    right = members(after)
    extra = {}
    if reference is not None:
        # The reference is only a carrier of the legacy .text bytes; its container is irrelevant.
        extra['text_sequence'] = text_sequence_report(left, right, members(snapshot(reference)))
    return verdict(left, right, after, sha256(after) == baseline, baseline, None, partial=True,
                   baseline_kind='legacy_template', package=package, script_sha256=script_hash,
                   template_lines=list(span), **extra)


def display(report):
    if 'error' in report:
        print(report['error'], file=sys.stderr)
        for key in ('expected_old_sha256', 'old_sha256', 'expected_script_sha256', 'script_sha256'):
            if report.get(key):
                print(f'{key}: {report[key]}', file=sys.stderr)
        return
    legacy = report.get('baseline_kind') == 'legacy_template'
    print('字节一致' if report['byte_identical'] else '字节不同')
    print('仅比较所给文件，不代表真机验证。')
    if legacy:
        print(f"基准: 旧脚本内嵌模板 {report['package']}，只覆盖模板记录的字段")
        print('期望整包 SHA256:', report['expected_old_sha256'])
    else:
        print('OLD SHA256:', report['old_sha256'])
    print('NEW SHA256:', report['new_sha256'])
    if 'normalization' in report:
        summary = report['normalization']
        print('归一化前整包一致:', '是' if report['byte_identical'] else '否')
        print('归一化后整包一致:', '是' if summary['normalized_equal'] else '否')
        print('逐成员内容一致:', '是' if summary['member_content_equal'] else '否')
        if summary['container_only_differences']:
            print('差异仅来自 ZIP 容器（时间戳、权限、压缩、注释），归一化后完全一致。')
        if summary['record_only_differences']:
            print('RECORD 差异仅由内容变化引起:', summary['record_only_differences'])
        for name, fields in report['layers'].items():
            print(f'层 {name}: {fields["status"] if "status" in fields else "(见 JSON)"}')
    if report['order_changed']:
        print('ZIP member sequence differs')
    for key in ('removed', 'added'):
        for name in report[key]:
            print(f'{key}: {name!r}')
    for name, fields in report['changed'].items():
        for key, values in fields.items():
            print(f"{name!r} {key}: {values['old']!r} -> {values['new']!r}")
            if key == 'codesign_neutral_sha256' and values['new'] is None:
                print('  （新件 ELF 没有 .codesign 节，去签名摘要记为 null）')
    if not report['byte_identical'] and not (report['changed'] or report['order_changed']
                                              or report['removed'] or report['added']):
        if legacy:
            print('模板记录的字段全部相同，但整包摘要不同；模板不含时间戳、权限和压缩参数，无法再细分。')
        else:
            print('Archive bytes differ; inspect ZIP headers, ordering, compression and comments.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('old', type=Path)
    parser.add_argument('new', type=Path)
    parser.add_argument('--expected-old-sha256', metavar='HEX')
    parser.add_argument('--template', metavar='PACKAGE',
                        help='OLD is the pinned legacy build/build.sh of PACKAGE; its embedded wheel template is the baseline')
    parser.add_argument('--reference-wheel', type=Path, metavar='WHEEL',
                        help='with --template: a wheel carrying the legacy .text bytes (its .text digest must '
                             'equal the template value) so the normalized instruction sequence can be compared')
    parser.add_argument('--normalized', action='store_true',
                        help='also normalize both wheels in memory (never written) and report per-layer verdicts: '
                             'container, record, metadata, elf, signature')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        if args.template and args.normalized:
            raise ValueError('--normalized needs both wheels as files and cannot follow --template')
        if args.template:
            report = compare_template(args.template, args.old, args.new, args.expected_old_sha256,
                                      args.reference_wheel)
        else:
            if args.reference_wheel:
                raise ValueError('--reference-wheel is only used with --template')
            report = compare(args.old, args.new, args.expected_old_sha256, args.normalized)
    except BaselineMismatch as exc:
        report = exc.fields
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error, subprocess.SubprocessError) as exc:
        report = {'status': 'error', 'error': str(exc)}
    report.update(old=str(args.old), new=str(args.new))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        display(report)
    return {'byte_identical': 0, 'different': 1}.get(report['status'], 2)


if __name__ == '__main__':
    sys.exit(main())

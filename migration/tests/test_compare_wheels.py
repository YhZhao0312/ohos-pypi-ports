"""Offline CLI tests for the strict wheel comparator."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile


CLI = Path(__file__).resolve().parents[1] / 'tools/compare_wheels.py'
RECORD = 'demo-1.dist-info/RECORD'
AIOCSV_SCRIPT_SHA256 = '168b6899b3b1aed5ae814809440b2f519afc10d294ab3054db15e7bd332898d6'
# Host tools and x86_64 ELF samples the ELF cases read; a host without them skips those cases.
READELF = shutil.which('readelf')
LIBZ = Path('/usr/lib/x86_64-linux-gnu/libz.so.1')
# The ELF cases read x86_64 host binaries through readelf, so every case is skipped off the
# Linux x86_64 build host; on that host a missing tool skips only the cases needing it.
LINUX_X86_64 = platform.system() == 'Linux' and platform.machine() == 'x86_64'
# The round-2 device gate: one build's unsigned (dist/) and signed (dist-signed/) wheels.
DEVICE_ROUND2 = Path(__file__).resolve().parents[2] / 'out/hishell-acceptance/accept-14e2eb/gate/aiocsv/round-1'
AIOCSV_WHEEL = 'aiocsv-1.4.1-cp312-cp312-ohos_aarch64.whl'
AIOCSV_ELF = 'aiocsv/_parser.cpython-312-aarch64-linux-ohos.so'


def need_readelf(test):
    """The comparator reads ELF facts through readelf; without it those cases skip instead of failing."""
    if READELF is None:
        test.skipTest('需要 readelf')


def wheel(path, content=b'data', mode=0o644, record=b'original', name='demo/module', comment=b''):
    with zipfile.ZipFile(path, 'w') as z:
        member = zipfile.ZipInfo(name)
        member.external_attr = (stat.S_IFREG | mode) << 16
        z.writestr(member, content)
        z.writestr(zipfile.ZipInfo(RECORD), record)
        z.comment = comment
    return hashlib.sha256(path.read_bytes()).hexdigest()


def signed_elf(signature=b'signature bytes!', with_codesign=True):
    """A minimal little-endian ELF64 image: .text, optionally .codesign, and the section name table.

    Just enough section headers for readelf and for the legacy section-span rule; nothing here is
    meant to be loaded or executed.
    """
    sections = [(b'.text', b'\xc0\x03\x5f\xd6' * 4)]
    if with_codesign:
        sections.append((b'.codesign', signature))
    shstrtab = b'\0' + b'\0'.join(name for name, _ in sections) + b'\0.shstrtab\0'
    sections.append((b'.shstrtab', shstrtab))
    header = bytearray(64)
    header[:16] = b'\x7fELF\x02\x01\x01' + b'\0' * 9
    # e_type REL, e_machine AArch64, no program headers, 64-byte section headers, name table last.
    struct.pack_into('<HHIQQQIHHHHHH', header, 16, 1, 183, 1, 0, 0, 0, 0, 64, 56, 0, 64,
                     len(sections) + 1, len(sections))
    image = bytearray(header)
    offsets = []
    for _, data in sections:
        offsets.append(len(image))
        image += data
    while len(image) % 8:
        image += b'\0'
    shoff = len(image)
    image += bytes(64)  # the null section
    for (name, data), offset in zip(sections, offsets):
        image += struct.pack('<IIQQQQIIQQ', shstrtab.index(name), 3 if name == b'.shstrtab' else 1, 0, 0,
                             offset, len(data), 0, 0, 1, 0)
    struct.pack_into('<Q', image, 40, shoff)
    return bytes(image)


def signed_elf_with_relro(signature, align, with_codesign=True):
    """signed_elf() as a shared object (ET_DYN) with one PT_GNU_RELRO program header, p_align `align`.

    This is the shape the device signer leaves behind: besides .codesign it rewrites that field
    from 1 to 8, so two images differing only in `align` stand for one build before and after signing.
    The program header follows the ELF header and every later offset moves down by its size.
    """
    image = bytearray(signed_elf(signature, with_codesign))
    phoff, phsize = 64, 56
    struct.pack_into('<HHI', image, 16, 3, 183, 1)  # e_type ET_DYN: readelf lists sections for it
    shoff = struct.unpack_from('<Q', image, 40)[0]
    # Section contents and the section header table all move down; each section's file offset too.
    entsize, count = struct.unpack_from('<HH', image, 58)
    moved = bytearray(image[:phoff])
    moved += bytes(phsize)
    moved += image[phoff:]
    for index in range(1, count):
        pos = shoff + phsize + index * entsize
        offset = struct.unpack_from('<Q', moved, pos + 24)[0]
        struct.pack_into('<Q', moved, pos + 24, offset + phsize if offset >= phoff else offset)
    # Elf64_Phdr: p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align.
    moved[phoff:phoff + phsize] = struct.pack('<IIQQQQQQ', 0x6474e552, 4, 0, 0, 0, 0, 0, align)
    struct.pack_into('<QQ', moved, 32, phoff, shoff + phsize)
    # e_phentsize, e_phnum, e_shentsize (unchanged at 64), e_shnum, e_shstrndx.
    struct.pack_into('<HHHHH', moved, 54, phsize, 1, 64, count, struct.unpack_from('<H', image, 62)[0])
    return bytes(moved)


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class CompareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / 'old.whl'
        self.new = self.root / 'new.whl'
        self.digest = wheel(self.old)

    def compare(self, code, expected=None):
        args = [sys.executable, '-I', CLI, self.old, self.new, '--json']
        if expected is not None:
            args.extend(['--expected-old-sha256', expected])
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout[:500])
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout)

    def test_equal_is_only_byte_identity(self):
        payload = b'open("executed", "w").close()'
        digest = wheel(self.old, payload, name='demo/__init__.py')
        wheel(self.new, payload, name='demo/__init__.py')
        report = self.compare(0, digest.upper())
        self.assertEqual(report['status'], 'byte_identical')
        self.assertEqual(report['changed'], {})
        self.assertFalse((self.root / 'executed').exists())

    def test_bad_baseline_even_for_identical_wheels(self):
        wheel(self.new)
        result = self.compare(2, '0' * 64)
        self.assertEqual(result['status'], 'baseline_mismatch')
        self.assertEqual(result['old_sha256'], self.digest)
        self.assertNotIn('new_members', result)
        self.assertEqual(self.compare(2, 'bad')['status'], 'error')

    def test_member_permissions_content_and_record(self):
        wheel(self.new, b'diff', 0o755, b'changed')
        changes = self.compare(1, self.digest)['changed']
        self.assertEqual(changes['demo/module']['mode'], {'old': '0644', 'new': '0755'})
        self.assertIn('sha256', changes['demo/module'])
        self.assertIn('sha256', changes[RECORD])

    def test_renamed_and_reordered_members(self):
        wheel(self.new, name='demo/renamed')
        report = self.compare(1)
        self.assertEqual(report['added'], ['demo/renamed'])
        self.assertEqual(report['removed'], ['demo/module'])
        with zipfile.ZipFile(self.old) as old, zipfile.ZipFile(self.new, 'w') as new:
            for info in reversed(old.infolist()):
                new.writestr(info, old.read(info))
        report = self.compare(1)
        self.assertTrue(report['order_changed'])
        self.assertFalse(report['changed'])

    def test_container_only_difference_is_not_equal(self):
        wheel(self.new, comment=b'changed')
        report = self.compare(1)
        self.assertFalse(report['byte_identical'])
        self.assertFalse(report['changed'])

    def test_unsafe_duplicate_and_invalid_inputs(self):
        for name in ('../outside', '/absolute', 'x\\y', 'a//b', 'a/./b'):
            with self.subTest(name=name):
                wheel(self.new, name=name)
                self.assertIn('unsafe', self.compare(2)['error'])
        with zipfile.ZipFile(self.new, 'w') as z, warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            z.writestr(RECORD, b'a')
            z.writestr(RECORD, b'b')
        self.assertIn('duplicate', self.compare(2)['error'])
        with zipfile.ZipFile(self.new, 'w') as z:
            link = zipfile.ZipInfo('link')
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(link, b'target')
        self.assertIn('unsafe', self.compare(2)['error'])
        self.new.write_bytes(b'not a zip')
        self.assertEqual(self.compare(2)['status'], 'error')
        self.new.unlink()
        self.assertEqual(self.compare(2)['status'], 'error')

    def test_bad_elf_not_silently_ignored(self):
        need_readelf(self)
        wheel(self.new, b'\x7fELFbroken')
        self.assertIn('demo/module', self.compare(2)['error'])

    def test_suffixless_elf_needed_and_text(self):
        need_readelf(self)
        # Change a private byte array only. Neither wheel member is ever executed.
        binary = Path('/usr/bin/true')
        raw = binary.read_bytes()
        headers = subprocess.check_output([READELF,'-SW', binary], text=True,
                                          env={'LC_ALL': 'C'})
        section = re.search(r'\.text\s+PROGBITS\s+\w+\s+(\w+)\s+(\w+)', headers)
        start, length = (int(field, 16) for field in section.groups())
        changed = bytearray(raw.replace(b'libc.so.6\0', b'libx.so.6\0'))
        changed[start] ^= 1
        wheel(self.old, raw)
        wheel(self.new, changed)
        fields = self.compare(1)['changed']['demo/module']
        self.assertIn('libc.so.6', fields['needed']['old'])
        self.assertIn('libx.so.6', fields['needed']['new'])
        self.assertEqual(fields['text_sha256']['old'], hashlib.sha256(raw[start:start + length]).hexdigest())
        self.assertNotEqual(fields['text_sha256']['old'], fields['text_sha256']['new'])

    def test_signature_bytes_are_not_filtered(self):
        need_readelf(self)
        raw = Path('/usr/bin/true').read_bytes()
        wheel(self.old, raw + b'signature A')
        wheel(self.new, raw + b'signature B')
        self.assertEqual(set(self.compare(1)['changed']['demo/module']), {'sha256'})


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class ElfDetailTests(unittest.TestCase):
    """The extended readelf facts: every field is compared, none is filtered."""

    @classmethod
    def setUpClass(cls):
        if READELF is None:
            raise unittest.SkipTest('需要 readelf')
        cls.module = comparator()
        cls.true = Path('/usr/bin/true').read_bytes()
        # Only the multiarch libz path of Debian/Ubuntu hosts is read; its two cases skip elsewhere.
        cls.libz = LIBZ.read_bytes() if LIBZ.is_file() else None

    def test_exported_symbols_are_defined_global_only(self):
        if self.libz is None:
            self.skipTest('需要 x86_64 libz（/usr/lib/x86_64-linux-gnu/libz.so.1）')
        libz = '/usr/lib/x86_64-linux-gnu/libz.so.1'
        details = self.module.elf_details(self.libz)
        self.assertIn('inflateEnd', details['exported'])
        self.assertIn('ZLIB_1.2.0', details['exported'])
        self.assertEqual(details['exported'], sorted(set(details['exported'])))
        # Independently derive the expected set from readelf: GLOBAL bind and a defined section.
        # WEAK definitions and GLOBAL imports (Ndx UND) must not count as exports.
        table = subprocess.check_output([READELF,'-W', '--dyn-syms', libz], text=True, env={'LC_ALL': 'C'})
        expected = set()
        for line in table.splitlines():
            parts = line.split()
            # "Num: Value Size Type Bind Vis Ndx Name..."
            if len(parts) >= 8 and parts[0].rstrip(':').isdigit() and parts[4] == 'GLOBAL' and parts[6] != 'UND':
                expected.add(re.sub(r'\s+\(\d+\)$', '', ' '.join(parts[7:])))
        self.assertEqual(set(details['exported']), expected)
        weak_or_und = {l.split()[7] for l in table.splitlines()
                       if len(l.split()) >= 8 and l.split()[0].rstrip(':').isdigit()
                       and (l.split()[4] == 'WEAK' or l.split()[6] == 'UND')}
        self.assertFalse(weak_or_und & set(details['exported']))

    def test_sections_carry_name_flags_and_alignment(self):
        details = self.module.elf_details(self.true)
        text, = [section for section in details['sections'] if section['name'] == '.text']
        self.assertEqual((text['type'], text['flags']), ('PROGBITS', 'AX'))
        self.assertGreaterEqual(text['align'], 1)
        names = [section['name'] for section in details['sections']]
        self.assertIn('.dynsym', names)
        self.assertIn('.dynamic', names)
        # Section order and count are part of the comparison.
        self.assertEqual(names, sorted(names, key=lambda n: [s['index'] for s in details['sections'] if s['name'] == n][0]))

    def test_dynamic_tags_soname_runpath_and_rpath(self):
        if self.libz is None:
            self.skipTest('需要 x86_64 libz（/usr/lib/x86_64-linux-gnu/libz.so.1）')
        details = self.module.elf_details(self.libz)
        self.assertEqual(details['soname'], 'libz.so.1')
        self.assertNotIn('runpath', details)
        self.assertNotIn('rpath', details)
        self.assertEqual(details['needed'], ['libc.so.6'])
        plain = self.module.elf_details(self.true)
        self.assertNotIn('soname', plain)

    def test_pyinit_entry_is_listed_for_an_extension(self):
        # A real CPython extension exposes PyInit_<name>; it must appear among the exports.
        found = sorted(Path(sys.base_prefix).glob('lib/python3*/lib-dynload/_json*.so'))
        if not found:
            self.skipTest('no CPython _json extension module available on this host')
        exports = self.module.elf_details(found[0].read_bytes())['exported']
        self.assertIn('PyInit_json', exports)


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class TextOpcodeTests(unittest.TestCase):
    """The normalized .text instruction sequence: what is factored out and what is still compared."""

    @classmethod
    def setUpClass(cls):
        cls.module = comparator()
        cls.reference = Path(__file__).resolve().parents[2] / 'out/equivalence/reference/aiocsv'
        cls.device = Path(__file__).resolve().parents[2] / 'out/hishell-acceptance/accept-6d80bb/gate/aiocsv/dist'
        cls.name = 'aiocsv-1.4.1-cp312-cp312-ohos_aarch64.whl'

    def setUp(self):
        if not self.module.OBJDUMP.is_file() or not (self.reference / self.name).is_file() \
                or not (self.device / self.name).is_file():
            self.skipTest('needs the SDK llvm-objdump and the reference and device wheels')

    def text(self, path):
        with zipfile.ZipFile(path) as archive:
            return archive.read([n for n in archive.namelist() if n.endswith('.so')][0])

    def test_zero_offset_and_explicit_offset_are_written_alike(self):
        # llvm-objdump omits "#0" on a memory operand; both forms are the same instruction.
        old = self.module.text_opcodes(self.text(self.reference / self.name))
        new = self.module.text_opcodes(self.text(self.device / self.name))
        self.assertEqual(len(old), len(new))
        self.assertEqual(old, new)

    def test_sequence_keeps_opcodes_and_registers(self):
        sequence = self.module.text_opcodes(self.text(self.device / self.name))
        self.assertGreater(len(sequence), 100)
        self.assertTrue(any('#IMM' in insn for insn in sequence))
        self.assertTrue(any('ADDR' in insn for insn in sequence))
        # A register is never factored out, so two sequences differing in a register stay different.
        index = next(i for i, insn in enumerate(sequence) if re.search(r'\bx\d+\b', insn))
        changed = list(sequence)
        changed[index] = re.sub(r'\bx(\d+)\b', lambda m: f'x{(int(m[1]) + 1) % 31}', changed[index])
        self.assertNotEqual(changed[index], sequence[index])
        self.assertNotEqual(changed, sequence)

    def test_report_requires_a_reference_matching_the_template_digest(self):
        left = {'demo/_x.so': {'text_sha256': 'a' * 64}}
        new = {'demo/_x.so': {'text_sha256': 'b' * 64, 'text_opcodes': 3, 'text_opcodes_sha256': 's'}}
        matched = {'demo/_x.so': {'text_sha256': 'a' * 64, 'text_opcodes': 3, 'text_opcodes_sha256': 's'}}
        self.assertEqual(self.module.text_sequence_report(left, new, matched)['demo/_x.so']['status'], 'same')
        self.assertEqual(self.module.text_sequence_report(left, new, None)['demo/_x.so']['status'], 'different')
        wrong = {'demo/_x.so': dict(matched['demo/_x.so'], text_sha256='c' * 64)}
        report = self.module.text_sequence_report(left, new, wrong)['demo/_x.so']
        self.assertEqual(report['status'], 'different')
        self.assertIn('does not match the template', report['reason'])
        other = {'demo/_x.so': dict(matched['demo/_x.so'], text_opcodes_sha256='t')}
        self.assertEqual(self.module.text_sequence_report(left, new, other)['demo/_x.so']['status'], 'different')


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class NormalizedTests(unittest.TestCase):
    """--normalized: container and RECORD differences are separated from content differences."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / 'old.whl'
        self.new = self.root / 'new.whl'
        self.module = comparator()

    def record_bytes(self, files, record_name):
        """A RECORD with one row per member, hash and size as separate columns like reproducible.py."""
        rows = ''.join(f'{n},{",".join(self.module.record_field(d))}\n' for n, d in files.items() if n != record_name)
        return (rows + f'{record_name},,\n').encode()

    def write(self, path, *, timestamp=(2020, 5, 5, 5, 5, 5), mode=0o644, order=None, compression=zipfile.ZIP_DEFLATED):
        """A valid wheel with WHEEL, METADATA, a payload and a consistent RECORD."""
        files = {'demo/__init__.py': b'x = 1\n', 'demo-1.dist-info/WHEEL': b'Wheel-Version: 1.0\nTag: py3-none-any\n',
                 'demo-1.dist-info/METADATA': b'Name: demo\nVersion: 1\n'}
        record_name = 'demo-1.dist-info/RECORD'
        files[record_name] = self.record_bytes(files, record_name)
        names = order or list(files)
        with zipfile.ZipFile(path, 'w', compression=compression) as z:
            for name in names:
                info = zipfile.ZipInfo(name, timestamp)
                info.external_attr = (stat.S_IFREG | mode) << 16
                z.writestr(info, files[name])
        return files

    def compare(self, *flags):
        args = [sys.executable, '-I', CLI, self.old, self.new, '--json', *flags]
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.stderr, '', result.stdout[:500])
        return result.returncode, json.loads(result.stdout)

    def test_container_only_difference_is_normalized_away(self):
        self.write(self.old)
        # Same content and executable bits, different timestamp, compression and member order.
        # The executable bit is a functional property that normalization keeps, so it is not varied here.
        self.write(self.new, timestamp=(2021, 1, 1, 0, 0, 0), compression=zipfile.ZIP_STORED,
                   order=['demo-1.dist-info/RECORD', 'demo/__init__.py', 'demo-1.dist-info/WHEEL', 'demo-1.dist-info/METADATA'])
        code, report = self.compare('--normalized')
        self.assertEqual(code, 1)
        self.assertFalse(report['byte_identical'])
        summary = report['normalization']
        self.assertTrue(summary['normalized_equal'])
        self.assertTrue(summary['member_content_equal'])
        self.assertTrue(summary['container_only_differences'])
        self.assertEqual(summary['content_differences'], [])
        self.assertEqual(report['layers']['container']['status'], 'same')
        self.assertEqual(report['layers']['record']['status'], 'same')
        self.assertEqual(report['layers']['metadata']['WHEEL']['status'], 'same')
        self.assertEqual(report['layers']['elf'], {})
        self.assertEqual(report['layers']['signature']['status'], 'not_applicable')
        self.assertNotIn('layers', self.compare()[1])

    def test_executable_bit_survives_normalization(self):
        # A payload that became executable is a functional change, not a container difference.
        self.write(self.old)
        self.write(self.new, mode=0o755)
        _, report = self.compare('--normalized')
        self.assertFalse(report['normalization']['normalized_equal'])
        self.assertFalse(report['normalization']['container_only_differences'])
        self.assertEqual(report['layers']['container']['status'], 'different')
        self.assertFalse(report['layers']['container']['executable_equal'])

    def test_payload_change_is_not_hidden_by_normalization(self):
        self.write(self.old)
        self.write(self.new)
        with zipfile.ZipFile(self.new) as z:
            files = {i.filename: z.read(i) for i in z.infolist()}
        files['demo/__init__.py'] = b'x = 2\n'
        record_name = 'demo-1.dist-info/RECORD'
        files[record_name] = self.record_bytes(files, record_name)
        with zipfile.ZipFile(self.new, 'w') as z:
            for n, d in files.items():
                z.writestr(n, d)
        code, report = self.compare('--normalized')
        self.assertEqual(code, 1)
        summary = report['normalization']
        self.assertFalse(summary['normalized_equal'])
        self.assertFalse(summary['member_content_equal'])
        self.assertEqual(summary['content_differences'], ['demo/__init__.py'])
        self.assertFalse(summary['container_only_differences'])
        self.assertEqual(report['layers']['record']['status'], 'different')
        self.assertIn('demo/__init__.py', report['layers']['record']['differs_because'])

    def test_metadata_and_member_set_differences(self):
        self.write(self.old)
        self.write(self.new)
        with zipfile.ZipFile(self.new) as z:
            files = {i.filename: z.read(i) for i in z.infolist()}
        files['demo-1.dist-info/METADATA'] = b'Name: demo\nVersion: 2\n'
        files['demo/extra.py'] = b''
        record_name = 'demo-1.dist-info/RECORD'
        files[record_name] = self.record_bytes(files, record_name)
        with zipfile.ZipFile(self.new, 'w') as z:
            for n, d in files.items():
                z.writestr(n, d)
        _, report = self.compare('--normalized')
        meta = report['layers']['metadata']['METADATA']
        self.assertEqual(meta['status'], 'different')
        self.assertEqual(meta['differences'], [{'old': 'Version: 1', 'new': 'Version: 2'}])
        self.assertEqual(report['layers']['container']['status'], 'different')
        self.assertEqual(report['normalization']['added'], ['demo/extra.py'])

    def test_elf_layer_reports_symbols_dependencies_and_text(self):
        need_readelf(self)
        raw = Path('/usr/bin/true').read_bytes()
        headers = subprocess.check_output([READELF,'-SW', '/usr/bin/true'], text=True, env={'LC_ALL': 'C'})
        section = re.search(r'\.text\s+PROGBITS\s+\w+\s+(\w+)\s+(\w+)', headers)
        start, length = (int(field, 16) for field in section.groups())
        changed = bytearray(raw.replace(b'libc.so.6\0', b'libx.so.6\0'))
        changed[start] ^= 1
        self.write(self.old)
        self.write(self.new)
        for path, content in ((self.old, raw), (self.new, bytes(changed))):
            with zipfile.ZipFile(path) as z:
                files = {i.filename: z.read(i) for i in z.infolist()}
            files['demo/_ext.cpython-312-aarch64-linux-ohos.so'] = content
            record_name = 'demo-1.dist-info/RECORD'
            files[record_name] = self.record_bytes(files, record_name)
            with zipfile.ZipFile(path, 'w') as z:
                for n, d in files.items():
                    z.writestr(n, d)
        _, report = self.compare('--normalized')
        ext = 'demo/_ext.cpython-312-aarch64-linux-ohos.so'
        elf = report['layers']['elf'][ext]
        self.assertEqual(elf['status'], 'different')
        self.assertEqual(elf['fields']['needed'], 'different')
        self.assertEqual(elf['fields']['text_sha256'], 'different')
        self.assertEqual(elf['fields']['exported'], 'same')
        self.assertEqual(elf['fields']['sections'], 'same')

    def test_normalized_rejects_template_mode(self):
        self.write(self.old)
        self.write(self.new)
        args = [sys.executable, '-I', CLI, '--template', 'demo', str(self.old), str(self.new), '--json', '--normalized']
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertIn('--normalized', result.stdout)
        self.assertIn('cannot follow --template', result.stdout)


def comparator():
    spec = importlib.util.spec_from_file_location('compare_wheels', CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def template_body(records, order):
    """The real wheel-archive-template/v1 shape: member_order is a list of member objects.

    Each object carries its own name, sha256, container fields and, for ELF members, the elf_*
    facts; the template also names its RECORD. Records are keyed by name for the test's convenience.
    """
    members = []
    for name in order:
        record = dict(records[name], name=name, date_time=[2026, 11, 4, 19, 30, 4], compress_type=8,
                      create_system=3, external_attr=(stat.S_IFREG | 0o644) << 16)
        members.append(record)
    return json.dumps({'schema': 'wheel-archive-template/v1', 'record_name': RECORD, 'member_order': members},
                      indent=1).split('\n')


def legacy_script(body, expected, wheel_name='new.whl'):
    """A legacy-style script: literal assignments, shell braces, then the JSON template in a heredoc."""
    head = ['#!/bin/bash', 'set -euo pipefail', f'EXPECTED_WHEEL={wheel_name}',
            'printf \'{"wheel": "%s"}\\n\' "$EXPECTED_WHEEL"', 'echo "${TMPDIR:-/tmp}/x"',
            "cat > \"$tmp/template.json\" <<'EOF'"]
    if expected is not None:
        head.insert(2, f'EXPECTED_WHEEL_SHA256={expected}')
    lines = [*head, *body, 'EOF', 'exit 0']
    return ('\n'.join(lines) + '\n').encode(), [len(head) + 1, len(head) + len(body)]


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class TemplateTests(unittest.TestCase):
    """The legacy script baseline: pinned by the fixture, read as text, never executed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.module = comparator()
        self.new = self.root / 'new.whl'
        # Every template case builds its records from /usr/bin/true through elf_details().
        need_readelf(self)

    def pin(self, script, window, records, members=None):
        entry = {'version': '1', 'build_sh_sha256': hashlib.sha256(script).hexdigest(), 'template_lines': window,
                 'members': sorted(records) if members is None else members,
                 'elf_members': sorted(name for name, record in records.items() if 'elf_needed' in record)}
        fixture = self.root / 'fixture.json'
        fixture.write_bytes(json.dumps({'demo': entry}).encode())
        self.module.FIXTURE = fixture
        self.module.FIXTURE_SHA256 = hashlib.sha256(fixture.read_bytes()).hexdigest()
        self.script = self.root / 'build.sh'
        self.script.write_bytes(script)

    def records(self, raw, codesign=False):
        """An ELF record shaped like the real template: needed, rpath tag and several section digests.

        codesign_sha256 is optional: /usr/bin/true carries no .codesign section, so a template that
        records one can never match a wheel built from it.
        """
        details = self.module.elf_details(raw)
        sections = {name: details['section_sha256'][name] for name in ('.text', '.rodata', '.dynsym')
                    if name in details['section_sha256']}
        record = {'sha256': hashlib.sha256(raw).hexdigest(), 'elf_needed': details['needed'],
                  'elf_rpath': None, 'elf_rpath_tag': None, 'elf_section_sha256': sections}
        if codesign:
            record['codesign_sha256'] = '0' * 64
        return {'demo/module': record, RECORD: {'sha256': hashlib.sha256(b'original').hexdigest()}}

    def test_codesign_neutral_sha256_zeroes_only_the_codesign_section(self):
        # The legacy template records this digest per ELF; the comparator computes it for the new
        # member with the legacy rule: .codesign bytes zeroed, SHA-256 of the whole member.
        signature = b'signature bytes!'
        raw = signed_elf(signature)
        neutral = hashlib.sha256(signed_elf(bytes(len(signature)))).hexdigest()
        records = self.records(raw, codesign=True)
        records['demo/module'].update(codesign_sha256=hashlib.sha256(signature).hexdigest(),
                                      codesign_neutral_sha256=neutral)
        self.pin(*legacy_script(template_body(records, ['demo/module', RECORD]), '0' * 64), records)
        # Same signature bytes: the neutral digest is computed and is not a change.
        wheel(self.new, raw)
        report = self.module.compare_template('demo', self.script, self.new, None)
        self.assertNotIn('codesign_neutral_sha256', report['changed']['demo/module'])
        self.assertEqual(report['new_members']['demo/module']['codesign_neutral_sha256'], neutral)
        # Other signature bytes of the same length: the member and .codesign digests change, the
        # signature-neutral digest does not.
        other = b'O' + signature[1:]
        wheel(self.new, signed_elf(other))
        report = self.module.compare_template('demo', self.script, self.new, None)
        fields = report['changed']['demo/module']
        self.assertEqual(fields['sha256']['new'], hashlib.sha256(signed_elf(other)).hexdigest())
        self.assertIn('codesign_sha256', fields)
        self.assertNotIn('codesign_neutral_sha256', fields)
        self.assertEqual(report['new_members']['demo/module']['codesign_neutral_sha256'], neutral)
        # No .codesign section at all: null, with a note, and a change against the template value.
        wheel(self.new, signed_elf(with_codesign=False))
        report = self.module.compare_template('demo', self.script, self.new, None)
        entry = report['new_members']['demo/module']
        self.assertIsNone(entry['codesign_neutral_sha256'])
        self.assertEqual(entry['codesign_neutral_note'], 'no .codesign section')
        self.assertEqual(report['changed']['demo/module']['codesign_neutral_sha256'], {'old': neutral, 'new': None})

    def test_sign_neutral_is_equal_across_signing_but_codesign_neutral_is_not(self):
        # One build before and after signing differs in exactly two places: the .codesign section
        # and the PT_GNU_RELRO p_align the signer rewrites from 1 to 8. The legacy digest only
        # zeroes .codesign, so it changes; sign_neutral zeroes both and stays equal.
        module = self.module
        before = signed_elf_with_relro(b'signature bytes!', 1)
        after = signed_elf_with_relro(b'\0' * len(b'signature bytes!'), 8)
        self.assertEqual(len(before), len(after))
        self.assertEqual(module.section_span(before, '.codesign'), module.section_span(after, '.codesign'))
        self.assertNotEqual(module.codesign_neutral(before), module.codesign_neutral(after))
        self.assertEqual(module.sign_neutral(before), module.sign_neutral(after))
        # It is still a content digest: a changed .text is detected, a changed signature is not.
        text = after.index(b'\xc0\x03\x5f\xd6')
        other_text = after[:text] + b'\x00\x00\x80\xd2' + after[text + 4:]
        self.assertNotEqual(module.sign_neutral(after), module.sign_neutral(other_text))
        # A different signature of the same length is still the same build; a different length
        # moves the section table and is a different layout, which the digest rightly sees.
        same_length = b'x' * len(b'signature bytes!')
        self.assertEqual(module.sign_neutral(after), module.sign_neutral(signed_elf_with_relro(same_length, 8)))
        self.assertNotEqual(module.sign_neutral(after), module.sign_neutral(signed_elf_with_relro(b'x', 8)))
        # Without a PT_GNU_RELRO header there is nothing extra to zero and both digests agree.
        self.assertEqual(module.sign_neutral(signed_elf(b'sig')), module.codesign_neutral(signed_elf(b'sig')))
        # members() records both digests under their own names.
        wheel(self.new, after, name='demo/module')
        entry = module.members(self.new.read_bytes())['demo/module']
        self.assertEqual(entry['sign_neutral_sha256'], module.sign_neutral(after))
        self.assertEqual(entry['codesign_neutral_sha256'], module.codesign_neutral(after))

    @unittest.skipUnless((DEVICE_ROUND2 / 'dist' / AIOCSV_WHEEL).is_file()
                         and (DEVICE_ROUND2 / 'dist-signed' / AIOCSV_WHEEL).is_file(),
                         'needs the round-2 device wheels')
    def test_device_signed_and_unsigned_share_sign_neutral(self):
        # The real thing: the same build's dist/ and dist-signed/ wheels from the device.
        module = comparator()
        with zipfile.ZipFile(DEVICE_ROUND2 / 'dist' / AIOCSV_WHEEL) as archive:
            unsigned = archive.read(AIOCSV_ELF)
        with zipfile.ZipFile(DEVICE_ROUND2 / 'dist-signed' / AIOCSV_WHEEL) as archive:
            signed = archive.read(AIOCSV_ELF)
        self.assertEqual(len(unsigned), len(signed))
        self.assertNotEqual(module.codesign_neutral(unsigned), module.codesign_neutral(signed))
        self.assertEqual(module.sign_neutral(unsigned), module.sign_neutral(signed))

    def test_equal_template_fields_still_fail_without_the_whole_digest(self):
        raw = Path('/usr/bin/true').read_bytes()
        records = self.records(raw)
        order = ['demo/module', RECORD]
        # Match the template's container facts (timestamp, compression, modes) so every field the
        # template records is equal; only the whole-wheel digest can then tell the wheels apart.
        wheel(self.new, raw, record=b'original')
        with zipfile.ZipFile(self.new) as z:
            files = {i.filename: z.read(i) for i in z.infolist()}
        with zipfile.ZipFile(self.new, 'w') as z:
            for name in order:
                info = zipfile.ZipInfo(name, (2026, 11, 4, 19, 30, 4))
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, files[name])
        # The window may start earlier than the object and still contain shell braces; the
        # template's member objects are the only place a member record is read from.
        for label, widen in (('exact', False), ('widened', True)):
            with self.subTest(window=label):
                script, window = legacy_script(template_body(records, order), '0' * 64)
                self.pin(script, [1, window[1]] if widen else window, records)
                report = self.module.compare_template('demo', self.script, self.new, None)
                self.assertEqual(report['status'], 'different')
                self.assertFalse(report['byte_identical'])
                self.assertEqual(report['changed'], {})
                self.assertEqual((report['removed'], report['added'], report['order_changed']), ([], [], False))
                self.assertEqual(report['expected_old_sha256'], '0' * 64)
                self.assertIsNone(report['old_sha256'])
                self.assertEqual(report['baseline_kind'], 'legacy_template')
                self.assertEqual(report['template_lines'], window)

    def test_template_records_are_read_from_member_objects(self):
        raw = Path('/usr/bin/true').read_bytes()
        records = self.records(raw, codesign=True)
        body = template_body(records, ['demo/module', RECORD])
        script, window = legacy_script(body, '0' * 64)
        self.pin(script, window, records)
        left, _ = self.module.legacy_members(script.decode(), *window)
        elf = left['demo/module']
        # Container facts and every ELF fact the template records are surfaced under members() names.
        self.assertEqual(elf['needed'], records['demo/module']['elf_needed'])
        self.assertEqual(elf['text_sha256'], records['demo/module']['elf_section_sha256']['.text'])
        self.assertEqual(elf['section_sha256'], records['demo/module']['elf_section_sha256'])
        self.assertEqual(elf['codesign_sha256'], '0' * 64)
        self.assertEqual((elf['timestamp'], elf['mode'], elf['compression']), ([2026, 11, 4, 19, 30, 4], '0644', 8))
        self.assertNotIn('rpath', elf)
        self.assertNotIn('runpath', elf)
        self.assertEqual(left[RECORD]['sha256'], records[RECORD]['sha256'])
        # A RUNPATH tag is reported as a one-element list, matching readelf's dynamic tags.
        tagged = json.loads('\n'.join(body))
        tagged['member_order'][0].update(elf_rpath='$ORIGIN/../lib', elf_rpath_tag='RUNPATH')
        script2, window2 = legacy_script(json.dumps(tagged, indent=1).split('\n'), '0' * 64)
        left2, _ = self.module.legacy_members(script2.decode(), *window2)
        self.assertEqual(left2['demo/module']['runpath'], ['$ORIGIN/../lib'])
        self.assertNotIn('rpath', left2['demo/module'])

    def test_malformed_member_objects_are_rejected(self):
        raw = Path('/usr/bin/true').read_bytes()
        records = self.records(raw)
        good = json.loads('\n'.join(template_body(records, ['demo/module', RECORD])))
        def variant(mutate):
            doc = json.loads(json.dumps(good))
            mutate(doc)
            return json.dumps(doc, indent=1).split('\n')
        cases = {
            'duplicate': lambda d: d['member_order'].append(dict(d['member_order'][0])),
            'no-name': lambda d: d['member_order'][0].pop('name'),
            'string-item': lambda d: d['member_order'].__setitem__(0, 'demo/module'),
            'bad-sha': lambda d: d['member_order'][0].__setitem__('sha256', 'zz'),
            'bad-time': lambda d: d['member_order'][0].__setitem__('date_time', [2026, 11]),
            'bad-attr': lambda d: d['member_order'][0].__setitem__('external_attr', 'x'),
            'bad-rpath-tag': lambda d: d['member_order'][0].update(elf_rpath='/x', elf_rpath_tag='PATH'),
            'bad-codesign': lambda d: d['member_order'][0].__setitem__('codesign_sha256', 'no'),
            'record-not-member': lambda d: d.__setitem__('record_name', 'other.dist-info/RECORD'),
        }
        for label, mutate in cases.items():
            with self.subTest(case=label):
                script, window = legacy_script(variant(mutate), '0' * 64)
                self.pin(script, window, records)
                with self.assertRaisesRegex(ValueError, 'legacy template'):
                    self.module.legacy_members(script.decode(), *window)

    def test_whole_digest_from_script_decides_identity(self):
        raw = Path('/usr/bin/true').read_bytes()
        records = self.records(raw)
        digest = wheel(self.new, raw)
        script, window = legacy_script(template_body(records, ['demo/module', RECORD]), digest)
        self.pin(script, window, records)
        report = self.module.compare_template('demo', self.script, self.new, digest.upper())
        self.assertEqual(report['status'], 'byte_identical')
        self.assertTrue(report['byte_identical'])
        self.assertEqual((report['new_sha256'], report['expected_old_sha256']), (digest, digest))
        self.assertEqual(report['template_lines'], window)

    def test_member_changes_use_only_template_fields(self):
        # Change a private byte array only. Neither wheel member is ever executed.
        raw = Path('/usr/bin/true').read_bytes()
        headers = subprocess.check_output([READELF,'-SW', '/usr/bin/true'], text=True,
                                          env={'LC_ALL': 'C'})
        section = re.search(r'\.text\s+PROGBITS\s+\w+\s+(\w+)\s+(\w+)', headers)
        start, length = (int(field, 16) for field in section.groups())
        changed = bytearray(raw.replace(b'libc.so.6\0', b'libx.so.6\0'))
        changed[start] ^= 1
        records = self.records(raw)
        self.pin(*legacy_script(template_body(records, ['demo/module', RECORD]), '0' * 64), records)
        # Permission, timestamp and compression differ from the template; content differs too.
        wheel(self.new, bytes(changed), 0o755, b'changed')
        report = self.module.compare_template('demo', self.script, self.new, None)
        fields = report['changed']
        self.assertEqual(report['status'], 'different')
        # Only fields the template records are compared: facts the new wheel has but the
        # template never had (exported symbols, section flags) must not appear as changes.
        elf = fields['demo/module']
        self.assertEqual(set(elf), {'sha256', 'needed', 'text_sha256', 'section_sha256',
                                    'timestamp', 'external_attr', 'mode', 'compression'})
        self.assertIn('libc.so.6', elf['needed']['old'])
        self.assertIn('libx.so.6', elf['needed']['new'])
        self.assertNotEqual(elf['text_sha256']['old'], elf['text_sha256']['new'])
        self.assertEqual(elf['mode'], {'old': '0644', 'new': '0755'})
        self.assertEqual(set(fields[RECORD]), {'sha256', 'timestamp', 'external_attr', 'mode', 'compression'})

    def test_unpinned_or_inconsistent_baseline_is_rejected(self):
        raw = Path('/usr/bin/true').read_bytes()
        records = self.records(raw)
        order = ['demo/module', RECORD]
        body = template_body(records, order)
        script, window = legacy_script(body, '0' * 64)
        wheel(self.new, raw)
        self.pin(script, window, records)
        with self.assertRaisesRegex(ValueError, 'no pinned legacy script'):
            self.module.compare_template('numpy', self.script, self.new, None)
        self.script.write_bytes(script + b'# edited\n')
        with self.assertRaises(self.module.BaselineMismatch) as caught:
            self.module.compare_template('demo', self.script, self.new, None)
        self.assertEqual(caught.exception.fields['status'], 'baseline_mismatch')
        self.script.write_bytes(script)
        for bad, message in (('f' * 64, 'disagrees'), ('short', '64 hexadecimal')):
            with self.subTest(expected=bad), self.assertRaisesRegex(ValueError, message):
                self.module.compare_template('demo', self.script, self.new, bad)
        self.pin(script, [1, 1], records)
        with self.assertRaisesRegex(ValueError, 'one wheel template object'):
            self.module.compare_template('demo', self.script, self.new, None)
        self.pin(script, window, records, members=['demo/module'])
        with self.assertRaisesRegex(ValueError, 'disagrees with the fixture'):
            self.module.compare_template('demo', self.script, self.new, None)
        duplicated = body[:1] + [' "member_order": [],'] + body[1:]
        self.pin(*legacy_script(duplicated, '0' * 64), records)
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            self.module.compare_template('demo', self.script, self.new, None)
        self.pin(*legacy_script(body, '0' * 64, wheel_name='other.whl'), records)
        with self.assertRaisesRegex(ValueError, 'expects wheel'):
            self.module.compare_template('demo', self.script, self.new, None)
        self.pin(*legacy_script(body, None), records)
        with self.assertRaisesRegex(ValueError, 'EXPECTED_WHEEL_SHA256'):
            self.module.compare_template('demo', self.script, self.new, None)


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class TemplateCliTests(unittest.TestCase):
    def test_cli_checks_script_digest_before_the_wheel(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        script = root / 'build.sh'
        script.write_text('#!/bin/bash\nexit 0\n')
        new = root / 'new.whl'
        wheel(new)
        for package, old, status in (('aiocsv', script, 'baseline_mismatch'), ('aiocsv', new, 'baseline_mismatch'),
                                     ('numpy', script, 'error'), ('demo', script, 'error')):
            with self.subTest(package=package, old=old.name):
                args = [sys.executable, '-I', CLI, '--template', package, str(old), str(new), '--json']
                result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout[:500])
                self.assertEqual(result.stderr, '')
                report = json.loads(result.stdout)
                self.assertEqual(report['status'], status)
                self.assertNotIn('new_members', report)
                if status == 'baseline_mismatch':
                    self.assertEqual(report['expected_script_sha256'], AIOCSV_SCRIPT_SHA256)
                    self.assertEqual(report['script_sha256'], hashlib.sha256(old.read_bytes()).hexdigest())


@unittest.skipUnless(LINUX_X86_64, '需要 Linux x86_64 构建主机')
class FixtureTests(unittest.TestCase):
    """The pinned fixture and the tool constant that guards it must agree."""

    def test_fixture_covers_the_five_legacy_templates(self):
        fixture = json.loads(CLI.parent.parent.joinpath('tests/fixtures/historical-wheel-members.json').read_bytes())
        self.assertEqual(sorted(fixture), ['acefile', 'aiocsv', 'aiohttp', 'apsw', 'arc4'])
        for name, entry in fixture.items():
            with self.subTest(package=name):
                self.assertRegex(entry['build_sh_sha256'], r'^[0-9a-f]{64}$')
                self.assertEqual(entry['elf_members'], sorted(n for n in entry['members'] if n.endswith('.so')))
                first, last = entry['template_lines']
                self.assertLessEqual(1, first)
                self.assertLess(first, last)

    def test_tools_pin_the_current_fixture_digest(self):
        fixture = CLI.parent.parent / 'tests/fixtures/historical-wheel-members.json'
        raw = fixture.read_bytes()
        self.assertIn('arc4', json.loads(raw))
        pinned = hashlib.sha256(raw).hexdigest()
        self.assertEqual(comparator().FIXTURE_SHA256, pinned)
        spec = importlib.util.spec_from_file_location('regression', CLI.parent / 'regression.py')
        regression = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(regression)
        self.assertEqual(regression.BASELINES_SHA256, pinned)
        self.assertEqual(regression.PORTS['arc4'], '0.5.0')

    def test_arc4_entry_is_self_consistent(self):
        """The arc4 pin was derived from PR #1; the entry is checked against itself, not a new wheel."""
        arc4 = json.loads(CLI.parent.parent.joinpath('tests/fixtures/historical-wheel-members.json').read_bytes())['arc4']
        self.assertEqual(arc4['source_pr'], 'https://gitcode.com/ohos-pc-tpc-python/arc4/pull/1.diff')
        self.assertEqual(arc4['build_sh_sha256'], 'ea163b86bfe393b207d00c7b40db3912a02aed786f1fd6db70fe549aec0fa8f3')
        self.assertEqual(arc4['template_lines'], [2536, 2823])
        self.assertEqual(arc4['elf_members'], ['arc4.cpython-312-aarch64-linux-ohos.so'])
        # The legacy script is not checked in; when its recovered copy is present, the pinned
        # lines must hold exactly one wheel template whose members are the fixture's members.
        script = Path(os.environ.get('ARC4_LEGACY_SCRIPT', ''))
        if not script.is_file():
            self.skipTest('recovered arc4 build.sh not available')
        text = script.read_text(encoding='utf-8')
        self.assertEqual(hashlib.sha256(script.read_bytes()).hexdigest(), arc4['build_sh_sha256'])
        left, span = comparator().legacy_members(text, *arc4['template_lines'])
        self.assertEqual(list(span), arc4['template_lines'])
        self.assertEqual(sorted(left), sorted(arc4['members']))


if __name__ == '__main__':
    unittest.main()

"""Synthetic inputs only. No signing command or device is required by these tests."""
import base64
import csv
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repro = load('reproducible', 'builders/common/reproducible.py')
sign_tool = load('sign_wheel', 'tools/sign_wheel.py')

PORT = {'name': 'aiocsv', 'version': '1.4.1', 'platform_tag': 'ohos_aarch64',
        'ecosystem': {'name': 'python', 'backend': 'setuptools', 'abi': 'cp'}}
TAG = 'cp312-cp312-ohos_aarch64'
WHEEL = f'aiocsv-1.4.1-{TAG}.whl'
ROOT_INFO = 'aiocsv-1.4.1.dist-info/'
RECORD = ROOT_INFO + 'RECORD'
MODULE = 'aiocsv/_parser.cpython-312-aarch64-linux-ohos.so'
MARKER = b'//development-self-signature'
FAKE_TOOL = b'#!fake binary-sign-tool'


def elf(machine=183, section=b'.note.ohos.ident', extra=None):
    # Minimal section table for testing static checks, not executable code. Like the device
    # linker's section, an extra .codesign carries 4096 placeholder bytes.
    sections = [b'.shstrtab', section, *([extra] if extra else [])]
    strings = b''.join(b'\0' + name for name in sections) + b'\0'
    note = struct.pack('<III', 5, 4, 1) + b'OHOS\0\0\0\0' + bytes(4)
    data = bytearray(64 + (len(sections) + 1) * 64)
    data[:7] = b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHI', data, 16, 3, machine, 1)
    struct.pack_into('<Q', data, 40, 64)
    struct.pack_into('<HHH', data, 58, 64, len(sections) + 1, 1)
    payload = bytearray()
    for index, name in enumerate(sections):
        offset = 64 + (index + 1) * 64
        struct.pack_into('<II', data, offset, strings.index(name), 3 if name == b'.shstrtab' else 7 if index == 1 else 1)
        content = bytes(4096) if name == b'.codesign' else note
        if name == b'.shstrtab':
            struct.pack_into('<QQ', data, offset + 24, len(data), len(strings))
        else:
            struct.pack_into('<QQ', data, offset + 24, len(data) + len(strings) + len(payload), len(content))
            payload += content
    return bytes(data) + strings + bytes(payload)


def field(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
    return 'sha256=' + digest, str(len(data))


# display-sign output of the device tool, measured in out/hishell-acceptance/s2-0061f9-sign2.log.
PERMISSION_TABLE = ('INFO  - +++++++++++++++++++++++++++++++++permission+++++++++++++++++++++++++++++++++++++\n'
                    '{\n\t"requestPermissions":\t[{\n\t\t\t"name":\t"ohos.permission.INHERIT_PARENT_PERMISSION"\n\t\t\t}]\n}\n')
SIGN_OUTPUT = ('INFO  - add codesign section success\n'
               '[Warn] [compare_elf.cpp] [ValidateSegmentsBeforeShstrtab] [205] [CompareElf] Segment 6 properties changed\n'
               'INFO  - write code sign data success\n')


class FakeSigner:
    """Stands in for binary-sign-tool and reports states like display-sign does on the device.

    `fresh` is the status reported for a member without the signature marker. The device linker
    already signs its output, so that is 'self-sign' there; the marker is what tells a member
    signed by this fake apart. mode 'inplace' overwrites the 4096-byte .codesign payload, as the
    real tool does: the bytes change, the size does not. mode 'unchanged' returns the input;
    mode 'lie' does that too but reports self-sign afterwards, once sign has been called.
    """

    def __init__(self, mode='ok', salt=b'', fresh='self-sign'):
        self.mode, self.salt, self.fresh = mode, salt, fresh
        self.signed, self.checked, self.closed = [], [], False

    # Like the device signer it stands in for: fresh linker output already reports self-sign.
    SIGNABLE_STATUSES = sign_tool.DeviceSigner.SIGNABLE_STATUSES

    def display(self, data, name):
        self.checked.append(name)
        if (self.mode == 'lie' and self.signed) or MARKER + self.salt in data:
            state = 'self-sign'
        else:
            state = self.fresh
        return f'{PERMISSION_TABLE}INFO  - code signature is {state}\n'

    def sign(self, data, name):
        self.signed.append(name)
        if self.mode in ('unchanged', 'lie'):
            return data
        if self.mode == 'inplace':
            return data[:-4096] + (MARKER + self.salt).ljust(4096, b'\0')
        return data + MARKER + self.salt

    def close(self):
        self.closed = True


def sample(work, *, reverse=False, tag=TAG, extra=None, bad_record=False, link=False):
    dist = work / 'dist'
    dist.mkdir(parents=True)
    path = dist / f'aiocsv-1.4.1-{tag}.whl'
    files = {'aiocsv/__init__.py': b'# unchanged\n', MODULE: elf(), 'aiocsv/tool': b'payload',
             ROOT_INFO + 'METADATA': b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\n',
             ROOT_INFO + 'WHEEL': f'Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n'.encode()}
    files.update(extra or {})
    if reverse:
        files = dict(reversed(list(files.items())))
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, lineterminator='\r\n' if reverse else '\n')
    for name, data in files.items():
        writer.writerow((name, *field(data)))
    writer.writerow((RECORD, '', ''))
    files[RECORD] = buffer.getvalue().encode()
    if bad_record:
        files['aiocsv/tool'] = b'tampered'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.comment = b'build B' if reverse else b'build A'
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2025 if reverse else 2024, 1, 2, 3, 4, 6))
            mode = 0o755 if name == 'aiocsv/tool' else 0o644
            kind = stat.S_IFLNK if link and name == 'aiocsv/tool' else stat.S_IFREG
            info.external_attr = (kind | mode | (0o022 if reverse else 0)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED if reverse else zipfile.ZIP_STORED
            archive.writestr(info, data)
    return path


class ReproducibleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {'SOURCE_DATE_EPOCH': '315532801'})
        env.start()
        self.addCleanup(env.stop)

    def finalize(self, path, port=PORT, **options):
        with mock.patch.object(repro, '_native'):
            return repro.finalize_native(path, port, False, **options)

    def finalize_signed(self, path, signer=None, missing=False, port=PORT, **options):
        """Run the real sign_wheel logic against a fake device tool on a fake target machine."""
        signer = signer or FakeSigner()
        fake = self.directory / 'binary-sign-tool'
        lookup = {'side_effect': ValueError('binary-sign-tool not found')} if missing else {'return_value': fake}
        if not missing:
            fake.write_bytes(FAKE_TOOL)
        with mock.patch.object(repro, '_native'), \
                mock.patch.object(repro, '_sign_tool', return_value=sign_tool), \
                mock.patch.object(sign_tool, 'find_sign_tool', **lookup) as find, \
                mock.patch.object(sign_tool, 'DeviceSigner', return_value=signer) as factory:
            result = repro.finalize_native(path, port, True, **options)
        return result, signer, find, factory

    def metadata_source(self, name, files):
        source = self.directory / name
        source.mkdir()
        for relative, data in files.items():
            (source / relative).write_bytes(data)
        return source

    def metadata_wheel(self, work, text):
        return sample(work, extra={ROOT_INFO + 'METADATA': text})

    def test_archive_is_deterministic_and_preserves_evidence(self):
        outputs = []
        for index in range(2):
            work = self.directory / str(index)
            wheel = sample(work, reverse=bool(index))
            before = wheel.read_bytes()
            result = self.finalize(wheel)
            self.assertEqual(result, wheel)
            self.assertEqual(list(wheel.parent.iterdir()), [result])
            self.assertEqual((work / 'dist-raw' / wheel.name).read_bytes(), before)
            self.assertFalse((work / 'dist-signed').exists())
            outputs.append(result.read_bytes())
            with zipfile.ZipFile(result) as archive:
                self.assertEqual(archive.comment, b'')
                names = archive.namelist()
                self.assertEqual(names[-1], RECORD)
                rows = list(csv.reader(io.StringIO(archive.read(RECORD).decode())))
                self.assertEqual([r[0] for r in rows], names)
                self.assertEqual(rows[-1], [RECORD, '', ''])
                for name, digest, size in rows[:-1]:
                    self.assertEqual((digest, size), field(archive.read(name)))
                for info in archive.infolist():
                    self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                    mode = 0o755 if info.filename == 'aiocsv/tool' else 0o644
                    self.assertEqual(info.external_attr >> 16, stat.S_IFREG | mode)
                self.assertEqual(archive.read(MODULE), elf())
                self.assertEqual(archive.read('aiocsv/__init__.py'), b'# unchanged\n')
        self.assertEqual(*outputs)

    def test_payload_difference_is_not_hidden(self):
        a = self.finalize(sample(self.directory / 'a'))
        b = self.finalize(sample(self.directory / 'b', extra={MODULE: elf() + b'changed'}))
        self.assertNotEqual(a.read_bytes(), b.read_bytes())

    def test_signing_without_device_tool_changes_nothing(self):
        wheel = sample(self.directory)
        before = wheel.read_bytes()
        with self.assertRaisesRegex(ValueError, 'binary-sign-tool not found'):
            self.finalize_signed(wheel, missing=True)
        self.assertEqual(wheel.read_bytes(), before)
        self.assertEqual(list(self.directory.iterdir()), [wheel.parent])

    def test_sign_requires_a_boolean_and_a_target_machine(self):
        wheel = sample(self.directory)
        with mock.patch.object(repro, '_native'), self.assertRaisesRegex(ValueError, 'boolean'):
            repro.finalize_native(wheel, PORT, 'yes')
        fake_os = mock.Mock(sysname='other', machine='aarch64')
        with mock.patch.object(repro.os, 'uname', return_value=fake_os), \
                mock.patch.object(repro, '_sign_tool') as tool:
            with self.assertRaisesRegex(ValueError, 'HarmonyOS'):
                repro.finalize_native(wheel, PORT, True)
        tool.assert_not_called()  # No signing tool is even looked up off the target machine.
        self.assertEqual(list(self.directory.iterdir()), [wheel.parent])

    def test_sign_publishes_fresh_copy_and_keeps_unsigned_stages(self):
        wheel = sample(self.directory)
        before = wheel.read_bytes()
        result, signer, find, factory = self.finalize_signed(wheel)
        find.assert_called_once_with()
        factory.assert_called_once_with(self.directory / 'binary-sign-tool')
        self.assertTrue(signer.closed)
        self.assertEqual(result, self.directory / 'dist-signed' / WHEEL)
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()),
                         ['binary-sign-tool', 'dist', 'dist-raw', 'dist-signed'])
        self.assertEqual(sorted(p.name for p in result.parent.iterdir()), [WHEEL, 'sign-record.json'])
        self.assertEqual((self.directory / 'dist-raw' / wheel.name).read_bytes(), before)
        original = self.directory / 'dist' / WHEEL
        # dist/ is exactly the unsigned wheel of the sign=False route.
        self.assertEqual(original.read_bytes(), self.finalize(sample(self.directory / 'reference')).read_bytes())
        with zipfile.ZipFile(original) as unsigned, zipfile.ZipFile(result) as signed:
            self.assertEqual(unsigned.namelist(), signed.namelist())
            for name in unsigned.namelist():
                if name in (MODULE, RECORD):
                    self.assertNotEqual(unsigned.read(name), signed.read(name), name)
                else:
                    self.assertEqual(unsigned.read(name), signed.read(name), name)
            self.assertEqual(unsigned.read(MODULE), elf())
            self.assertEqual(signed.read(MODULE), elf() + MARKER)  # Tool output is taken verbatim.
            self.assertEqual(signed.comment, b'')
            rows = list(csv.reader(io.StringIO(signed.read(RECORD).decode())))
            self.assertEqual([r[0] for r in rows], signed.namelist())
            self.assertEqual(rows[-1], [RECORD, '', ''])
            for name, digest, size in rows[:-1]:
                self.assertEqual((digest, size), field(signed.read(name)))
            for info in signed.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                mode = 0o755 if info.filename == 'aiocsv/tool' else 0o644
                self.assertEqual(info.external_attr >> 16, stat.S_IFREG | mode)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
        self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o644)
        # The acceptance record names the tool and every ELF member's hash before and after signing.
        record_path = self.directory / 'dist-signed' / 'sign-record.json'
        self.assertEqual(stat.S_IMODE(record_path.stat().st_mode), 0o644)
        self.assertEqual(json.loads(record_path.read_text()), {
            'tool': {'path': str(self.directory / 'binary-sign-tool'), 'sha256': hashlib.sha256(FAKE_TOOL).hexdigest()},
            'elf_members': [{'name': MODULE, 'sha256_before': hashlib.sha256(elf()).hexdigest(),
                             'sha256_after': hashlib.sha256(elf() + MARKER).hexdigest()}]})
        # SDK states seen: unsigned input, confirmed signature, then the published file again.
        self.assertEqual(signer.signed, [MODULE])
        self.assertEqual(signer.checked, [MODULE, MODULE, MODULE])

    def test_signed_bytes_follow_the_signing_tool_verbatim(self):
        # Two builds agree only if the tool's signatures agree; nothing evens them out.
        outputs, originals = [], []
        for index, salt in enumerate((b'a', b'b', b'a')):
            work = self.directory / str(index)
            result, *_ = self.finalize_signed(sample(work), FakeSigner(salt=salt))
            outputs.append(result.read_bytes())
            originals.append((work / 'dist' / WHEEL).read_bytes())
            with zipfile.ZipFile(result) as archive:
                self.assertEqual(archive.read(MODULE), elf() + MARKER + salt)
        self.assertEqual(originals[0], originals[1])
        self.assertEqual(outputs[0], outputs[2])
        self.assertNotEqual(outputs[0], outputs[1])

    def test_sign_refuses_existing_dist_signed(self):
        wheel = sample(self.directory)
        previous = self.directory / 'dist-signed'
        previous.mkdir()
        (previous / WHEEL).write_bytes(b'previous signature')
        signer = FakeSigner()
        with self.assertRaises(FileExistsError):
            self.finalize_signed(wheel, signer)
        self.assertEqual(signer.signed, [MODULE])  # A fresh signature was made, then discarded.
        self.assertEqual([p.name for p in previous.iterdir()], [WHEEL])
        self.assertEqual((previous / WHEEL).read_bytes(), b'previous signature')
        self.assertTrue((self.directory / 'dist' / WHEEL).is_file())
        self.assertFalse(list((self.directory / 'dist').glob('.sign-*')))

    def test_sign_refuses_unconfirmed_or_unchanged_signature(self):
        cases = ((FakeSigner(mode='unchanged', fresh='not found'), 'self-signature not confirmed'),
                 (FakeSigner(mode='lie'), 'did not change'))
        for index, (signer, message) in enumerate(cases):
            with self.subTest(message=message):
                work = self.directory / str(index)
                with self.assertRaisesRegex(ValueError, message):
                    self.finalize_signed(sample(work), signer)
                self.assertTrue(signer.closed)
                self.assertFalse((work / 'dist-signed').exists())
                self.assertFalse(list((work / 'dist').glob('.sign-*')))
                # The unsigned stages of the same build remain; no signed wheel is reported.
                self.assertTrue((work / 'dist-raw' / WHEEL).is_file())
                self.assertTrue((work / 'dist' / WHEEL).is_file())

    def test_linker_codesign_section_is_preserved_until_resigned(self):
        # On the device every linked .so carries a .codesign section before binary-sign-tool runs.
        linked = elf(extra=b'.codesign')
        wheel = sample(self.directory, extra={MODULE: linked})
        before = wheel.read_bytes()
        result, signer, *_ = self.finalize_signed(wheel)
        self.assertEqual(signer.signed, [MODULE])
        self.assertEqual((self.directory / 'dist-raw' / wheel.name).read_bytes(), before)
        with zipfile.ZipFile(self.directory / 'dist' / WHEEL) as archive:
            self.assertEqual(archive.read(MODULE), linked)  # Neither stripped nor rewritten.
        with zipfile.ZipFile(result) as archive:
            self.assertEqual(archive.read(MODULE), linked + MARKER)  # Signed again by the tool.

    def test_codesign_presence_does_not_decide_signature_status(self):
        linked = elf(extra=b'.codesign')
        repro._check_payloads({MODULE: linked})
        repro._check_payloads({MODULE: linked + MARKER})
        with self.assertRaisesRegex(ValueError, 'identification note'):
            repro._check_payloads({MODULE: elf(section=b'.note.other', extra=b'.codesign')})

    def test_signature_status_reads_only_display_sign_text(self):
        status = sign_tool.signature_status
        # The device prints a permission table before the status line, with or without a timestamp.
        self.assertEqual(status(PERMISSION_TABLE + f'INFO  - {sign_tool.SELF_SIGNED}\n'), sign_tool.SELF_SIGNED)
        self.assertEqual(status(f'12-29 22:33:30.347 INFO  - {sign_tool.UNSIGNED}'), sign_tool.UNSIGNED)
        self.assertEqual(status(f'INFO - {sign_tool.UNSIGNED}'), sign_tool.UNSIGNED)
        for output in (PERMISSION_TABLE, SIGN_OUTPUT, '', 'INFO - success', f'ERROR - {sign_tool.SELF_SIGNED}',
                       f'not {sign_tool.SELF_SIGNED}', f'{sign_tool.UNSIGNED}\n{sign_tool.SELF_SIGNED}'):
            with self.subTest(output=output):
                self.assertIsNone(status(output))
        # A near miss is a different status, never the expected one.
        self.assertEqual(status('code signature is self-signed'), 'code signature is self-signed')
        self.assertFalse(sign_tool.has_status('code signature is self-signed', sign_tool.SELF_SIGNED))
        self.assertFalse(sign_tool.has_status(f'INFO - {sign_tool.SELF_SIGNED}', sign_tool.UNSIGNED))

    def test_fresh_members_may_report_self_sign_or_not_found(self):
        # The device linker signs its own output, so the device signer accepts both texts. The
        # cross build host never does, where a self-signed member is an already signed input.
        self.assertEqual(sign_tool.DeviceSigner.SIGNABLE_STATUSES, (sign_tool.SELF_SIGNED, sign_tool.UNSIGNED))
        self.assertEqual(sign_tool.SIGNABLE_STATUSES, (sign_tool.UNSIGNED,))
        self.assertEqual(sign_tool.SdkSigner.SIGNABLE_STATUSES, (sign_tool.UNSIGNED,))
        for fresh in ('self-sign', 'not found'):
            result, signer, *_ = self.finalize_signed(sample(self.directory / f'ok-{fresh}'), FakeSigner(fresh=fresh))
            self.assertEqual(signer.signed, [MODULE])
        for fresh in ('release', 'other'):
            with self.subTest(fresh=fresh):
                signer = FakeSigner(fresh=fresh)
                with self.assertRaisesRegex(ValueError, 'already signed or unknown state'):
                    self.finalize_signed(sample(self.directory / f'rejected-{fresh}'), signer)
                self.assertEqual(signer.signed, [])

    def test_same_size_signature_is_judged_by_bytes_not_size(self):
        # The real tool only rewrites the .codesign payload: the size stays, the bytes change.
        linked = elf(extra=b'.codesign')
        result, signer, *_ = self.finalize_signed(sample(self.directory, extra={MODULE: linked}),
                                                  FakeSigner(mode='inplace'))
        self.assertEqual(signer.checked, [MODULE, MODULE, MODULE])
        with zipfile.ZipFile(self.directory / 'dist' / WHEEL) as before, zipfile.ZipFile(result) as after:
            self.assertEqual(len(before.read(MODULE)), len(after.read(MODULE)))
            self.assertNotEqual(before.read(MODULE), after.read(MODULE))
            self.assertEqual(after.read(MODULE), linked[:-4096] + MARKER.ljust(4096, b'\0'))

    def test_check_signed_requires_every_elf_to_change_and_nothing_else(self):
        original = {MODULE: elf(), 'aiocsv/__init__.py': b'', RECORD: b'a'}
        repro._check_signed(original, {**original, MODULE: elf() + MARKER, RECORD: b'b'}, RECORD)
        for changed in ({**original, RECORD: b'b'},  # self-sign was reported, but no ELF changed.
                        {**original, MODULE: elf() + MARKER},  # RECORD not rewritten.
                        {**original, MODULE: elf() + MARKER, 'aiocsv/__init__.py': b'x', RECORD: b'b'},
                        {**original, MODULE: elf() + MARKER, RECORD: b'b', 'extra': b''}):
            with self.subTest(changed=sorted(changed)), self.assertRaises(ValueError):
                repro._check_signed(original, changed, RECORD)

    def test_archive_check_rejects_unnormalized_signed_container(self):
        path = self.directory / 'x.whl'
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MODULE, elf() + MARKER)
            archive.writestr(RECORD, b'')
        with self.assertRaisesRegex(ValueError, 'not normalized'):
            repro._check_archive(path, (1980, 1, 1, 0, 0, 0), set(), RECORD)
        with self.assertRaisesRegex(ValueError, 'order'):
            repro._check_archive(path, (1980, 1, 1, 0, 0, 0), set(), ROOT_INFO + 'WHEEL')

    def test_sign_tool_lookup_prefers_explicit_path_then_path_then_layouts(self):
        home = self.directory / 'home'
        lib = home / 'usr/local/commandline-tools/26.0.0.201/sdk/default/openharmony/toolchains/lib'
        for directory in (lib, home / 'path'):
            directory.mkdir(parents=True)

        def tool(path):
            path.write_bytes(b'#!tool')
            path.chmod(0o755)
            return path.resolve()

        env = mock.patch.dict(os.environ, {'PATH': str(home / 'path'), 'HOME': str(home)}, clear=True)
        with mock.patch.object(Path, 'home', return_value=home), env:
            with self.assertRaisesRegex(ValueError, 'binary-sign-tool not found'):
                sign_tool.find_sign_tool()
            installed = tool(lib / 'binary-sign-tool')
            self.assertEqual(sign_tool.find_sign_tool(), installed)  # Known layout below ~/usr/local.
            on_path = tool(home / 'path' / 'binary-sign-tool')
            self.assertEqual(sign_tool.find_sign_tool(), on_path)  # The real PATH wins over layouts.
            explicit = tool(home / 'explicit')
            with mock.patch.dict(os.environ, {'OHOS_SIGN_TOOL': '~/explicit'}):
                self.assertEqual(sign_tool.find_sign_tool(), explicit)
            (home / 'not-executable').write_bytes(b'#!tool')
            for value in ('relative/tool', str(home / 'missing'), str(home / 'not-executable')):
                with self.subTest(value=value), mock.patch.dict(os.environ, {'OHOS_SIGN_TOOL': value}):
                    with self.assertRaisesRegex(ValueError, 'OHOS_SIGN_TOOL'):
                        sign_tool.find_sign_tool()

    def test_device_signer_runs_the_trusted_tool_directly(self):
        tool = self.directory / 'binary-sign-tool'
        tool.write_bytes(b'#!tool')
        tool.chmod(0o755)
        signer = sign_tool.DeviceSigner(tool)
        self.addCleanup(signer.close)
        self.assertEqual(sign_tool.SIGN_TOOL, 'binary-sign-tool')
        self.assertEqual((signer.cmd, signer.tool, signer.directory), ([str(tool.resolve())], tool.resolve(), signer.work))
        self.assertNotIn('bwrap', signer.cmd)
        self.assertTrue(signer.work.is_dir())
        for bad in (self.directory / 'missing', self.directory):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'signing tool'):
                sign_tool.DeviceSigner(bad)
        # The argument order verified on the device; [Warn] compare_elf lines accompany success.
        # The tool sees a minimal environment: nothing else of the parent's is inherited.
        arguments = ('sign', '-inFile', 'in.bin', '-outFile', 'out.bin', '-selfSign', '1')
        self.assertEqual(sign_tool.DeviceSigner.SIGN_ARGUMENTS, arguments)
        environment = mock.patch.dict(os.environ, {'PATH': '/p', 'HOME': '/h', 'TZ': 'UTC', 'LLD_AUTOSIGN': '1',
                                                    'SECRET': 'x'}, clear=True)
        with environment, mock.patch.object(sign_tool.subprocess, 'run',
                                            return_value=mock.Mock(returncode=0, stdout=SIGN_OUTPUT, stderr='')) as run:
            self.assertIn('write code sign data success', signer._run(MODULE, *arguments))
        run.assert_called_once_with([str(tool.resolve()), *arguments], capture_output=True, text=True, timeout=120,
                                    cwd=signer.work, env={'PATH': '/p', 'HOME': '/h', 'TZ': 'UTC'})
        failed = mock.Mock(returncode=1, stdout='', stderr='boom')
        with mock.patch.object(sign_tool.subprocess, 'run', return_value=failed):
            with self.assertRaisesRegex(ValueError, 'binary-sign-tool sign failed: boom'):
                signer._run(MODULE, *arguments)

    def test_rejects_non_native_before_processing(self):
        fake_os = mock.Mock(sysname='other', machine='aarch64')
        with mock.patch.object(repro.os, 'uname', return_value=fake_os):
            with self.assertRaisesRegex(ValueError, 'HarmonyOS'):
                repro.finalize_native(self.directory / 'missing.whl', PORT, False)

    def test_invalid_timestamp_does_not_replace_input(self):
        wheel = sample(self.directory)
        original = wheel.read_bytes()
        for value in ('-1', '0', '315532799', '4354819200', 'now'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'SOURCE_DATE_EPOCH': value}):
                with self.assertRaisesRegex(ValueError, 'SOURCE_DATE_EPOCH'):
                    self.finalize(wheel)
                self.assertEqual(wheel.read_bytes(), original)

    def test_rejects_bad_inputs_without_repair(self):
        for index, kwargs in enumerate((
            {'tag': 'cp312-cp312-manylinux_2_28_aarch64'},
            {'extra': {ROOT_INFO + 'WHEEL': b'Wheel-Version: 1.0\nTag: py3-none-any\n'}},
            {'extra': {ROOT_INFO + 'RECORD.jws': b'signed'}},
            {'extra': {'../escape': b'outside'}},
            {'extra': {MODULE: elf(machine=62)}},
            {'extra': {'aiocsv/tool': elf(section=b'.note.other')}},
            {'extra': {MODULE: elf(section=b'.note.other')}},
            {'extra': {MODULE: b'not ELF'}},
            {'link': True}, {'bad_record': True},
        )):
            with self.subTest(index=index):
                work = self.directory / str(index)
                wheel = sample(work, **kwargs)
                original = wheel.read_bytes()
                with self.assertRaises(ValueError):
                    self.finalize(wheel)
                self.assertEqual(wheel.read_bytes(), original)
                self.assertFalse((work / 'dist-raw').exists())

    def test_native_alias_needs_matching_declaration_and_platform(self):
        wheel = sample(self.directory, tag='cp312-cp312-ohos_arm64')
        port = dict(PORT, retag_from='ohos_arm64')
        with mock.patch.object(repro.sysconfig, 'get_platform', return_value='other-arm64'):
            with self.assertRaises(ValueError):
                self.finalize(wheel, port)
        with mock.patch.object(repro.sysconfig, 'get_platform', return_value='ohos-arm64'):
            with self.assertRaises(ValueError):
                self.finalize(wheel)
            result = self.finalize(wheel, port)
        self.assertEqual(result.name, WHEEL)
        self.assertFalse(wheel.exists())
        self.assertTrue((self.directory / 'dist-raw' / wheel.name).is_file())
        with zipfile.ZipFile(result) as archive:
            self.assertIn('Tag: ' + TAG, archive.read(ROOT_INFO + 'WHEEL').decode())

    def test_no_overwrite_or_ambiguous_dist(self):
        wheel = sample(self.directory)
        other = wheel.parent / 'other.whl'
        other.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            self.finalize(wheel)
        other.unlink()
        raw = self.directory / 'dist-raw'
        raw.mkdir()
        (raw / wheel.name).write_bytes(b'prior evidence')
        with self.assertRaises(FileExistsError):
            self.finalize(wheel)
        self.assertEqual((raw / wheel.name).read_bytes(), b'prior evidence')
        self.assertTrue(wheel.exists())

    def test_rename_refused_falls_back_to_verified_copy(self):
        # The device's user storage refuses rename; the move becomes an exclusive, verified copy.
        denied = (PermissionError(errno.EPERM, 'Operation not permitted'),
                  OSError(errno.EXDEV, 'Invalid cross-device link'), OSError(errno.EACCES, 'Permission denied'))
        for index, error in enumerate(denied):
            with self.subTest(errno=error.errno):
                work = self.directory / str(index)
                wheel = sample(work)
                before = wheel.read_bytes()
                with mock.patch.object(Path, 'rename', side_effect=error):
                    result, signer, *_ = self.finalize_signed(wheel)
                # The normalized wheel has the backend's file name, so `wheel` is now the result.
                self.assertEqual((work / 'dist-raw' / wheel.name).read_bytes(), before)
                self.assertEqual(list((work / 'dist').iterdir()), [wheel])  # No temporary file left.
                self.assertEqual(sorted(p.name for p in result.parent.iterdir()), [WHEEL, 'sign-record.json'])
                self.assertEqual(signer.signed, [MODULE])
                with zipfile.ZipFile(result) as archive:
                    self.assertEqual(archive.read(MODULE), elf() + MARKER)
        # Other failures are not papered over: the raw wheel stays where the backend wrote it.
        wheel = sample(self.directory / 'other')
        before = wheel.read_bytes()
        with mock.patch.object(Path, 'rename', side_effect=OSError(errno.ENOSPC, 'No space left on device')):
            with self.assertRaisesRegex(OSError, 'No space left'):
                self.finalize(wheel)
        self.assertEqual(wheel.read_bytes(), before)

    def test_move_copies_verifies_and_never_replaces(self):
        source, fresh, taken = (self.directory / name for name in ('source', 'fresh', 'taken'))
        source.write_bytes(b'new')
        taken.write_bytes(b'previous')
        source.chmod(0o640)
        denied = mock.patch.object(Path, 'rename', side_effect=PermissionError(errno.EPERM, 'Operation not permitted'))
        with denied:
            with self.assertRaises(FileExistsError):  # An existing target is never replaced.
                repro._move(source, taken)
            self.assertEqual((taken.read_bytes(), source.read_bytes()), (b'previous', b'new'))
            real_read = Path.read_bytes

            def corrupt(path):
                data = real_read(path)
                return data + b'x' if path == fresh else data  # The copy reads back wrong.

            with mock.patch.object(Path, 'read_bytes', autospec=True, side_effect=corrupt):
                with self.assertRaisesRegex(ValueError, 'differs'):
                    repro._move(source, fresh)
            self.assertFalse(fresh.exists())  # The failed copy is removed; the source stays.
            self.assertEqual(source.read_bytes(), b'new')
            repro._move(source, fresh)
        self.assertFalse(source.exists())
        self.assertEqual((fresh.read_bytes(), stat.S_IMODE(fresh.stat().st_mode)), (b'new', 0o640))

    def test_metadata_fix_inserts_content_type_like_the_old_scripts(self):
        member = ROOT_INFO + 'METADATA'
        text = b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: Async CSV\n\nBody\n'
        source = self.metadata_source('src', {'README.rst': b'arc4\n', 'PKG-INFO': b'Metadata-Version: 2.1\n'})
        outputs = []
        for index in range(2):  # The same inputs give the same bytes, RECORD included.
            report = {}
            result = self.finalize(self.metadata_wheel(self.directory / f'build{index}', text), source=source, report=report)
            outputs.append(result.read_bytes())
            self.assertEqual(report, {'metadata_fix': {
                'member': member, 'inserted': 'Description-Content-Type: text/x-rst', 'source': 'README.rst'}})
            with zipfile.ZipFile(result) as archive:
                # Exactly the old scripts' replacement: right before the first Summary:.
                self.assertEqual(archive.read(member),
                                 text.replace(b'Summary:', b'Description-Content-Type: text/x-rst\nSummary:', 1))
                rows = {name: (digest, size) for name, digest, size in csv.reader(io.StringIO(archive.read(RECORD).decode()))}
                self.assertEqual(rows[member], field(archive.read(member)))  # RECORD was rebuilt afterwards.
                self.assertEqual(rows[MODULE], field(elf()))
        self.assertEqual(*outputs)

    def test_metadata_fix_takes_the_type_from_pkg_info_then_the_readme_suffix(self):
        text = b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: S\n\nBody\n'
        cases = (({'PKG-INFO': b'Metadata-Version: 2.1\nDescription-Content-Type: text/markdown; charset=UTF-8\n',
                   'README.rst': b'x'}, 'text/markdown; charset=UTF-8', 'PKG-INFO'),
                 ({'README.md': b'x'}, 'text/markdown', 'README.md'),
                 ({'readme.MARKDOWN': b'x'}, 'text/markdown', 'readme.MARKDOWN'),
                 ({'README.txt': b'x'}, 'text/plain', 'README.txt'),
                 ({'PKG-INFO': b'Metadata-Version: 2.1\n', 'README': b'x', 'README.rst': b'x'}, 'text/x-rst', 'README.rst'))
        for index, (files, kind, origin) in enumerate(cases):
            with self.subTest(files=sorted(files)):
                report = {}
                result = self.finalize(self.metadata_wheel(self.directory / str(index), text),
                                       source=self.metadata_source(f'src{index}', files), report=report)
                self.assertEqual(report['metadata_fix'], {'member': ROOT_INFO + 'METADATA',
                                                          'inserted': f'Description-Content-Type: {kind}', 'source': origin})
                with zipfile.ZipFile(result) as archive:
                    self.assertEqual(archive.read(ROOT_INFO + 'METADATA'),
                                     text.replace(b'Summary:', f'Description-Content-Type: {kind}\nSummary:'.encode(), 1))

    def test_metadata_fix_without_summary_inserts_after_the_header_fields(self):
        text = b'Metadata-Version: 2.1\nName: aiocsv\r\nVersion: 1.4.1\r\n\r\nBody\r\n'
        source = self.metadata_source('src', {'README.rst': b'x'})
        result = self.finalize(self.metadata_wheel(self.directory, text), source=source)
        with zipfile.ZipFile(result) as archive:
            self.assertEqual(archive.read(ROOT_INFO + 'METADATA'),
                             b'Metadata-Version: 2.1\nName: aiocsv\r\nVersion: 1.4.1\r\n'
                             b'Description-Content-Type: text/x-rst\r\n\r\nBody\r\n')

    def test_metadata_fix_leaves_metadata_alone_when_unneeded_or_undecidable(self):
        member = ROOT_INFO + 'METADATA'
        text = b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: S\n\nBody\n'
        readme = {'README.rst': b'x'}
        cases = (('already typed', text.replace(b'Summary:', b'Description-Content-Type: text/plain\nSummary:', 1), readme, None),
                 ('no body', b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: S\n', readme, None),
                 ('blank body', b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: S\n\n   \n', readme, None),
                 ('no evidence', text, {'README': b'x', 'notes.rst': b'x'}, 'no README with a known suffix'),
                 ('ambiguous', text, {'README.rst': b'x', 'README.md': b'x'}, 'ambiguous README suffixes'))
        for index, (label, original, files, reason) in enumerate(cases):
            with self.subTest(case=label):
                report = {}
                result = self.finalize(self.metadata_wheel(self.directory / str(index), original),
                                       source=self.metadata_source(f'src{index}', files), report=report)
                with zipfile.ZipFile(result) as archive:
                    self.assertEqual(archive.read(member), original)
                if reason is None:
                    self.assertIsNone(report['metadata_fix'])
                else:
                    fix = report['metadata_fix']
                    self.assertEqual((fix['member'], fix['inserted']), (member, None))
                    self.assertIn(reason, fix['reason'])
        # Without a source directory the patch is not attempted at all.
        report = {}
        result = self.finalize(self.metadata_wheel(self.directory / 'no-source', text), report=report)
        self.assertIsNone(report['metadata_fix'])
        with zipfile.ZipFile(result) as archive:
            self.assertEqual(archive.read(member), text)

    def test_metadata_fix_reaches_the_signed_copy(self):
        text = b'Metadata-Version: 2.1\nName: aiocsv\nVersion: 1.4.1\nSummary: S\n\nBody\n'
        report = {}
        result, *_ = self.finalize_signed(self.metadata_wheel(self.directory, text),
                                          source=self.metadata_source('src', {'README.rst': b'x'}), report=report)
        self.assertEqual(report['metadata_fix']['source'], 'README.rst')
        with zipfile.ZipFile(result) as archive:
            self.assertIn(b'Description-Content-Type: text/x-rst\nSummary: S', archive.read(ROOT_INFO + 'METADATA'))
            rows = {name: (digest, size) for name, digest, size in csv.reader(io.StringIO(archive.read(RECORD).decode()))}
            self.assertEqual(rows[ROOT_INFO + 'METADATA'], field(archive.read(ROOT_INFO + 'METADATA')))


if __name__ == '__main__':
    unittest.main()

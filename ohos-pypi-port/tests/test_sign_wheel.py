"""Tests for tools/sign_wheel.py. Run from the repository root:

    python -I -m unittest discover -s tests
"""
import csv
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('sign_wheel', ROOT / 'tools/sign_wheel.py')
sign_wheel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sign_wheel)

TAG = 'cp312-cp312-ohos_aarch64'
NAME = 'demo-1.0-cp312-cp312-ohos_aarch64.whl'
RECORD = 'demo-1.0.dist-info/RECORD'
MODULE = 'demo/mod.cpython-312-aarch64-linux-ohos.so'
TOOL = 'demo/sqlite3_tool'  # APSW ships ELF tools without a file extension.


def elf(machine=183):
    return b'\x7fELF\x02\x01' + bytes(12) + machine.to_bytes(2, 'little') + bytes(8)


class FakeSigner:
    """Stands in for the SDK tool: appends a marker and reports the state like display-sign does."""

    marker = b'//development-self-signature'
    fail = False
    calls = 0

    def display(self, data, name):
        state = 'self-sign' if data.endswith(self.marker) else 'not found'
        return f'INFO - code signature is {state}'

    def sign(self, data, name):
        self.calls += 1
        if self.fail:
            raise ValueError('simulated signing failure')
        return data + self.marker


def sample_files(machine=183, tag=TAG):
    return {MODULE: elf(machine), TOOL: elf(machine), 'demo/__init__.py': b'',
            'demo-1.0.dist-info/WHEEL': f'Wheel-Version: 1.0\nTag: {tag}\n'.encode(),
            'demo-1.0.dist-info/METADATA': b'Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n'}


def make_record(files):
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    for name, data in files.items():
        if not name.endswith('/'):
            writer.writerow((name, sign_wheel.record_field(data), len(data)))
    writer.writerow((RECORD, '', ''))
    return buffer.getvalue()


def write_wheel(path, files, record=None):
    """Write a wheel, optionally substituting a malformed or stale RECORD."""
    files = {**files, RECORD: make_record(files) if record is None else record}
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.external_attr, info.compress_type = 0o100775 << 16, zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return path


class SignWheelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'signed'
        self.files = sample_files()
        self.wheel = write_wheel(self.root / NAME, self.files)

    def assert_refused(self, wheel, message):
        with self.assertRaisesRegex(ValueError, message):
            sign_wheel.sign_wheel(wheel, self.out, FakeSigner())
        self.assertFalse(self.out.exists(), 'refused input must not create output')

    def test_signs_every_elf_and_rewrites_record(self):
        signer = FakeSigner()
        target = sign_wheel.sign_wheel(self.wheel, self.out, signer)
        self.assertEqual(signer.calls, 2)  # The nameless tool is signed as well.
        infos, contents, _ = sign_wheel.load(target)
        self.assertEqual([info.filename for info in infos], list(self.files) + [RECORD])
        self.assertTrue(all(info.external_attr == 0o100775 << 16 for info in infos), 'member modes changed')
        for name, data in self.files.items():
            expected = data + signer.marker if data.startswith(b'\x7fELF') else data
            self.assertEqual(contents[name], expected, name)
        record = contents[RECORD].decode()
        for name in (MODULE, TOOL):
            signed = self.files[name] + signer.marker
            self.assertIn(f'{name},{sign_wheel.record_field(signed)},{len(signed)}\n', record)
        self.assertIn(f'demo/__init__.py,{sign_wheel.record_field(b"")},0\n', record)
        with zipfile.ZipFile(self.wheel) as archive:  # The input wheel is left untouched.
            self.assertEqual(archive.read(MODULE), self.files[MODULE])
        mask = os.umask(0)
        os.umask(mask)
        self.assertEqual(target.stat().st_mode & 0o777, 0o666 & ~mask)

    def test_record_quotes_elf_and_non_elf_names(self):
        binary, text = 'demo/a,b', 'demo/"hello,world".txt'
        files = {**self.files, binary: elf(), text: b'unchanged'}
        target = sign_wheel.sign_wheel(write_wheel(self.wheel, files), self.out, FakeSigner())
        with zipfile.ZipFile(target) as archive:
            rows = list(csv.reader(io.StringIO(archive.read(RECORD).decode(), newline=''), strict=True))
            self.assertEqual(archive.read(binary), elf() + FakeSigner.marker)
            self.assertEqual(archive.read(text), files[text])
            self.assertEqual(rows, [[name, sign_wheel.record_field(archive.read(name)), str(len(archive.read(name)))]
                                    for name in files] + [[RECORD, '', '']])

    def test_refuses_malformed_or_duplicate_record_rows(self):
        prefix = make_record(self.files).removesuffix(f'{RECORD},,\r\n')
        for row in ('', f'{RECORD},', f'{RECORD},,,', f'{RECORD},sha256=x,', f'{RECORD},,0',
                    f'{RECORD},,\n{RECORD},,', f'{RECORD},,\n\n', f'{RECORD},,\n"unterminated',
                    f'{RECORD},,\n{MODULE},,', f'{RECORD},,\n,,'):
            with self.subTest(row=row):
                self.assert_refused(write_wheel(self.wheel, self.files, prefix + row), 'RECORD')

    def test_requires_exact_complete_tag_set(self):
        for tag in ('cp311-cp312-ohos_aarch64', 'cp312-abi3-ohos_aarch64', f'{TAG}\nTag: {TAG}',
                    f'{TAG}\nTag: py3-none-any', f'{TAG}\ntag: cp311-abi3-ohos_aarch64',
                    f'{TAG}\n\nTag: py3-none-any', f'other {TAG}'):
            with self.subTest(tag=tag):
                self.assert_refused(write_wheel(self.wheel, sample_files(tag=tag)), 'internal wheel tag')
        compressed = self.root / 'demo-1.0-1-py2.py3-none-ohos_aarch64.whl'
        py2, py3 = 'py2-none-ohos_aarch64', 'py3-none-ohos_aarch64'
        self.assert_refused(write_wheel(compressed, sample_files(tag=py2)), 'internal wheel tag')
        sign_wheel.load(write_wheel(compressed, sample_files(tag=f'{py3}\nTag: {py2}')))

    def test_refuses_aliases_and_conflicting_members(self):
        for name in ('demo/./sqlite3_tool', './demo/foo', 'demo//foo', 'demo/../foo', '/foo', 'C:/foo',
                     'demo\\foo', 'demo/foo\nbar', 'demo', TOOL + '/', TOOL + '/child'):
            with self.subTest(name=name):
                self.assert_refused(write_wheel(self.wheel, {**self.files, name: b''}),
                                    'unsafe member path|directory')
        # ZipInfo.filename silently truncates a NUL in the central directory.
        write_wheel(self.wheel, {**self.files, 'demo/file!suffix': b''})
        self.wheel.write_bytes(self.wheel.read_bytes().replace(b'demo/file!suffix', b'demo/file\x00suffix'))
        self.assert_refused(self.wheel, 'unsafe member path')

    def test_refuses_residual_signatures_and_split_metadata(self):
        for suffix in ('.jws', '.p7s'):
            with self.subTest(suffix=suffix):
                files = {**self.files, RECORD + suffix: b'old signature'}
                self.assert_refused(write_wheel(self.wheel, files), 'wheel signature')
                self.assert_refused(write_wheel(self.wheel, files, make_record(self.files)), 'wheel signature')
        files = self.files.copy()
        files['other.dist-info/WHEEL'] = files.pop('demo-1.0.dist-info/WHEEL')
        self.assert_refused(write_wheel(self.wheel, files), 'dist-info')

    def test_refuses_other_platforms(self):
        for name in ('demo-1.0-cp312-cp312-linux_x86_64.whl', 'demo-1.0-py3-none-any.whl'):
            with self.subTest(name=name):
                self.assert_refused(write_wheel(self.root / name, sample_files()), 'only ohos_aarch64')
        mismatch = write_wheel(self.root / 'demo-9.9-cp312-cp312-ohos_aarch64.whl',
                               sample_files(tag='cp312-cp312-linux_x86_64'))
        self.assert_refused(mismatch, 'internal wheel tag')

    def test_refuses_signed_wheel(self):
        marker = FakeSigner.marker
        presigned = {name: data + marker if data.startswith(b'\x7fELF') else data
                     for name, data in sample_files().items()}
        self.assert_refused(write_wheel(self.root / 'demo-2.0-cp312-cp312-ohos_aarch64.whl', presigned),
                            'already signed')

    def test_refuses_wrong_architecture(self):
        wheel = write_wheel(self.root / 'demo-2.0-cp312-cp312-ohos_aarch64.whl', sample_files(machine=62))
        self.assert_refused(wheel, 'not an OHOS ARM64 ELF')

    def test_refuses_broken_archives(self):
        duplicate = self.root / 'demo-3.0-cp312-cp312-ohos_aarch64.whl'
        with zipfile.ZipFile(duplicate, 'w') as archive:
            archive.writestr(MODULE, elf())
            with self.assertWarnsRegex(UserWarning, 'Duplicate name'):
                archive.writestr(MODULE, elf())
        cases = {'duplicate zip entries': duplicate,
                 'unsafe member path': write_wheel(self.root / 'demo-4.0-cp312-cp312-ohos_aarch64.whl', {**self.files, '../evil': b''}),
                 'link member': write_wheel(self.root / 'demo-5.0-cp312-cp312-ohos_aarch64.whl', {**self.files, 'demo/link': b''})}
        link = self.root / 'demo-5.0-cp312-cp312-ohos_aarch64.whl'
        with zipfile.ZipFile(link) as src, zipfile.ZipFile(link.with_suffix('.tmp'), 'w') as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == 'demo/link':
                    info.external_attr = 0o120777 << 16
                dst.writestr(info, data)
        link.with_suffix('.tmp').rename(link)
        changed = {**self.files, 'demo/__init__.py': b'changed after RECORD was written'}
        cases['RECORD mismatch'] = write_wheel(self.root / 'demo-6.0-cp312-cp312-ohos_aarch64.whl', changed,
                                               record=make_record(self.files))
        for message, wheel in cases.items():
            with self.subTest(message=message):
                self.assert_refused(wheel, message)

    def test_failure_leaves_no_output_and_never_overwrites(self):
        target = self.out / NAME
        target.parent.mkdir()
        target.write_bytes(b'existing')
        signer = FakeSigner()
        signer.fail = True
        with self.assertRaisesRegex(ValueError, 'simulated signing failure'):
            sign_wheel.sign_wheel(self.wheel, self.out, signer)
        self.assertEqual([p.name for p in self.out.iterdir()], [NAME])  # No partial file is left behind.
        signer.fail = False
        with self.assertRaisesRegex(ValueError, 'not overwriting'):
            sign_wheel.sign_wheel(self.wheel, self.out, signer)
        self.assertEqual(target.read_bytes(), b'existing')

    def test_publishes_by_exclusive_copy_without_links_or_rename(self):
        # The device's user storage refuses hard links: publication is an exclusive, verified copy.
        with mock.patch.object(os, 'link', side_effect=AssertionError('hard link')), \
                mock.patch.object(os, 'rename', side_effect=AssertionError('rename')), \
                mock.patch.object(Path, 'rename', side_effect=AssertionError('Path.rename')):
            target = sign_wheel.sign_wheel(self.wheel, self.out, FakeSigner())
        self.assertEqual(list(self.out.iterdir()), [self.out / NAME])
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(archive.read(MODULE), self.files[MODULE] + FakeSigner.marker)

    def test_unverified_copy_is_removed(self):
        target, real_read = self.out / NAME, Path.read_bytes

        def corrupt(path):
            data = real_read(path)
            return data + b'x' if path == target else data  # The published file reads back wrong.

        with mock.patch.object(Path, 'read_bytes', autospec=True, side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, 'differs'):
                sign_wheel.sign_wheel(self.wheel, self.out, FakeSigner())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_concurrent_destination_is_preserved(self):
        target, real_open = self.out / NAME, open

        def race(file, mode='r', *args, **kwargs):
            if Path(file) == target and 'x' in mode:  # Another writer wins just before creation.
                target.write_bytes(b'other writer')
            return real_open(file, mode, *args, **kwargs)

        with mock.patch('builtins.open', side_effect=race):
            with self.assertRaisesRegex(ValueError, 'not overwriting'):
                sign_wheel.sign_wheel(self.wheel, self.out, FakeSigner())
        self.assertEqual(list(self.out.iterdir()), [self.out / NAME])
        self.assertEqual((self.out / NAME).read_bytes(), b'other writer')

    def test_check_reads_all_elf_without_signing(self):
        signer = mock.Mock(wraps=FakeSigner())
        for signed in ((), (MODULE,), (TOOL,), (MODULE, TOOL)):
            with self.subTest(signed=signed):
                files = self.files.copy()
                for name in signed:
                    files[name] += FakeSigner.marker
                before = write_wheel(self.wheel, files).read_bytes()
                signer.reset_mock()
                if len(signed) == 2:
                    sign_wheel.check_wheel(self.wheel, signer)
                else:
                    with self.assertRaisesRegex(ValueError, 'self-signature not confirmed'):
                        sign_wheel.check_wheel(self.wheel, signer)
                self.assertEqual(signer.display.call_args_list, [mock.call(files[n], n) for n in (MODULE, TOOL)])
                signer.sign.assert_not_called()
                self.assertEqual(self.wheel.read_bytes(), before)
                self.assertEqual(list(self.root.iterdir()), [self.wheel])

    def test_check_rejects_unknown_or_conflicting_success_output(self):
        signer = mock.Mock()
        for output in ('', 'INFO - success', 'code signature is self-signed', 'code signature is release',
                       'not code signature is self-sign', 'ERROR - code signature is self-sign',
                       f'{sign_wheel.SELF_SIGNED}\n{sign_wheel.UNSIGNED}'):
            with self.subTest(output=output):
                signer.display.return_value = output
                with self.assertRaisesRegex(ValueError, 'self-signature not confirmed'):
                    sign_wheel.check_wheel(self.wheel, signer)
                with self.assertRaisesRegex(ValueError, 'already signed or unknown state'):
                    sign_wheel.sign_wheel(self.wheel, self.out, signer)
        signer.sign.assert_not_called()

    def test_check_validates_wheel_before_sdk(self):
        signer = mock.Mock()
        for files, error in ((sample_files(machine=62), 'not an OHOS ARM64 ELF'),
                             (sample_files(tag='py3-none-any'), 'internal wheel tag'),
                             ({**self.files, MODULE: b'', TOOL: b''}, 'no ELF member')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                sign_wheel.check_wheel(write_wheel(self.wheel, files), signer)
        with self.assertRaisesRegex(ValueError, 'RECORD'):
            sign_wheel.check_wheel(write_wheel(self.wheel, self.files, ''), signer)
        signer.display.assert_not_called()

    def test_check_cli_requires_exactly_one_mode(self):
        for modes in ([], ['--check', '--out', str(self.out)]):
            with self.subTest(modes=modes):
                result = subprocess.run([sys.executable, '-I', '-B', sign_wheel.__file__, self.wheel,
                                         '--sdk', self.root, *modes], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('--check', result.stderr)

    def test_unconfirmed_signature_leaves_no_output(self):
        class Broken(FakeSigner):
            def sign(self, data, name):
                return data  # Reports success without producing a signature.

        with self.assertRaisesRegex(ValueError, 'self-signature not confirmed'):
            sign_wheel.sign_wheel(self.wheel, self.out, Broken())
        self.assertFalse(self.out.exists())


SDK = Path(os.environ.get('OHOS_NATIVE', str(Path.home() / 'command-line-tools/sdk/default/openharmony/native')))
# Optional real-SDK input: an unsigned OHOS wheel supplied explicitly, never a repository output path.
SAMPLE = Path(os.environ.get('PORTS_TEST_WHEEL', ''))


@unittest.skipUnless(SDK.parent.joinpath('toolchains/lib/binary-sign-tool').is_file() and SAMPLE.is_file()
                     and shutil.which('bwrap'), 'needs the OHOS SDK, bwrap and a built pilot wheel')
class RealSdkTests(unittest.TestCase):
    def test_signs_built_pilot_wheel(self):
        original = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
        signer = sign_wheel.SdkSigner(SDK)
        self.addCleanup(signer.close)
        with tempfile.TemporaryDirectory() as tmp:
            target = sign_wheel.sign_wheel(SAMPLE, Path(tmp), signer)
            _, contents, _ = sign_wheel.load(target)  # RECORD and layout of the result are consistent.
            elves = [name for name, data in contents.items() if data.startswith(b'\x7fELF')]
            self.assertTrue(elves)
            for name in elves:
                self.assertIn(sign_wheel.SELF_SIGNED, signer.display(contents[name], name))
            for wheel, code, message in ((target, 0, 'release signatures not verified'),
                                         (SAMPLE, 1, 'self-signature not confirmed')):
                with self.subTest(wheel=wheel):
                    result = subprocess.run([sys.executable, '-I', '-B', sign_wheel.__file__, '--check', wheel,
                                             '--sdk', SDK], capture_output=True, text=True)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertIn(message, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(SAMPLE.read_bytes()).hexdigest(), original)


if __name__ == '__main__':
    unittest.main()

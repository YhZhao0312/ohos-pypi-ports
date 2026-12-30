"""Run with python -I -m unittest discover -s tests -p test_audit.py."""
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from common.audit import audit


PORT = {'name': 'Demo-Pkg', 'version': '1.0', 'platform_tag': 'ohos_aarch64'}
CROSS = 'cp312-cp312-ohos_aarch64'
HOST = 'cp312-cp312-linux_x86_64'
DIST = 'demo_pkg-1.0.dist-info'
METADATA = DIST + '/METADATA'
WHEEL = DIST + '/WHEEL'
RECORD = DIST + '/RECORD'
MODULE = 'demo_pkg/mod.cpython-312-aarch64-linux-ohos.so'
HOST_MODULE = 'demo_pkg/mod.cpython-312-x86_64-linux-gnu.so'
TOOL = 'demo_pkg/sqlite3_tool'


def elf(machine=183):
    return b'\x7fELF\x02\x01' + bytes(12) + machine.to_bytes(2, 'little') + bytes(44)


def sample(cross=True):
    binary = elf(183 if cross else 62)
    return {MODULE if cross else HOST_MODULE: binary, TOOL: binary, 'demo_pkg/plugin.so': binary,
            'demo_pkg/__init__.py': b'', METADATA: b'Metadata-Version: 2.4\nName: demo.pkg\nVersion: 1.0\n',
            WHEEL: f'Wheel-Version: 1.0\nTag: {CROSS if cross else HOST}\n'.encode()}


def record_rows(files):
    rows = []
    for name, data in files.items():
        if not name.endswith('/'):
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
            rows.append([name, 'sha256=' + digest, str(len(data))])
    return rows + [[RECORD, '', '']]


def as_csv(rows):
    text = io.StringIO(newline='')
    csv.writer(text).writerows(rows)
    return text.getvalue().encode()


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, files, filename=f'demo_pkg-1.0-{CROSS}.whl', record=None):
        wheel = self.root / filename
        with zipfile.ZipFile(wheel, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
            archive.writestr(RECORD, as_csv(record_rows(files)) if record is None else record)
        return wheel

    def test_summary_for_both_targets(self):
        for cross, tag, module, machine in ((True, CROSS, MODULE, 183), (False, HOST, HOST_MODULE, 62)):
            with self.subTest(tag=tag):
                files = sample(cross)
                files['demo_pkg/'] = b''
                files['demo_pkg/"hello,世界".txt'] = b'quoted path'
                files[TOOL] += b'//appended signature'
                wheel = self.write(files, f'demo_pkg-1.0-1-{tag}.whl')
                original = wheel.read_bytes()
                result = audit(wheel, PORT, cross)
                self.assertEqual(json.loads(json.dumps(result)), result)
                self.assertEqual(result['sha256'], hashlib.sha256(original).hexdigest())
                self.assertEqual(result['elf_count'], 3)
                self.assertEqual(result['modules'], [module])
                self.assertEqual((result['tag'], result['machine']), (tag, machine))
                self.assertEqual(wheel.read_bytes(), original)

    def test_filename_and_recipe(self):
        for prefix in ('other-1.0', 'demo_pkg-2.0', 'demo_pkg-invalid', 'demo_pkg-1.0-notabuild',
                       'demo_pkg-1.0-1 bad', 'demo_pkg-1.0-1-extra'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                audit(self.write(sample(), f'{prefix}-{CROSS}.whl'), PORT, True)
        wheel = self.write(sample())
        for key, value in [('name', 'other'), ('version', '1.1'), ('platform_tag', 'linux_x86_64')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                audit(wheel, {**PORT, key: value}, True)

    def test_metadata_identity_and_duplicate_headers(self):
        for fields in ('Name: other\nVersion: 1.0', 'Name: demo-pkg\nVersion: 1.1', 'Name: demo-pkg',
                       'Version: 1.0', 'Name: demo-pkg\nVersion: invalid', 'Name: demo-pkg\n\nVersion: 1.0',
                       'Name: demo-pkg\nName: demo-pkg\nVersion: 1.0', 'Name: demo-pkg\nVersion: 1.0\nversion: 2'):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                audit(self.write({**sample(), METADATA: fields.encode()}), PORT, True)

    def test_single_matching_dist_info(self):
        wheel = self.root / f'demo_pkg-1.0-{CROSS}.whl'
        for field in (METADATA, WHEEL, RECORD):
            with zipfile.ZipFile(wheel, 'w') as archive:
                for name, data in {**sample(), RECORD: b''}.items():
                    if name != field:
                        archive.writestr(name, data)
            with self.subTest(missing=field), self.assertRaisesRegex(ValueError, 'dist-info'):
                audit(wheel, PORT, True)
        for extra in ('other-1.dist-info/WHEEL', 'other.dist-info/', 'pkg/' + METADATA):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, 'dist-info'):
                audit(self.write({**sample(), extra: b''}), PORT, True)
        files = {name.replace(DIST, 'demo_pkg-2.0.dist-info'): data for name, data in sample().items()}
        with self.assertRaisesRegex(ValueError, 'dist-info'):
            audit(self.write(files), PORT, True)

    def test_filename_and_internal_tags_are_exact(self):
        for tag in (HOST, 'cp311-cp312-ohos_aarch64', 'cp312-abi3-ohos_aarch64',
                    'cp312.cp312-cp312-ohos_aarch64', 'cp312-cp312-ohos_aarch64.linux_x86_64'):
            with self.subTest(filename=tag), self.assertRaisesRegex(ValueError, 'wheel tag'):
                audit(self.write(sample(), f'demo_pkg-1.0-{tag}.whl'), PORT, True)
        for fields in ('', f'Tag: {HOST}', f'Tag: {CROSS}\nTag: {CROSS}', f'Tag: {CROSS}\ntag: py3-none-any',
                       f'Tag: other {CROSS}', f'\nTag: {CROSS}', f'Tag: {CROSS}\n\nTag: {HOST}'):
            with self.subTest(headers=fields), self.assertRaisesRegex(ValueError, 'internal wheel tag'):
                audit(self.write({**sample(), WHEEL: f'Wheel-Version: 1.0\n{fields}'.encode()}), PORT, True)

    def test_no_fallback_or_false_module_in_directory_name(self):
        files = sample()
        del files[MODULE]
        files['dir.cpython-312-aarch64-linux-ohos.so/tool'] = elf()
        with self.assertRaisesRegex(ValueError, 'no native extension'):
            audit(self.write(files), PORT, True)

    def test_wrong_suffix_even_alongside_a_valid_module(self):
        for cross, tag, bad_name in ((False, HOST, MODULE), (True, CROSS, HOST_MODULE),
                                     (True, CROSS, MODULE.replace('312', '311')), (True, CROSS, 'mod.abi3.so'),
                                     (True, CROSS, MODULE + '.bak'), (True, CROSS, MODULE.replace('mod.', '.'))):
            files = {**sample(cross), bad_name: elf(183 if cross else 62)}
            with self.subTest(name=bad_name), self.assertRaisesRegex(ValueError, 'ABI suffix'):
                audit(self.write(files, f'demo_pkg-1.0-{tag}.whl'), PORT, cross)

    def test_every_elf_and_shared_library(self):
        for name, data in ((MODULE, elf(62)), (TOOL, elf(62)), ('data.bin', elf(62)), ('bad.so', b'text'),
                           (TOOL, elf()[:19]), (TOOL, b'\x7fELF\x01\x01' + elf()[6:]),
                           (TOOL, b'\x7fELF\x02\x02' + elf()[6:])):
            with self.subTest(name=name, header=data[:20]), self.assertRaisesRegex(ValueError, 'ELF architecture'):
                audit(self.write({**sample(), name: data}), PORT, True)
        with self.assertRaisesRegex(ValueError, 'ELF architecture'):
            audit(self.write({**sample(False), TOOL: elf()}, f'demo_pkg-1.0-{HOST}.whl'), PORT, False)

    def test_record_requires_exact_coverage_and_strict_csv(self):
        files = sample()
        rows = record_rows(files)
        for invalid in (rows[1:], rows[:-1], rows + rows[:1], rows + rows[-1:], rows + [[]],
                        rows + [['extra', '', '']], rows + [['../escape', '', '']],
                        [[f'./{MODULE}', *rows[0][1:]], *rows[1:]], [rows[0][:2], *rows[1:]],
                        [rows[0] + [''], *rows[1:]], rows[:-1] + [[RECORD, 'sha256=x', '']],
                        rows[:-1] + [[RECORD, '', '0']]):
            with self.subTest(rows=invalid), self.assertRaisesRegex(ValueError, 'RECORD'):
                audit(self.write(files, record=as_csv(invalid)), PORT, True)
        with self.assertRaisesRegex(ValueError, 'RECORD CSV'):
            audit(self.write(files, record=as_csv(rows) + b'"unfinished'), PORT, True)

    def test_record_checks_hash_and_size_of_every_file(self):
        files = sample()
        for index, name in enumerate(files):
            for field, value in ((1, ''), (1, 'sha256=wrong'), (2, ''), (2, '999')):
                rows = record_rows(files)
                rows[index][field] = value
                with self.subTest(name=name, field=field, value=value), self.assertRaisesRegex(ValueError, 'RECORD mismatch'):
                    audit(self.write(files, record=as_csv(rows)), PORT, True)
        stale = as_csv(record_rows(files))
        files[TOOL] += b'changed after hashing'
        with self.assertRaisesRegex(ValueError, 'RECORD mismatch'):
            audit(self.write(files, record=stale), PORT, True)

    def test_unsafe_paths_and_conflicts(self):
        for name in ('../escape', '/abs', 'C:/drive', 'C:relative', 'a\\b', './a', 'a/../b', 'a/./b', 'a//b',
                     'a\nb', 'demo_pkg', TOOL + '/', TOOL + '/child'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'unsafe member path|directory'):
                audit(self.write({**sample(), name: b''}), PORT, True)
        wheel = self.write({**sample(), 'a!hidden': b''})
        wheel.write_bytes(wheel.read_bytes().replace(b'a!hidden', b'a\x00hidden'))
        with self.assertRaisesRegex(ValueError, 'unsafe member path'):
            audit(wheel, PORT, True)

    def test_directory_header_must_match_central_directory(self):
        wheel = self.write({**sample(), 'empty/': b''})
        wheel.write_bytes(wheel.read_bytes().replace(b'empty/', b'../xx/', 1))
        with self.assertRaisesRegex(ValueError, 'invalid wheel ZIP'):
            audit(wheel, PORT, True)

    def test_duplicate_and_special_members(self):
        wheel = self.write(sample())
        with warnings.catch_warnings(), zipfile.ZipFile(wheel, 'a') as archive:
            warnings.simplefilter('ignore', UserWarning)
            archive.writestr(MODULE, elf())
        with self.assertRaisesRegex(ValueError, 'duplicate zip'):
            audit(wheel, PORT, True)
        for mode in (0o120777, 0o010644):
            wheel = self.write(sample())
            with zipfile.ZipFile(wheel, 'a') as archive:
                special = zipfile.ZipInfo('demo_pkg/special')
                special.external_attr = mode << 16
                archive.writestr(special, b'target')
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'member type'):
                audit(wheel, PORT, True)


if __name__ == '__main__':
    unittest.main()

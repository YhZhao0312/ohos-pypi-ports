"""Tests for tools/accept.py. Nothing here builds, signs or touches a device.

Each test fabricates a recipe, a synthetic wheel and the local-summary.json that the native
executor is contracted to write, then runs the gate against a mocked subprocess. Run with:
    python -I -m unittest discover -s tests -p test_accept.py
"""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('accept', ROOT / 'tools/accept.py')
accept = importlib.util.module_from_spec(spec)
spec.loader.exec_module(accept)

NAME, VERSION = 'demo', '1.0'
TAG = 'cp312-cp312-ohos_aarch64'
SOURCE_URL = 'https://files.pythonhosted.org/packages/aa/demo-1.0.tar.gz'
SOURCE_BYTES = b'fixture sdist payload\n'
SOURCE_SHA = hashlib.sha256(SOURCE_BYTES).hexdigest()  # the cache must hold bytes with this digest
NATIVE = {'sysname': 'HarmonyOS', 'machine': 'aarch64', 'release': '5.0',
          'python': platform.python_version(), 'executable': sys.executable}


def record_field(data):
    return 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()


def as_bytes(data):
    """Wheel members are bytes; accept str in fixtures for readability and encode as UTF-8."""
    return data.encode('utf-8') if isinstance(data, str) else data


def elf(text=b'\x90' * 16):
    """Minimal ELF64 LE AArch64 with a real section table so elf_sections() can name .text.

    Layout: ELF header | 3 section headers (null, .text, .shstrtab) | string table | .text bytes.
    e_shstrndx = 2 points at the .shstrtab header, as elf_sections() requires (0 < index < shnum).
    """
    text = bytes(text)
    shoff = 64
    shentsize, shnum, shstrndx = 64, 3, 2
    strtab_offset = shoff + shnum * shentsize
    strings = b'\x00.text\x00.shstrtab\x00'
    text_offset = strtab_offset + len(strings)
    header = bytearray(64)
    header[:7] = b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHI', header, 16, 3, 183, 1)     # ET_DYN, EM_AARCH64, EV_CURRENT
    struct.pack_into('<Q', header, 40, shoff)           # e_shoff
    struct.pack_into('<HHH', header, 58, shentsize, shnum, shstrndx)
    table = bytearray()
    table += bytes(64)                                  # index 0: SHT_NULL
    table += struct.pack('<IIQQQQIIQQ', 1, 1, 0, 0, text_offset, len(text), 0, 0, 16, 0)   # .text
    table += struct.pack('<IIQQQQIIQQ', 7, 3, 0, 0, strtab_offset, len(strings), 0, 0, 1, 0)  # .shstrtab
    return bytes(header) + bytes(table) + strings + text


def make_wheel(path, *, text=b'\x90' * 16, mode=0o644, extra=None, executable=()):
    """Write a synthetic ohos wheel. `extra` adds or replaces members (str is encoded as UTF-8);
    `mode` is the default permission; names in `executable` get the executable bit instead."""
    dist = f'{NAME}-{VERSION}.dist-info'
    files = {
        f'{dist}/METADATA': f'Metadata-Version: 2.1\nName: {NAME}\nVersion: {VERSION}\n'.encode(),
        f'{dist}/WHEEL': f'Wheel-Version: 1.0\nTag: {TAG}\nRoot-Is-Purelib: false\n'.encode(),
        f'{NAME}/__init__.py': b'',
        f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so': elf(text),
    }
    files.update(extra or {})
    files = {n: as_bytes(d) for n, d in files.items()}
    record = f'{dist}/RECORD'
    rows = ''.join(f'{n},{record_field(d)},{len(d)}\n' for n, d in sorted(files.items())) + f'{record},,\n'
    files[record] = rows.encode()
    modes = {n: (0o755 if (mode & 0o111 or n in executable) else 0o644) for n in files}
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100000 | modes[name]) << 16
            archive.writestr(info, data)
    return path


SIGNED_MARK = b'self-signed by binary-sign-tool\n'
# What finalize_native() records as signer_info: the binary-sign-tool path and its digest.
SIGNER = {'path': '/opt/sdk/toolchains/lib/binary-sign-tool', 'sha256': 'a1' * 32}
TOOLCHAIN = {'sha256': {'clang': 'c' * 64, 'clang++': 'd' * 64}, 'flags': {'CFLAGS': '-O2'},
             'commands': {'CC': 'clang --target=aarch64-linux-ohos', 'CXX': 'clang++ --target=aarch64-linux-ohos'}}
# A conditional test command as builders/core/plan.py reads it: only the `run` reaches native_tests,
# and only when `when` holds for the runtime.
WHEN_COMMAND = {'when': 'runtime_version < "3.13"', 'run': 'python tests/test_extra.py'}


def elf_digests(path):
    """name -> sha256 for every ELF member of a wheel, the way _write_sign_record() records them."""
    with zipfile.ZipFile(path) as archive:
        return {n: hashlib.sha256(archive.read(n)).hexdigest() for n in archive.namelist()
                if archive.read(n)[:4] == b'\x7fELF'}


def write_summary(work, *, signed_text=None, raw_text=b'\x90' * 16, backend_text=None, metadata=None,
                  members=None, signer=None, **changes):
    """Create dist/, dist-raw/, dist-signed/ and local-summary.json the way the native executor does.

    The self-signed copy always differs from the pre-signature wheel: besides its ELF text it
    carries a marker member, mirroring how signing rewrites every ELF and RECORD. `members` adds
    or replaces members of the normalized dist/ wheel (and of the signed copy). `backend_text`
    and `metadata` shape the backend's own wheel in dist-raw/ (before finalize_native()
    normalizes it); they do not affect the normalized dist/ wheel. dist-signed/sign-record.json
    is derived from the two wheels on disk; `signer` overrides the recorded signer tool.
    """
    name = f'{NAME}-{VERSION}-{TAG}.whl'
    if signed_text is None:
        signed_text = raw_text  # signing keeps the code; the marker below is what changes
    members = dict(members or {})
    (work / 'dist').mkdir()
    (work / 'dist-raw').mkdir()
    (work / 'dist-signed').mkdir()
    raw = make_wheel(work / 'dist' / name, text=raw_text, extra=members)
    make_wheel(work / 'dist-raw' / name, text=backend_text if backend_text is not None else raw_text,
               extra=metadata)
    signed = make_wheel(work / 'dist-signed' / name, text=signed_text,
                        extra={**members, f'{NAME}-{VERSION}.dist-info/codesign.txt': SIGNED_MARK})
    before, after = elf_digests(raw), elf_digests(signed)
    (work / 'dist-signed' / 'sign-record.json').write_text(json.dumps({
        'tool': {**SIGNER, **(signer or {})},
        'elf_members': [{'name': n, 'sha256_before': before[n], 'sha256_after': after[n]} for n in sorted(before)]},
        sort_keys=True), encoding='utf-8')
    raw_sha, signed_sha = accept.sha256_file(raw), accept.sha256_file(signed)
    summary = {
        'unofficial': True, 'device_tested': True, 'kind': 'port', 'mode': 'native',
        'name': NAME, 'version': VERSION, 'runtime': {'version': '3.12.9', 'arch': 'aarch64'},
        'source': {'type': 'sdist', 'url': SOURCE_URL, 'sha256': SOURCE_SHA},
        'wheel': f'dist/{name}', 'audit': {'sha256': raw_sha, 'tag': TAG, 'elf_count': 1},
        'self_signed_wheel': f'dist-signed/{name}', 'signed_audit': {'sha256': signed_sha, 'tag': TAG},
        'native': {'interpreter': {'python': '3.12.9'}, 'toolchain': TOOLCHAIN}, 'patches': [],
        'native_tests': ['python tests/test_demo.py'], 'tested_wheel': f'dist-signed/{name}',
        'tested_sha256': signed_sha, 'test_status': 'passed', 'signing_status': 'self-signed', 'status': 'passed',
    }
    summary.update(changes)
    (work / 'local-summary.json').write_text(json.dumps(summary), encoding='utf-8')
    return summary


class FakeBuild:
    """Stands in for builders/build.py. `outcomes[i]` describes what round i + 1 produces."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, command, **kwargs):
        out = Path(command[command.index('--out') + 1])
        index = len(self.calls)
        self.calls.append({'command': list(command), 'cwd': kwargs.get('cwd'), 'env': dict(kwargs.get('env', {}))})
        outcome = self.outcomes[index] if index < len(self.outcomes) else {'returncode': 1, 'no_work': True}
        if isinstance(outcome, subprocess.CalledProcessError):
            raise outcome
        code = outcome.get('returncode', 0)
        work = None
        if code == 0 and not outcome.get('no_work'):
            work = out / f'demo-{index + 1}'
            work.mkdir()
            if not outcome.get('no_summary'):
                write_summary(work, **outcome.get('summary', {}))
        stdout = f'Work: {work}\nPASS\n' if work else 'build: native execution failed\n'
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr='' if code == 0 else 'boom')


class AcceptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.recipe = self.root / 'archives/d/demo/1.0'
        (self.recipe / 'tests').mkdir(parents=True)
        (self.recipe / 'tests/test_demo.py').write_text('pass\n')
        (self.recipe / 'port.json').write_text(json.dumps({
            'schema_version': 1, 'kind': 'port', 'name': NAME, 'version': VERSION,
            'platform_tag': 'ohos_aarch64',
            'source': {'type': 'sdist', 'url': SOURCE_URL, 'sha256': SOURCE_SHA},
            'patches': [], 'requirements': {'build': ['setuptools'], 'host': [], 'run': []},
            'test': {'commands': ['python tests/test_demo.py']},
            'ecosystem': {'name': 'python', 'backend': 'setuptools', 'abi': 'cp'},
        }))
        self.out = self.root / 'accept-out'
        self.cache = self.root / 'source-cache'
        self.cache.mkdir()
        self.seed_cache(SOURCE_BYTES)
        self.enterContext(mock.patch.object(accept, 'ROOT', self.root))
        # Never replace sys.flags or os.environ wholesale: both are read by the import system and
        # subprocess/tempfile, and a Mock there breaks standard-library imports for every test.
        # The suite runs under `python -I`, which is exactly what native_environment() requires.
        self.assertEqual(sys.flags.isolated, 1, 'run these tests with python -I')
        # Keep HOME/TMPDIR (tempfile already created this test's directory) but drop the operator
        # inputs run_round() may forward to the build, so the gate's environment does not depend
        # on the host. One patch.dict snapshots and restores everything touched below.
        self.enterContext(mock.patch.dict(os.environ, {'PATH': '/usr/bin'}))
        for variable in ('OHOS_NATIVE', 'OHOS_NATIVE_LLVM', 'OHOS_NATIVE_SYSROOT', 'OHOS_NATIVE_LIBPYTHON',
                         'OHOS_SIGN_TOOL'):
            os.environ.pop(variable, None)
        self.real_native_environment = accept.native_environment
        self.enterContext(mock.patch.object(accept, 'native_environment', return_value=NATIVE))
        self.enterContext(mock.patch.object(accept, 'environment_evidence', return_value={'interpreter': NATIVE}))
        self.build = self.enterContext(mock.patch.object(accept.subprocess, 'run'))

    def seed_cache(self, data):
        entry = self.cache / SOURCE_SHA / 'data'
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_bytes(data)

    def run_gate(self, outcomes, **kwargs):
        fake = FakeBuild(outcomes)
        self.build.side_effect = fake
        with mock.patch.object(accept.subprocess, 'run', fake):
            report = accept.accept(self.recipe, kwargs.pop('out', self.out), kwargs.pop('source_cache', self.cache),
                                   **kwargs)
        return report, fake

    def test_identical_rounds_pass(self):
        report, fake = self.run_gate([{}, {}])
        self.assertEqual(report['status'], 'passed', report['failure'])
        self.assertIsNone(report['failure'])
        self.assertFalse(report['official'])
        self.assertEqual(len(fake.calls), 2)
        for index, call in enumerate(fake.calls, 1):
            self.assertEqual(call['command'][2:], [str(self.root / 'builders/build.py'), str(self.recipe),
                                                   '--mode', 'native', '--self-sign', '--out', str(self.out / f'round-{index}')])
            self.assertEqual(call['env']['SOURCE_DATE_EPOCH'], '315532800')
            self.assertEqual(call['env']['PYTHONHASHSEED'], '0')
            self.assertEqual(call['env']['LC_ALL'], 'C.UTF-8')
            self.assertNotIn('CC', call['env'])
        # The whitelist is asserted from the module constants: report['environment'] is mocked
        # in setUp(), so the report carries no environment_whitelist key here.
        self.assertEqual(set(accept.PASS_ENV),
                         {'HOME', 'PATH', 'TMPDIR', 'OHOS_NATIVE_LLVM', 'OHOS_NATIVE_SYSROOT',
                          'OHOS_NATIVE_LIBPYTHON', 'OHOS_SIGN_TOOL'})
        self.assertEqual(accept.REPRO_ENV, {'SOURCE_DATE_EPOCH': '315532800', 'PYTHONHASHSEED': '0',
                                            'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'TZ': 'UTC'})
        first, second = report['rounds']
        self.assertEqual([r['round'] for r in report['rounds']], ['round-1', 'round-2'])
        self.assertNotEqual(first['work'], second['work'])
        self.assertNotEqual(first['artifacts']['wheel']['sha256'], first['artifacts']['self_signed_wheel']['sha256'])
        self.assertEqual(first['artifacts']['wheel']['sha256'], second['artifacts']['wheel']['sha256'])
        comparison = report['comparison']
        self.assertEqual((comparison['baseline'], comparison['equal'], comparison['mismatched_rounds']),
                         ('round-1', True, []))
        self.assertEqual(comparison['rounds']['round-2']['differences'], [])
        self.assertEqual(comparison['rounds']['round-2']['record_differences'], [])
        # Each round records the signer and the ELF signing digests, cross-checked with its wheels.
        signed = first['sign_record']
        self.assertEqual(signed['tool'], SIGNER)
        self.assertEqual(signed['elf_members'], [{
            'name': f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so',
            'sha256_before': first['artifacts']['wheel']['inspection']['members'][f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so'],
            'sha256_after': first['artifacts']['self_signed_wheel']['inspection']['members'][f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so']}])
        self.assertEqual(signed, second['sign_record'])
        self.assertEqual(comparison['rounds']['round-2']['sign_record'], {'round-1': signed, 'round-2': signed})
        self.assertEqual(report['rounds_requested'], 2)

    def test_operator_inputs_are_forwarded_by_their_final_names(self):
        # builders/core/native.py reads OHOS_NATIVE_LLVM / _SYSROOT / _LIBPYTHON and the signer reads
        # OHOS_SIGN_TOOL. OHOS_NATIVE is cross-mode only and must never reach a native build, nor
        # may any other OHOS_* or compiler variable leak in from the host.
        forwarded = {'OHOS_NATIVE_LLVM': '/opt/sdk/openharmony/native/llvm',
                     'OHOS_NATIVE_SYSROOT': '/opt/sdk/openharmony/native/sysroot',
                     'OHOS_NATIVE_LIBPYTHON': '/opt/python/lib/libpython3.12.so.1.0',
                     'OHOS_SIGN_TOOL': '/opt/sdk/toolchains/lib/binary-sign-tool'}
        with mock.patch.dict(os.environ, {**forwarded,
                'OHOS_NATIVE': '/opt/sdk/openharmony/native', 'OHOS_HOST_CXX_BIN': '/usr/bin/c++',
                'OHOS_CROSS_COMPILE': '1', 'CC': 'gcc', 'CFLAGS': '-O0'}):
            report, fake = self.run_gate([{}, {}], out=self.root / 'forwarded')
        self.assertEqual(report['status'], 'passed', report['failure'])
        for call in fake.calls:
            env = call['env']
            for name, value in forwarded.items():
                self.assertEqual(env[name], value, name)
            for name in ('OHOS_NATIVE', 'OHOS_HOST_CXX_BIN', 'OHOS_CROSS_COMPILE', 'CC', 'CFLAGS'):
                self.assertNotIn(name, env, name)
            self.assertEqual(set(env) - set(accept.REPRO_ENV) - {'PYTHONDONTWRITEBYTECODE'},
                             {'PATH', 'OHOS_NATIVE_LLVM', 'OHOS_NATIVE_SYSROOT', 'OHOS_NATIVE_LIBPYTHON',
                              'OHOS_SIGN_TOOL'} | ({'HOME', 'TMPDIR'} & set(os.environ)))

    def test_three_identical_rounds_pass(self):
        report, fake = self.run_gate([{}, {}, {}], rounds=3)
        self.assertEqual(report['status'], 'passed', report['failure'])
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual([r['round'] for r in report['rounds']], ['round-1', 'round-2', 'round-3'])
        self.assertEqual((self.out / 'round-3').is_dir(), True)
        comparison = report['comparison']
        self.assertEqual(comparison['baseline'], 'round-1')
        self.assertEqual(sorted(comparison['rounds']), ['round-2', 'round-3'])
        self.assertTrue(all(r['equal'] for r in comparison['rounds'].values()))
        self.assertEqual(comparison['mismatched_rounds'], [])

    def test_third_round_mismatch_blocks_and_names_the_round(self):
        # Round 2 matches the baseline; round 3 does not. Only round-3 is reported as mismatched.
        report, _ = self.run_gate([{}, {}, {'summary': {'raw_text': b'\x95' * 16}}], rounds=3)
        comparison = self.assertCompared(report, ['round-3'])
        self.assertTrue(comparison['rounds']['round-2']['equal'])
        self.assertFalse(comparison['rounds']['round-3']['equal'])
        self.assertEqual(comparison['rounds']['round-3']['layer'],
                         'compile/link: the raw backend wheels already differ')
        self.assertEqual(len(report['rounds']), 3)

    def test_record_mismatch_blocks_even_with_identical_wheels(self):
        report, _ = self.run_gate([{}, {'summary': {'runtime': {'version': '3.12.9', 'arch': 'aarch64', 'key': 'other'}}}])
        comparison = self.assertCompared(report, ['round-2'])
        result = comparison['rounds']['round-2']
        self.assertEqual(result['differences'], [])
        self.assertEqual(result['record_differences'], ['runtime'])

    def test_both_rounds_missing_native_blocks(self):
        # Two rounds that both omit `native` once compared None == None and passed. Round 1 must
        # fail and name the field, whether the key is absent or a JSON null, so round 2 is never built.
        for form in ('absent', 'null'):
            with self.subTest(form=form):
                inner = FakeBuild([{}, {}])

                def strip(command, **kwargs):
                    result = inner(command, **kwargs)
                    path = Path(result.stdout.split('Work: ', 1)[1].splitlines()[0]) / 'local-summary.json'
                    summary = json.loads(path.read_text())
                    if form == 'null':
                        summary['native'] = None
                    else:
                        summary.pop('native')
                    path.write_text(json.dumps(summary))
                    return result
                self.build.side_effect = strip
                report = accept.accept(self.recipe, self.root / f'out-missing-native-{form}', self.cache)
                self.assertEqual(report['status'], 'failed')
                self.assertIn('round-1: local-summary.json has no native record', report['failure'])
                self.assertEqual([r['status'] for r in report['rounds']], ['failed'])
                self.assertEqual(len(inner.calls), 1)

    def test_incomplete_records_block_and_name_the_missing_field(self):
        # Every round must carry runtime and patches, and a native record that names the
        # toolchain's sha256, flags and commands; a round without them has nothing to compare.
        def without(key):
            return {k: v for k, v in TOOLCHAIN.items() if k != key}
        cases = [({'runtime': None}, 'local-summary.json has no runtime record'),
                 ({'patches': None}, 'local-summary.json has no patches record'),
                 ({'native': {}}, 'native record is not a non-empty object'),
                 ({'native': {'toolchain': None}}, 'native record has no toolchain object'),
                 ({'native': {'toolchain': without('sha256')}}, 'native.toolchain has no sha256'),
                 ({'native': {'toolchain': without('flags')}}, 'native.toolchain has no flags'),
                 ({'native': {'toolchain': without('commands')}}, 'native.toolchain has no commands')]
        for index, (changes, message) in enumerate(cases):
            with self.subTest(changes=changes):
                report, fake = self.run_gate([{'summary': changes}], out=self.root / f'out-record-{index}')
                self.assertEqual(report['status'], 'failed')
                self.assertIn(f'round-1: {message}', report['failure'])
                self.assertEqual(len(fake.calls), 1)  # blocked before any second build

    def test_compare_never_reads_two_missing_records_as_equal(self):
        # The refusal lives in collect(); compare() itself must still not read two absent
        # records as agreement when it is given rounds that lack one.
        path = self.root / 'compare-none' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path)
        port = {'name': NAME, 'version': VERSION}
        records = {'runtime': {'version': '3.12.9'}, 'native': {'toolchain': TOOLCHAIN}, 'patches': [],
                   'sign_record': {'tool': SIGNER, 'elf_members': []}}

        def evidence(label):
            item = {'round': label, 'raw_wheel': None, **records}
            item['artifacts'] = {f: {'sha256': 'e' * 64, 'inspection': accept.inspect_wheel(path, port, label, f)}
                                 for f in ('wheel', 'self_signed_wheel')}
            return item
        self.assertTrue(accept.compare(evidence('round-1'), evidence('round-2'))['equal'])
        for key in records:
            with self.subTest(key=key):
                left, right = evidence('round-1'), evidence('round-2')
                left[key] = right[key] = None
                result = accept.compare(left, right)
                self.assertFalse(result['equal'])
                self.assertEqual(result['record_differences'], [key])

    def test_sign_record_mismatch_blocks(self):
        # Identical wheels, but the signer tool differs between the rounds. The sign record is
        # part of what the rounds must agree on, so the gate blocks and the table shows both digests.
        for index, signer in enumerate(({'sha256': 'b2' * 32}, {'path': '/opt/other/binary-sign-tool'})):
            with self.subTest(signer=signer):
                report, _ = self.run_gate([{}, {'summary': {'signer': signer}}], out=self.root / f'out-signer-{index}')
                result = self.assertCompared(report, ['round-2'])['rounds']['round-2']
                self.assertEqual(result['differences'], [])
                self.assertEqual(result['record_differences'], ['sign_record'])
                self.assertEqual(result['layer'], 'records: every wheel is identical, a build record or the sign record differs')
                self.assertEqual(result['sign_record']['round-1']['tool'], SIGNER)
                self.assertEqual(result['sign_record']['round-2']['tool'], {**SIGNER, **signer})
                self.assertEqual([row['signer_sha256'] for row in report['summary']['hashes']],
                                 [SIGNER['sha256'], {**SIGNER, **signer}['sha256']])

    def test_missing_sign_record_blocks(self):
        inner = FakeBuild([{}, {}])

        def drop(command, **kwargs):
            result = inner(command, **kwargs)
            if len(inner.calls) == 2:
                work = Path(result.stdout.split('Work: ', 1)[1].splitlines()[0])
                (work / 'dist-signed' / 'sign-record.json').unlink()
            return result
        self.build.side_effect = drop
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('round-2/dist-signed/sign-record.json is not a regular file', report['failure'])
        self.assertEqual(report['rounds'][1]['status'], 'failed')

    def test_sign_record_disagreeing_with_the_wheel_blocks(self):
        # The record must describe this round's own wheels: a digest that does not match the
        # member on disk is not evidence of what was signed.
        inner = FakeBuild([{}, {}])

        def tamper(command, **kwargs):
            result = inner(command, **kwargs)
            if len(inner.calls) == 2:
                work = Path(result.stdout.split('Work: ', 1)[1].splitlines()[0])
                path = work / 'dist-signed' / 'sign-record.json'
                record = json.loads(path.read_text())
                record['elf_members'][0]['sha256_after'] = '0' * 64
                path.write_text(json.dumps(record))
            return result
        self.build.side_effect = tamper
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('round-2: dist-signed/sign-record.json digests for '
                      f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so do not match', report['failure'])
        self.assertEqual(report['rounds'][1]['status'], 'failed')

    def test_rounds_below_two_is_refused(self):
        for value in (1, 0, -3):
            with self.subTest(rounds=value):
                out = self.root / f'out-rounds-{value}'
                report = accept.accept(self.recipe, out, self.cache, rounds=value)
                self.assertEqual(report['status'], 'failed')
                self.assertIn('--rounds must be an integer >= 2', report['failure'])
                self.assertIsNone(report['rounds_requested'])
        self.build.assert_not_called()

    def test_rounds_must_be_an_integer(self):
        for value in ('two', '2.5', '', None):
            with self.subTest(rounds=value):
                out = self.root / f'out-rounds-{abs(hash(str(value)))}'
                report = accept.accept(self.recipe, out, self.cache, rounds=value)
                self.assertEqual(report['status'], 'failed')
                self.assertIn('--rounds must be an integer >= 2', report['failure'])
        self.build.assert_not_called()

    def test_rounds_argument_is_passed_through_main(self):
        with mock.patch.object(accept.subprocess, 'run', FakeBuild([{}, {}, {}])):
            code = accept.main([str(self.recipe), '--out', str(self.out), '--rounds', '3'])
        self.assertEqual(code, 0, json.loads((self.out / 'accept.json').read_text())['failure'])

    def test_second_round_missing_blocks(self):
        # FakeBuild fails a round once its outcomes are exhausted, so a run that only describes
        # round 1 is blocked by the failed round 2 (the defensive 'rounds missing' branch is not
        # reached here, so this test does not claim it).
        report, _ = self.run_gate([{}])
        self.assertEqual(report['status'], 'failed')
        self.assertIn('round-2: builders/build.py exited 1: boom', report['failure'])
        self.assertEqual(report['summary']['rounds_completed'], 1)
        self.assertIsNone(report['comparison'])  # no comparison happens when a round fails

    def test_build_failure_blocks(self):
        report, _ = self.run_gate([{'returncode': 1, 'no_work': True}])
        self.assertEqual(report['status'], 'failed')
        self.assertIn('exited 1', report['failure'])
        self.assertEqual(report['rounds'][0]['status'], 'failed')

    def test_work_line_outside_round_blocks(self):
        def stray(command, **kwargs):
            result = FakeBuild([{}])(command, **kwargs)
            return subprocess.CompletedProcess(command, 0, stdout=f'Work: {self.root}/elsewhere\nPASS\n', stderr='')
        self.build.side_effect = stray
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('Work: line is not inside', report['failure'])

    def test_input_change_between_rounds_blocks(self):
        def changing(command, **kwargs):
            result = fake(command, **kwargs)
            if len(fake.calls) == 1:
                (self.recipe / 'port.json').write_text((self.recipe / 'port.json').read_text() + '\n')
            return result
        fake = FakeBuild([{}, {}])
        self.build.side_effect = changing
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('inputs changed', report['failure'])

    def test_hash_mismatch_blocks_with_diagnosis(self):
        report, _ = self.run_gate([{}, {'summary': {'signed_text': b'\x91' * 16}}])
        comparison = self.assertCompared(report, ['round-2'])
        result = comparison['rounds']['round-2']
        self.assertTrue(any('ELF' in d and '.text' in d for d in result['differences']), result['differences'])
        # Only the signed copy differs: no diagnostic may start with the pre-signature field name.
        self.assertFalse(any(d.startswith('wheel:') for d in result['differences']), result['differences'])
        self.assertTrue(all(d.startswith('self_signed_wheel:') for d in result['differences']))
        self.assertNotEqual(result['sha256']['self_signed_wheel']['round-1'],
                            result['sha256']['self_signed_wheel']['round-2'])
        self.assertEqual(result['layer'], 'signing: raw and normalized wheels are identical, '
                         'self-signed copies differ')

    def test_raw_wheel_is_recorded_but_never_gates(self):
        # Identical normalized wheels: the gate passes even though the raw backend wheels differ.
        report, _ = self.run_gate([{}, {'summary': {'backend_text': b'\x93' * 16}}])
        self.assertEqual(report['status'], 'passed', report['failure'])
        result = report['comparison']['rounds']['round-2']
        self.assertIsNone(result['layer'])
        raw = result['raw_wheel']
        self.assertNotEqual(raw['round-1']['sha256'], raw['round-2']['sha256'])
        for label in ('round-1', 'round-2'):
            self.assertEqual(raw[label]['bytes'], Path(raw[label]['path']).stat().st_size)
            self.assertEqual(Path(raw[label]['path']).parent.name, 'dist-raw')

    def assertCompared(self, report, mismatched):
        """The gate failed at the comparison stage: comparison exists and names the bad rounds."""
        self.assertEqual(report['status'], 'failed')
        self.assertIn('wheel hashes or build records differ from the baseline in rounds: '
                      + ', '.join(mismatched), report['failure'])
        comparison = report['comparison']
        self.assertIsNotNone(comparison, 'comparison is only written when every round ran')
        self.assertEqual(comparison['mismatched_rounds'], mismatched)
        self.assertFalse(comparison['equal'])
        return comparison

    def test_layer_attribution_names_normalization_and_compile_layers(self):
        # compile/link: the backend's own wheels (dist-raw/) already differ.
        report, _ = self.run_gate([{}, {'summary': {'backend_text': b'\x93' * 16, 'raw_text': b'\x94' * 16}}])
        self.assertIn('compile/link: the raw backend wheels already differ',
                      self.assertCompared(report, ['round-2'])['rounds']['round-2']['layer'])
        # normalization: dist-raw/ is identical but the normalized dist/ differs. `members` only
        # touches dist/ and dist-signed/, so it isolates that layer (raw_text would change both).
        # --out must be new for every gate run; the second scenario gets its own root.
        extra = f'{NAME}-{VERSION}.dist-info/top_level.txt'
        report, _ = self.run_gate([{}, {'summary': {'members': {extra: 'demo\n'}}}], out=self.root / 'accept-out-2')
        self.assertIn('normalization: raw backend wheels are identical, normalized wheels differ',
                      self.assertCompared(report, ['round-2'])['rounds']['round-2']['layer'])

    def test_missing_raw_wheel_is_recorded_as_undetermined(self):
        inner = FakeBuild([{}, {'summary': {'raw_text': b'\x94' * 16}}])

        def drop_raw(command, **kwargs):
            result = inner(command, **kwargs)
            if len(inner.calls) == 2:
                work = Path(result.stdout.split('Work: ', 1)[1].splitlines()[0])
                for p in (work / 'dist-raw').glob('*.whl'):
                    p.unlink()
            return result
        self.build.side_effect = drop_raw
        report = accept.accept(self.recipe, self.out, self.cache)
        comparison = self.assertCompared(report, ['round-2'])
        self.assertEqual(len(report['rounds']), 2)
        self.assertIsNone(report['rounds'][1]['raw_wheel'])
        self.assertTrue(comparison['rounds']['round-2']['layer'].startswith('undetermined'))

    def test_text_member_difference_shows_differing_lines(self):
        entry = f'{NAME}-{VERSION}.dist-info/entry_points.txt'
        report, _ = self.run_gate([{'summary': {'members': {entry: '[console_scripts]\ndemo = demo:main\n'}}},
                                   {'summary': {'members': {entry: '[console_scripts]\ndemo = demo:other\n'}}}])
        result = self.assertCompared(report, ['round-2'])['rounds']['round-2']
        # `members` changes dist/ only (dist-raw/ stays identical): the normalization layer.
        self.assertEqual(result['layer'], 'normalization: raw backend wheels are identical, normalized wheels differ')
        joined = '\n'.join(result['differences'])
        self.assertIn('entry_points.txt differs', joined)
        self.assertIn('  - demo = demo:main', joined)
        self.assertIn('  + demo = demo:other', joined)

    def test_diagnose_text_handles_missing_member_and_limits_output(self):
        left = {'a.dist-info/WHEEL': ['Wheel-Version: 1.0', 'Tag: x'], 'a.dist-info/METADATA': ['Name: a']}
        right = {'a.dist-info/WHEEL': ['Wheel-Version: 1.0', 'Tag: y']}
        notes = accept.diagnose_text('wheel', left, right, limit=1)
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0], 'wheel: text member a.dist-info/METADATA present in one round only')
        self.assertTrue(notes[1].startswith('wheel: a.dist-info/WHEEL differs (first 1 differing lines):'))
        self.assertIn('  - Tag: x', notes[1])
        self.assertNotIn('+ Tag: y', notes[1])  # limit=1

    def test_inspect_wheel_keeps_text_head_for_dist_info_only(self):
        path = self.root / 'text-head' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path, extra={f'{NAME}-{VERSION}.dist-info/top_level.txt': 'demo\n', f'{NAME}/data.txt': 'x\n'})
        seen = accept.inspect_wheel(path, {'name': NAME, 'version': VERSION}, 'round-1', 'wheel')
        self.assertEqual(seen['text_head'][f'{NAME}-{VERSION}.dist-info/top_level.txt'], ['demo'])
        self.assertEqual(seen['text_head'][f'{NAME}-{VERSION}.dist-info/WHEEL'][0], 'Wheel-Version: 1.0')
        self.assertNotIn(f'{NAME}/data.txt', seen['text_head'])
        self.assertNotIn(f'{NAME}-{VERSION}.dist-info/RECORD', seen['text_head'])

    def test_raw_wheel_mismatch_blocks(self):
        report, _ = self.run_gate([{}, {'summary': {'raw_text': b'\x92' * 16}}])
        result = self.assertCompared(report, ['round-2'])['rounds']['round-2']
        self.assertTrue(any(d.startswith('wheel:') for d in result['differences']), result['differences'])

    def test_member_difference_is_diagnosed(self):
        left = {'members': {'a': '1', 'b': '2'}, 'executable': ['x'], 'elf': {}, 'zip': {},
                'record_rows': 3, 'record_consistent': True}
        right = {'members': {'a': '1', 'b': '3', 'c': '4'}, 'executable': [], 'elf': {}, 'zip': {},
                 'record_rows': 4, 'record_consistent': False}
        notes = accept.diagnose('wheel', left, right)
        self.assertTrue(any('member content' in n and 'b' in n and 'c' in n for n in notes), notes)
        self.assertTrue(any('permissions' in n and 'x' in n for n in notes))
        self.assertTrue(any('RECORD differs' in n for n in notes))

    def test_zip_metadata_difference_is_listed(self):
        meta = {'a': {'order': 0, 'date_time': [1980, 1, 1, 0, 0, 0], 'compress_type': 0, 'external_attr': 0o100644 << 16},
                'b': {'order': 1, 'date_time': [1980, 1, 1, 0, 0, 0], 'compress_type': 0, 'external_attr': 0o100644 << 16}}
        other = {'a': dict(meta['a'], date_time=[2026, 1, 1, 0, 0, 0], external_attr=0o100755 << 16),
                 'b': dict(meta['b'], order=0, compress_type=8)}
        left = {'members': {'a': '1', 'b': '2'}, 'executable': [], 'elf': {}, 'zip': meta,
                'record_rows': 3, 'record_consistent': True}
        notes = accept.diagnose('wheel', left, dict(left, zip=other))
        joined = '\n'.join(notes)
        self.assertIn('ZIP date_time differs for 1 member(s): a', joined)
        self.assertIn('ZIP external_attr differs for 1 member(s): a', joined)
        self.assertIn('ZIP member order differs for 1 member(s): b', joined)
        self.assertIn('ZIP compress_type differs for 1 member(s): b', joined)
        self.assertNotIn('member content', joined)

    def test_unexplained_difference_points_to_archive_fields(self):
        left = {'members': {'a': '1'}, 'executable': [], 'elf': {}, 'zip': {}, 'record_rows': 2, 'record_consistent': True}
        notes = accept.diagnose('self_signed_wheel', left, dict(left))
        self.assertEqual(len(notes), 1)
        self.assertIn('archive comment or extra fields', notes[0])

    def test_inspect_wheel_records_zip_metadata(self):
        path = self.root / 'zip-meta' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path)
        seen = accept.inspect_wheel(path, {'name': NAME, 'version': VERSION}, 'round-1', 'wheel')
        record = f'{NAME}-{VERSION}.dist-info/RECORD'
        self.assertEqual(seen['zip'][record]['date_time'], [1980, 1, 1, 0, 0, 0])
        self.assertEqual(seen['zip'][record]['compress_type'], zipfile.ZIP_STORED)
        self.assertEqual(seen['zip'][record]['external_attr'] >> 16, 0o100644)
        # make_wheel() appends RECORD last, so it has the highest order index.
        self.assertEqual(seen['zip'][record]['order'], seen['member_count'] - 1)
        self.assertEqual(sorted(m['order'] for m in seen['zip'].values()), list(range(seen['member_count'])))

    def test_failed_functional_test_blocks(self):
        report, _ = self.run_gate([{'summary': {'test_status': 'failed'}}])
        self.assertEqual(report['status'], 'failed')
        self.assertIn('functional tests', report['failure'])

    def set_commands(self, commands):
        port = json.loads((self.recipe / 'port.json').read_text())
        port['test']['commands'] = commands
        (self.recipe / 'port.json').write_text(json.dumps(port))

    def test_when_command_satisfied_in_native_tests_passes(self):
        # plan.py keeps the `run` of a {"when", "run"} command when `when` holds, so the executor
        # records it in native_tests and the gate must accept it; when `when` does not hold the
        # `run` is absent, which is equally right. The build is mocked, so the gate itself never
        # evaluates `when`: it only checks that what was recorded comes from the recipe.
        self.set_commands(['python tests/test_demo.py', WHEN_COMMAND])
        for index, native_tests in enumerate((['python tests/test_demo.py', WHEN_COMMAND['run']],
                                              ['python tests/test_demo.py'])):
            with self.subTest(native_tests=native_tests):
                report, _ = self.run_gate([{'summary': {'native_tests': native_tests}}] * 2,
                                          out=self.root / f'out-when-{index}')
                self.assertEqual(report['status'], 'passed', report['failure'])
                self.assertEqual([r['native_tests'] for r in report['rounds']], [native_tests] * 2)

    def test_native_tests_command_outside_the_recipe_blocks(self):
        self.set_commands(['python tests/test_demo.py', WHEN_COMMAND])
        report, fake = self.run_gate([{'summary': {'native_tests': ['python tests/test_demo.py', 'python tests/other.py']}}])
        self.assertEqual(report['status'], 'failed')
        self.assertIn("round-1: native_tests records commands that are not in the recipe: ['python tests/other.py']",
                      report['failure'])
        self.assertEqual(len(fake.calls), 1)  # blocked before any second build

    def test_dict_command_without_when_must_be_recorded(self):
        # plan.py applies a dict command without `when` unconditionally, so its `run` is required.
        self.set_commands(['python tests/test_demo.py', {'run': WHEN_COMMAND['run']}])
        report, _ = self.run_gate([{}], out=self.root / 'out-no-when')
        self.assertEqual(report['status'], 'failed')
        self.assertIn(f"round-1: native_tests does not record every recipe test command: missing ['{WHEN_COMMAND['run']}']",
                      report['failure'])

    def test_unsigned_or_untested_round_blocks(self):
        for changes in ({'signing_status': 'unsigned'}, {'device_tested': False}, {'native_tests': []},
                        {'tested_wheel': 'dist/other.whl'}, {'mode': 'cross'}, {'self_signed_wheel': None},
                        {'summary_hash': True}):
            with self.subTest(changes=changes):
                out = self.root / f'out-{abs(hash(json.dumps(changes, sort_keys=True)))}'
                if changes.get('summary_hash'):
                    # The file on disk no longer matches the digest the summary recorded.
                    def tampered(command, **kwargs):
                        result = FakeBuild([{}])(command, **kwargs)
                        work = Path(result.stdout.split('Work: ', 1)[1].splitlines()[0])
                        signed = work / f'dist-signed/{NAME}-{VERSION}-{TAG}.whl'
                        data = bytearray(signed.read_bytes())
                        data[-6] ^= 1  # inside the stored RECORD member; the ZIP stays readable
                        signed.write_bytes(data)
                        return result
                    fake = tampered
                else:
                    fake = FakeBuild([{'summary': changes}])
                report = accept.accept(self.recipe, out, self.cache)
                self.assertEqual(report['status'], 'failed', changes)

    def test_summary_hash_disagreeing_with_file_blocks(self):
        # The summary records a digest that is not the signed file on disk.
        with mock.patch.object(accept.subprocess, 'run', FakeBuild([{'summary': {'tested_sha256': '0' * 64}}])):
            report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('tested wheel', report['failure'])

    def test_non_native_environment_blocks_before_any_build(self):
        # accept() reaches the host check through environment_evidence(); setUp() mocks that
        # function, so the refusal must be injected there to follow the real call path.
        self.build.side_effect = AssertionError('must not build')
        with mock.patch.object(accept, 'environment_evidence',
                               side_effect=accept.GateError('not a HarmonyOS PC: sys.platform=\'linux\'')):
            report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('not a HarmonyOS PC', report['failure'])
        self.assertEqual(report['rounds'], [])
        self.build.assert_not_called()

    def test_tool_versions_mock_only_the_lookup_not_the_module(self):
        # Only importlib.metadata.version is replaced, with real return values; the import
        # system keeps working, which replacing importlib or sys.flags would have broken.
        from importlib import metadata
        real_version = metadata.version

        def fake_version(name):
            if name == 'pip':
                raise metadata.PackageNotFoundError(name)
            return {'build': '1.3.0', 'setuptools': '80.9.0', 'wheel': '0.45.1'}[name]
        with mock.patch.object(metadata, 'version', fake_version):
            self.assertEqual(accept.tool_versions(), {'build': '1.3.0', 'setuptools': '80.9.0',
                                                     'wheel': '0.45.1', 'pip': None})
        self.assertIs(metadata.version, real_version)
        self.assertEqual(accept.tool_versions(('build',)).keys(), {'build'})

    def test_record_verification_uses_raw_member_bytes(self):
        # Regression (HiShell): RECORD checking once re-hashed the hex digests in `members`
        # instead of the member bytes, so every real wheel raised TypeError. Build a wheel with
        # known bytes and make sure the RECORD path runs and agrees with those bytes.
        port = {'name': NAME, 'version': VERSION}
        path = self.root / 'raw-bytes' / self.wheel_name()
        path.parent.mkdir()
        extra = {f'{NAME}/data.bin': bytes(range(256)) * 3, f'{NAME}/empty.py': b''}
        make_wheel(path, extra=extra)
        seen = accept.inspect_wheel(path, port, 'round-1', 'wheel')
        self.assertTrue(seen['record_consistent'])
        with zipfile.ZipFile(path) as archive:
            for name in (f'{NAME}/data.bin', f'{NAME}/empty.py', f'{NAME}/__init__.py'):
                data = archive.read(name)
                self.assertEqual(seen['members'][name], hashlib.sha256(data).hexdigest())
        self.assertEqual(seen['members'][f'{NAME}/empty.py'], hashlib.sha256(b'').hexdigest())

    def test_record_with_wrong_digest_is_inconsistent(self):
        port = {'name': NAME, 'version': VERSION}
        good = self.root / 'digest-good' / self.wheel_name()
        good.parent.mkdir()
        make_wheel(good)
        tampered = self.root / 'digest-bad' / self.wheel_name()
        tampered.parent.mkdir()
        with zipfile.ZipFile(good) as src, zipfile.ZipFile(tampered, 'w') as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename.endswith('.dist-info/RECORD'):
                    # Replace the recorded digest of the empty __init__.py member with a
                    # well-formed but wrong one (record_field returns str; RECORD is bytes).
                    data = data.replace(record_field(b'').encode(), record_field(b'not the real bytes').encode(), 1)
                dst.writestr(info, data)
        seen = accept.inspect_wheel(tampered, port, 'round-1', 'wheel')
        self.assertFalse(seen['record_consistent'])

    def test_sha256_rejects_non_bytes(self):
        with self.assertRaisesRegex(TypeError, 'expects member bytes, got str'):
            accept.sha256('deadbeef')

    def test_record_is_found_with_real_dist_info_directory_name(self):
        # Regression: the real member is <name>-<version>.dist-info/RECORD (e.g.
        # aiocsv-1.4.1.dist-info/RECORD); the gate once looked for '/dist-info/RECORD' and raised
        # StopIteration. The path must be taken from the archive itself.
        port = {'name': NAME, 'version': VERSION}
        path = self.root / 'real-record' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path)
        with zipfile.ZipFile(path) as archive:
            records = [n for n in archive.namelist() if n.endswith('.dist-info/RECORD')]
        self.assertEqual(records, [f'{NAME}-{VERSION}.dist-info/RECORD'])
        seen = accept.inspect_wheel(path, port, 'round-1', 'wheel')
        self.assertTrue(seen['record_consistent'])
        self.assertIn(f'{NAME}-{VERSION}.dist-info/RECORD', seen['members'])
        self.assertEqual(seen['record_rows'], seen['member_count'])

    def test_wheel_without_record_is_a_gate_error_not_stop_iteration(self):
        port = {'name': NAME, 'version': VERSION}
        path = self.root / 'no-record' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path)
        stripped = self.root / 'stripped' / self.wheel_name()
        stripped.parent.mkdir()
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(stripped, 'w') as dst:
            for info in src.infolist():
                if not info.filename.endswith('.dist-info/RECORD'):
                    dst.writestr(info, src.read(info))
        with self.assertRaisesRegex(accept.GateError, 'no RECORD member'):
            accept.inspect_wheel(stripped, port, 'round-1', 'wheel')

    def test_standard_library_imports_still_work_after_setUp(self):
        # Regression for the HiShell run where a Mocked sys.flags broke encodings.cp437 lookup.
        import encodings.cp437  # noqa: F401 - imported for its side effect, like zipfile does
        path = self.root / 'imports' / self.wheel_name()
        path.parent.mkdir()
        make_wheel(path)
        seen = accept.inspect_wheel(path, {'name': NAME, 'version': VERSION}, 'round-1', 'wheel')
        self.assertTrue(seen['record_consistent'])
        self.assertIs(type(sys.flags.isolated), int)

    def test_native_environment_follows_core_runtime_probe(self):
        # setUp() replaces native_environment() for the gate tests; exercise the real function here.
        probe = self.real_native_environment
        # Same basis as builders/core/runtime.py: sys.platform or platform.system(), never uname().
        with mock.patch.object(accept.sys, 'platform', 'linux'), \
                mock.patch.object(accept.platform, 'system', return_value='Linux'), \
                mock.patch.object(accept.platform, 'machine', return_value='x86_64'):
            with self.assertRaisesRegex(accept.GateError, 'not a HarmonyOS PC'):
                probe()
        with mock.patch.object(accept.sys, 'platform', 'linux'), \
                mock.patch.object(accept.platform, 'system', return_value='HarmonyOS'), \
                mock.patch.object(accept.platform, 'machine', return_value='aarch64'), \
                mock.patch.object(accept.platform, 'release', return_value='5.0'), \
                mock.patch.object(accept.platform, 'python_version', return_value='3.12.9'), \
                mock.patch.object(accept.platform, 'python_implementation', return_value='CPython'):
            seen = probe()
        self.assertEqual((seen['sysname'], seen['machine']), ('HarmonyOS', 'aarch64'))
        with mock.patch.object(accept.sys, 'platform', 'ohos'), \
                mock.patch.object(accept.platform, 'system', return_value='Linux'), \
                mock.patch.object(accept.platform, 'machine', return_value='arm64'):
            self.assertEqual(probe()['machine'], 'arm64')
        with mock.patch.object(accept.sys, 'platform', 'linux'), \
                mock.patch.object(accept.platform, 'system', return_value='HarmonyOS'), \
                mock.patch.object(accept.platform, 'machine', return_value='x86_64'):
            with self.assertRaisesRegex(accept.GateError, 'AArch64'):
                probe()

    def test_relative_recipe_and_out_resolve_against_root(self):
        report, fake = self.run_gate([{}, {}], out=Path('relative-out'))
        self.assertEqual(report['status'], 'passed', report['failure'])
        self.assertEqual(Path(report['out']), self.root / 'relative-out')
        self.assertEqual(fake.calls[0]['command'][3], str(self.recipe))

    def test_out_parent_symlink_is_resolved_so_work_line_matches(self):
        # build.py prints the real Work: path. When --out sits under a symlinked directory, the
        # gate must normalise its own view of --out the same way or the Work: check rejects it.
        real_parent = self.root / 'real-parent'
        real_parent.mkdir()
        link_parent = self.root / 'link-parent'
        try:
            link_parent.symlink_to(real_parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('this filesystem does not allow symbolic links')
        self.assertTrue(link_parent.is_symlink())
        real_parent = real_parent.resolve()  # tempfile roots may themselves sit under a link
        report, fake = self.run_gate([{}, {}], out=link_parent / 'accept-out')
        self.assertEqual(report['status'], 'passed', report['failure'])
        self.assertEqual(Path(report['out']), real_parent / 'accept-out')
        self.assertFalse(Path(report['out']).is_symlink())
        for index, item in enumerate(report['rounds'], 1):
            # build.py's Work: directory is the resolved round-N directory itself.
            self.assertEqual(Path(item['work']), real_parent / 'accept-out' / f'round-{index}')
            self.assertEqual(Path(item['work']).resolve(), Path(item['work']))
        # The command handed to build.py carried the resolved path, not the link.
        self.assertEqual(fake.calls[0]['command'][fake.calls[0]['command'].index('--out') + 1],
                         str(real_parent / 'accept-out' / 'round-1'))
        self.assertTrue((real_parent / 'accept-out').is_dir())

    def test_unexpected_exception_still_writes_failed_report(self):
        # NameError escapes run_round's own handling only from code outside it; here pinned_inputs
        # raises after the output root exists, so the report must land inside it.
        with mock.patch.object(accept, 'pinned_inputs', side_effect=NameError('struct')):
            code = accept.main([str(self.recipe), '--out', str(self.out), '--source-cache', str(self.cache)])
        self.assertEqual(code, 1)
        report = json.loads((self.out / 'accept.json').read_text())
        self.assertEqual(report['status'], 'failed')
        self.assertIn("NameError: struct", report['failure'])
        self.build.assert_not_called()

    def test_round_crash_is_recorded_as_failed_round(self):
        # A NameError inside the mocked build call is caught by run_round and blocks the gate.
        self.build.side_effect = NameError('struct')
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn("NameError: struct", report['failure'])
        self.assertEqual(report['rounds'][0]['status'], 'failed')

    def test_accept_crash_still_writes_failed_report(self):
        with mock.patch.object(accept, 'accept', side_effect=RuntimeError('gate itself crashed')):
            code = accept.main([str(self.recipe), '--out', str(self.out)])
        self.assertEqual(code, 1)
        report = json.loads((self.out / 'accept.json').read_text())
        self.assertEqual(report['status'], 'failed')
        self.assertIn('RuntimeError: gate itself crashed', report['failure'])

    def test_source_cache_is_verified_and_copied_not_shared(self):
        report, fake = self.run_gate([{}, {}])
        self.assertEqual(report['status'], 'passed', report['failure'])
        for index in (1, 2):
            copied = self.out / f'round-{index}/cache/{SOURCE_SHA}/data'
            self.assertEqual(copied.read_bytes(), SOURCE_BYTES)
            self.assertEqual(copied.stat().st_mode & 0o222, 0)
            self.assertEqual(report['rounds'][index - 1]['source_cache'], [SOURCE_SHA])
        self.assertEqual((self.cache / SOURCE_SHA / 'data').read_bytes(), SOURCE_BYTES)

    def test_corrupt_source_cache_blocks_before_build(self):
        self.seed_cache(b'corrupted')
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('hash mismatch', report['failure'])
        self.build.assert_not_called()

    def test_missing_source_cache_entry_blocks(self):
        (self.cache / SOURCE_SHA / 'data').unlink()
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('missing', report['failure'])
        self.build.assert_not_called()

    def test_existing_out_or_linked_cache_is_refused(self):
        self.out.mkdir()
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('new directory', report['failure'])
        self.build.assert_not_called()

    def test_recipe_with_blockers_or_bad_patch_is_refused(self):
        port = json.loads((self.recipe / 'port.json').read_text())
        port['blockers'] = [{'reason': 'x', 'upstream_issue': None}]
        (self.recipe / 'port.json').write_text(json.dumps(port))
        # accept() creates --out before reading the recipe, so each refusal needs its own root.
        report = accept.accept(self.recipe, self.out, self.cache)
        self.assertIn('blockers', report['failure'])
        port['blockers'] = []
        port['patches'] = [{'file': 'patches/0001-x.patch', 'sha256': '0' * 64}]
        (self.recipe / 'patches').mkdir()
        (self.recipe / 'patches/0001-x.patch').write_text('diff\n')
        (self.recipe / 'port.json').write_text(json.dumps(port))
        report = accept.accept(self.recipe, self.root / 'out2', self.cache)
        self.assertIn('patch sha256 mismatch', report['failure'])
        self.build.assert_not_called()

    def test_main_writes_report_and_exit_code(self):
        with mock.patch.object(accept.subprocess, 'run', FakeBuild([{}])):
            code = accept.main([str(self.recipe), '--out', str(self.out), '--source-cache', str(self.cache)])
        self.assertEqual(code, 1)
        report = json.loads((self.out / 'accept.json').read_text())
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(Path(report['out']), self.out)

    def test_main_passes_only_with_identical_rounds(self):
        with mock.patch.object(accept.subprocess, 'run', FakeBuild([{}, {}])):
            code = accept.main([str(self.recipe), '--out', str(self.out), '--source-cache', str(self.cache)])
        self.assertEqual(code, 0)
        report = json.loads((self.out / 'accept.json').read_text())
        self.assertEqual(report['status'], 'passed')
        summary = report['summary']
        self.assertEqual((summary['name'], summary['version']), (NAME, VERSION))
        self.assertEqual((summary['rounds_requested'], summary['rounds_completed']), (2, 2))
        self.assertEqual(summary['interpreter_version'], platform.python_version())
        self.assertEqual([h['round'] for h in summary['hashes']], ['round-1', 'round-2'])
        for row, item in zip(summary['hashes'], report['rounds']):
            self.assertEqual(row['wheel_sha256'], item['artifacts']['wheel']['sha256'])
            self.assertEqual(row['self_signed_sha256'], item['artifacts']['self_signed_wheel']['sha256'])
            self.assertEqual(row['raw_wheel_sha256'], item['raw_wheel']['sha256'])
            self.assertEqual((row['signer_path'], row['signer_sha256']), (SIGNER['path'], SIGNER['sha256']))

    def test_summary_table_is_present_on_failure(self):
        report, _ = self.run_gate([{}, {'summary': {'raw_text': b'\x92' * 16}}])
        self.assertEqual(report['status'], 'failed')
        summary = report['summary']
        self.assertEqual((summary['rounds_requested'], summary['rounds_completed']), (2, 2))
        self.assertEqual(summary['equal'], False)
        self.assertNotEqual(summary['hashes'][0]['wheel_sha256'], summary['hashes'][1]['wheel_sha256'])

    def wheel_name(self):
        return f'{NAME}-{VERSION}-{TAG}.whl'

    def test_inspect_wheel_checks_record_and_permissions(self):
        port = {'name': NAME, 'version': VERSION}
        good = self.root / 'good' / self.wheel_name()
        good.parent.mkdir()
        make_wheel(good)
        seen = accept.inspect_wheel(good, port, 'round-1', 'wheel')
        self.assertTrue(seen['record_consistent'])
        self.assertEqual(seen['executable'], [])
        self.assertIn('.text', seen['elf'][f'{NAME}/_native.cpython-312-aarch64-linux-ohos.so']['sections'])
        # An executable member is reported by name.
        tooled = self.root / 'tooled' / self.wheel_name()
        tooled.parent.mkdir()
        make_wheel(tooled, extra={f'{NAME}/tool': b'#!/bin/sh\n'}, executable=(f'{NAME}/tool',))
        seen = accept.inspect_wheel(tooled, port, 'round-1', 'wheel')
        self.assertEqual(seen['executable'], [f'{NAME}/tool'])
        # A stale RECORD row that names a member not in the archive breaks consistency.
        broken = self.root / 'broken' / self.wheel_name()
        broken.parent.mkdir()
        with zipfile.ZipFile(good) as src, zipfile.ZipFile(broken, 'w') as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename.endswith('/RECORD'):
                    data = data + f'{NAME}/stale,{record_field(b"x")},1\n'.encode()
                dst.writestr(info, data)
        seen = accept.inspect_wheel(broken, port, 'round-1', 'wheel')
        self.assertFalse(seen['record_consistent'])


if __name__ == '__main__':
    unittest.main()

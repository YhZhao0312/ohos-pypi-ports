"""Offline regression CLI tests. Discovery in the fake project cannot recurse into this suite."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/regression.py'
_spec = importlib.util.spec_from_file_location('regression', SCRIPT)
regression = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(regression)
VERSIONS = {'aiocsv': '1.4.1', 'acefile': '0.6.14', 'apsw': '3.53.4.0', 'aiohttp': '3.13.1', 'arc4': '0.5.0'}
PRELUDE = '''
import json
from pathlib import Path
import sys
assert sys.flags.isolated and Path.cwd() == Path(__file__).resolve().parents[1]
fault = Path('fault').read_text()
args = sys.argv[1:]
def option(flag):
    return args[args.index(flag) + 1]
'''
VALIDATOR = PRELUDE + '''
assert '--strict' in args and '--json' in args and Path(option('--spec')).name == 'spec'
print(json.dumps({'ok': True, 'items_checked': 10, 'warning_count': 0, 'error_count': 0}))
if fault == 'validate':
    print('validator failed', file=sys.stderr)
    sys.exit(2)
'''
BUILDER = PRELUDE + r'''
import hashlib
import tempfile
import zipfile
recipe = Path(args[0])
name, version = recipe.parent.name, recipe.name
assert recipe.is_dir()
out = Path(option('--out'))
mode = option('--mode')
cross = mode == 'cross'
assert mode in ('cross', 'host')
assert all((flag in args) == cross for flag in ('--sdk', '--headers', '--self-sign'))
if cross:
    assert Path(option('--sdk')).name == 'native' and Path(option('--headers')).name == 'python-dev'
link = None
runtime = {'version': '3.12.9'}
if '--target-libpython' in args:
    assert cross
    lib = Path(option('--target-libpython'))
    link = {'status': 'strict', 'equivalent': False, 'path': str(lib),
            'library': dict(soname=lib.name, version=runtime['version'], sha256=hashlib.sha256(lib.read_bytes()).hexdigest())}
if '--plan' in args:
    assert name != 'typing-extensions'
    if fault == 'noisy':
        print('debug text')
    if fault == 'dirty':
        out.mkdir(parents=True)
        (out / 'unexpected').touch()
    if link and fault == 'pilot-plan':
        link['status'] = 'experimental'
    print(json.dumps({'mode': mode, 'port': {'name': name, 'version': version}, 'self_sign': cross,
                      'runtime': runtime, 'target_link': link}))
    sys.exit()
work = Path(tempfile.mkdtemp(dir=out))
print('Work:', work if fault != 'escape' else Path.cwd())
if name == 'typing-extensions':
    assert not cross and version == '4.16.0'
    print('PASS: verified upstream wheel (host only; no wheel built)')
    sys.exit()
platform = 'ohos_aarch64' if cross else 'linux_x86_64'
filename = f'{name}-{version}-cp312-cp312-{platform}.whl'
# Structural test double only. No real compilation or SDK signature is simulated as evidence.
layout = json.loads(Path('fake-layout.json').read_text())[name]
for directory in (['dist', 'dist-signed'] if cross else ['dist']):
    if directory == 'dist-signed' and fault == 'missing':
        continue
    (work / directory).mkdir()
    with zipfile.ZipFile(work / directory / filename, 'w') as wheel:
        if not cross:
            wheel.writestr('host.so', b'\x7fELFhost')
            continue
        for member in layout['members']:
            elf = member in layout['elf_members']
            if fault == 'unsigned-rename' and directory == 'dist' and member == 'aiocsv/parser.py':
                member = 'aiocsv/unexpected.py'
            if fault == 'signed-type' and directory == 'dist-signed' and name == 'acefile':
                elf = member == 'acefile.py'
            if fault == 'extra' and member == 'apsw/sqlite_extra_binaries/testextension.so':
                wheel.writestr('apsw/sqlite_extra_binaries/sqlite3_sqlar', b'\x7fELF' + directory.encode())
            if fault == 'missing-elf' and name == 'aiohttp' and '_http_writer.cpython-' in member:
                continue
            data = directory.encode() if fault != 'unchanged' else b'unchanged'
            wheel.writestr(member, b'\x7fELF' + data if elf else b'ordinary')
if link and fault != 'no-summary':
    modules = sorted(p for p in layout['elf_members'] if '.cpython-' in p)
    total = len(layout['elf_members'])
    report = dict(mode=mode, name=name, version=version, runtime=runtime, target_link=link)
    for directory, key, stage in [('dist', 'audit', 'before_sign'), ('dist-signed', 'signed_audit', 'after_sign')]:
        digest = hashlib.sha256((work / directory / filename).read_bytes()).hexdigest()
        report[key] = dict(sha256=digest, elf_count=total, modules=modules)
        link[stage] = dict(elf_members=total, extensions=len(modules), linked_extensions=len(modules),
                           linked_others=0, rpath={})
    if fault == 'pilot-build':
        link['status'] = 'experimental'
    if fault == 'wrong-library':
        link['library']['sha256'] = '0' * 64
    if fault == 'wrong-wheel':
        report['signed_audit']['sha256'] = '0' * 64
    if fault == 'unlinked':
        link['before_sign']['linked_extensions'] = 0
    if fault == 'no-after':
        del link['after_sign']
    if fault == 'plugin-drift' and name == 'apsw':
        link['after_sign']['linked_others'] = 1
    (work / 'local-summary.json').write_text(json.dumps(report))
if not cross and fault != 'no-pass':
    print('PASS: installed wheel and functional tests')
'''
CHECKER = PRELUDE + r'''
import zipfile
signed = Path(args[0])
assert '--check' in args and Path(option('--sdk')).name == 'native'
assert signed.parent.name == 'dist-signed'
with zipfile.ZipFile(signed) as wheel:
    n = sum(wheel.read(member).startswith(b'\x7fELF') for member in wheel.namelist())
print(f'{signed.name}: SDK reports self-sign for all {n} ELF files; test double')
if fault == 'check':
    sys.exit(1)
'''


class HistoricalLayoutTests(unittest.TestCase):
    def test_reviewed_templates(self):
        baselines = regression.historical_baselines()
        for name, counts in {'aiocsv': (14, 1), 'acefile': (8, 1), 'apsw': (38, 3), 'aiohttp': (82, 4),
                             'arc4': (7, 1)}.items():
            entry = baselines[name]
            self.assertEqual(entry['version'], VERSIONS[name])
            self.assertEqual((len(entry['members']), len(entry['elf_members'])), counts)
            pr = 2 if name == 'aiohttp' else 1
            self.assertEqual(entry['source_pr'], f'https://gitcode.com/ohos-pc-tpc-python/{name}/pull/{pr}.diff')
            self.assertRegex(entry['build_sh_sha256'], r'^[0-9a-f]{64}$')
        apsw = baselines['apsw']
        self.assertEqual(apsw['build_sh_sha256'], '24851420d7217b1e7c5ffea220dca0ac7b61f9bfaebfc9649b881144856ff286')
        self.assertEqual(set(apsw['elf_members']), {
            'apsw/__init__.cpython-312-aarch64-linux-ohos.so',
            'apsw/_unicode.cpython-312-aarch64-linux-ohos.so',
            'apsw/sqlite_extra_binaries/testextension.so',
        })

    def test_reject_superseded_apsw_delivery(self):
        # Optional negative case against read-only evidence. Nothing under the workspace out/
        # is read unless PORTS_EVIDENCE_ROOT names an evidence root; no replacement wheel is made.
        filename = 'apsw-3.53.4.0-cp312-cp312-ohos_aarch64.whl'
        evidence = os.environ.get('PORTS_EVIDENCE_ROOT')
        if not evidence:
            self.skipTest('set PORTS_EVIDENCE_ROOT to a read-only evidence root')
        signed = Path(evidence) / 'morning-delivery/ohos_aarch64' / filename
        if not signed.is_file() or regression.sha256(signed) != '82a0514b01baf1aa675267a32afe272f01d7b57374abb4a1dcd59367fe281049':
            self.skipTest('original 94-member delivery not available')
        candidates = (Path(evidence) / 'morning-qa').glob(f'regression-*/builds/apsw-*/dist/{filename}')
        original = next((p for p in candidates if regression.sha256(p) ==
                         '03558df522a8aa1e0890081aaaa7e711b7c3f1dd8a2bb2feeef0599241f2d76f'), None)
        if original is None:
            self.skipTest('matching unsigned morning artifact not available')
        step = {}
        with self.assertRaisesRegex(ValueError, 'apsw historical path mismatch'):
            regression.check_target_wheels(step, 'apsw', original, signed)
        for stage in ('unsigned', 'signed'):
            diff = step[stage]['path_diff']
            self.assertEqual(diff['members'], diff['elf_members'])
            self.assertEqual(diff['members']['missing'], [])
            added = diff['members']['added']
            self.assertEqual(len(added), 56)
            self.assertTrue(all(p.startswith('apsw/sqlite_extra_binaries/') for p in added))
            self.assertEqual(sum(p.endswith('.so') for p in added), 37)
            self.assertEqual(sum(not Path(p).suffix for p in added), 19)
            self.assertIn('apsw/sqlite_extra_binaries/sqlite3_sqlar', added)
            self.assertIn('apsw/sqlite_extra_binaries/sqlar.so', added)
        self.assertEqual(step['unsigned']['path_diff'], step['signed']['path_diff'])


class RegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'fake project'
        for directory in ('tools', 'tests', 'builders', 'spec', 'native', 'python-dev'):
            (self.root / directory).mkdir(parents=True)
        # The target project has no migration tools or historical fixture directory.
        (self.root / 'fake-layout.json').write_bytes(regression.BASELINES.read_bytes())
        (self.root / 'tools/validate.py').write_text(VALIDATOR)
        (self.root / 'tools/sign_wheel.py').write_text(CHECKER)
        (self.root / 'builders/build.py').write_text(BUILDER)
        (self.root / 'tests/test_probe.py').write_text(
            'import unittest, sys\nclass Probe(unittest.TestCase):\n'
            '    def test_isolated(self): self.assertTrue(sys.flags.isolated)\n')
        self.digest = hashlib.sha256(b'cached source').hexdigest()
        for name, version in VERSIONS.items():
            directory = self.root / 'archives/a' / name / version
            directory.mkdir(parents=True)
            (directory / 'port.json').write_text(json.dumps({'source': {'sha256': self.digest}}))
        compat = self.root / 'archives/t/typing-extensions/4.16.0'
        compat.mkdir(parents=True)
        (compat / 'compat.json').write_text('{"source":{"artifacts":[]}}')
        self.out = self.root / 'output'

    def invoke(self, fault='', cache=None, strict=False):
        (self.root / 'fault').write_text(fault)
        args = [sys.executable, '-I', SCRIPT, '--repo', self.root, '--out', self.out,
                '--spec', self.root / 'spec',
                '--sdk', self.root / 'native', '--headers', self.root / 'python-dev']
        if cache:
            args.extend(['--cache', cache])
        if strict:
            library = self.root / 'libpython3.12.so.1.0'
            library.write_bytes(b'CLI forwarding test only')
            args.extend(['--target-libpython', library])
        previous = set(self.out.glob('*'))
        result = subprocess.run(args, cwd=self.root.parent, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, int(bool(fault)), result.stdout + result.stderr)
        directory, = set(self.out.glob('*')) - previous
        report = json.loads((directory / 'summary.json').read_text())
        self.assertEqual(report['repo'], str(self.root))
        self.assertEqual(report['status'], 'failed' if fault else 'passed')
        for step in report['steps']:
            self.assertTrue((directory / step['log']).is_file())
            if 'command' in step:
                self.assertEqual(step['command'][:2], [sys.executable, '-I'])
                self.assertTrue((directory / step['stderr']).is_file())
        return directory, report['steps']

    def test_strict_cross_only_and_link_totals(self):
        _, steps = self.invoke(strict=True)
        for step in steps:
            command = step.get('command', [])
            if step['name'].startswith(('plan-cross-', 'cross-')):
                self.assertEqual(command.count('--target-libpython'), 1)
                self.assertEqual(command[command.index('--target-libpython') + 1], str(self.root / 'libpython3.12.so.1.0'))
                self.assertEqual(step['target_link']['status'], 'strict')
            else:
                self.assertNotIn('--target-libpython', command)
        totals = steps[-1]['target_link']
        self.assertIs(totals['equivalent'], False)
        # Every ELF of the pinned templates; extensions are those named like CPython modules.
        elves = [n for entry in regression.historical_baselines().values() for n in entry['elf_members']]
        expected = dict(elf_members=len(elves), extensions=sum('.cpython-' in n for n in elves),
                        linked_extensions=sum('.cpython-' in n for n in elves), linked_others=0)
        self.assertEqual(expected, dict(elf_members=10, extensions=9, linked_extensions=9, linked_others=0))
        for stage in ('before_sign', 'after_sign'):
            self.assertEqual(totals[stage], expected)

    def test_strict_rejects_downgrade_or_inconsistent_evidence(self):
        for fault, stage, reason in (
            ('pilot-plan', 'plan-cross-aiocsv', 'status=strict'),
            ('pilot-build', 'cross-aiocsv', 'status=strict'),
            ('no-summary', 'cross-aiocsv', 'build summary'),
            ('wrong-library', 'cross-aiocsv', 'library differs'),
            ('wrong-wheel', 'cross-aiocsv', 'after_sign: summary audit'),
            ('unlinked', 'cross-aiocsv', 'before_sign: inconsistent'),
            ('no-after', 'cross-aiocsv', 'after_sign: inconsistent'),
            ('plugin-drift', 'cross-apsw', 'changed during signing'),
        ):
            with self.subTest(fault=fault):
                _, steps = self.invoke(fault, strict=True)
                self.assertEqual(steps[-1]['name'], stage)
                self.assertIn(reason, steps[-1]['error'])

    def test_complete_runs_are_independent(self):
        cache = self.root / 'read only'
        data = cache / self.digest / 'data'
        data.parent.mkdir(parents=True)
        data.write_bytes(b'cached source')
        (cache / 'unrelated').touch()
        first, steps = self.invoke(cache=cache)
        copied = first / 'builds/cache' / self.digest / 'data'
        self.assertFalse(copied.samefile(data))
        self.assertEqual(copied.read_bytes(), data.read_bytes())
        self.assertFalse((first / 'builds/cache/unrelated').exists())
        self.assertEqual([s['name'] for s in steps[:2]], ['validate', 'unittest'])
        self.assertTrue(all(s['status'] == 'passed' for s in steps))
        names = [s['name'] for s in steps]
        for name in VERSIONS:
            for prefix in ('host', 'cross', 'plan-host', 'plan-cross', 'check'):
                self.assertEqual(names.count(f'{prefix}-{name}'), 1)
        self.assertEqual(names[-2:], ['host-typing-extensions', 'totals'])
        baselines = regression.historical_baselines()
        self.assertEqual(steps[-1]['elf_count'], sum(len(b['elf_members']) for b in baselines.values()))
        self.assertEqual(steps[-1]['apsw_suffixless'], 0)
        self.assertIn('not byte equivalence', steps[-1]['scope'])
        second, _ = self.invoke()
        self.assertNotEqual(first, second)
        for step in steps:
            if step['name'].startswith('cross-'):
                for key in ('unsigned', 'signed'):
                    path = Path(step[key]['path'])
                    self.assertTrue(path.is_relative_to(first))
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), step[key]['sha256'])

    def test_failures_never_pass(self):
        for fault, stage in [('validate', 'validate'), ('noisy', 'plan-host-aiocsv'),
                             ('dirty', 'plan-host-aiocsv'), ('escape', 'host-aiocsv'),
                             ('no-pass', 'host-aiocsv'), ('missing', 'cross-aiocsv'),
                             ('check', 'check-aiocsv'), ('unchanged', 'cross-aiocsv')]:
            with self.subTest(fault=fault):
                directory, steps = self.invoke(fault)
                last = steps[-1]
                self.assertEqual((last['name'], last['status']), (stage, 'failed'))
                self.assertTrue(last['error'])
                if fault == 'validate':
                    self.assertEqual(last['returncode'], 2)
                    self.assertIn('validator failed', (directory / last['stderr']).read_text())

    def test_drift_reports_both_stages_and_stops_before_sdk_check(self):
        writer = 'aiohttp/_http_writer.cpython-312-aarch64-linux-ohos.so'
        sqlar = 'apsw/sqlite_extra_binaries/sqlite3_sqlar'
        for fault, name, stages, kind, added, missing in (
            ('unsigned-rename', 'aiocsv', ['unsigned'], 'members', ['aiocsv/unexpected.py'], ['aiocsv/parser.py']),
            ('signed-type', 'acefile', ['signed'], 'elf_members', ['acefile.py'],
             ['acebitstream.cpython-312-aarch64-linux-ohos.so']),
            ('extra', 'apsw', ['unsigned', 'signed'], 'members', [sqlar], []),
            ('missing-elf', 'aiohttp', ['unsigned', 'signed'], 'elf_members', [], [writer]),
        ):
            with self.subTest(fault=fault):
                _, steps = self.invoke(fault)
                last = steps[-1]
                self.assertEqual((last['name'], last['status']), ('cross-' + name, 'failed'))
                for stage in ('unsigned', 'signed'):
                    diff = last[stage]['path_diff'][kind]
                    if stage in stages:
                        self.assertEqual(diff, {'added': added, 'missing': missing})
                        self.assertIn(f'{stage} {kind}:', last['error'])
                        for path in added + missing:
                            self.assertIn(path, last['error'])
                    else:
                        self.assertEqual(diff, {'added': [], 'missing': []})

    def test_bad_cache_is_not_used_or_repaired(self):
        cache = self.root / 'source'
        data = cache / 'cache' / self.digest / 'data'
        data.parent.mkdir(parents=True)
        data.write_bytes(b'corrupt')
        _, steps = self.invoke('bad-cache', cache)
        self.assertEqual(steps[-1]['name'], 'cache')
        self.assertIn('digest mismatch', steps[-1]['error'])
        self.assertEqual(data.read_bytes(), b'corrupt')


if __name__ == '__main__':
    unittest.main()

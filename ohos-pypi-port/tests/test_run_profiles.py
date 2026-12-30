"""Tests for tools/run_profiles.py. The tools it calls are stand-ins written here; no profile,
venv, wheel or SDK is real. Run from the repository root:

    python -I -m unittest discover -s tests
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location('run_profiles', ROOT / 'tools/run_profiles.py')
run_profiles = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_profiles)

SDIST = {'abess': b'abess sdist bytes', 'orjson': b'orjson sdist bytes'}
PREPARE = r'''import argparse, json, os, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument('--profile')
parser.add_argument('--dest', type=Path)
parser.add_argument('--cache', type=Path)
parser.add_argument('--offline', action='store_true')
parser.add_argument('--cxx-bin')
args = parser.parse_args()
with open(os.environ['MOCK_CALLS'], 'a') as log:
    log.write(json.dumps(['prepare', args.profile, str(args.dest), str(args.cache), args.offline, args.cxx_bin]) + '\n')
if os.environ['MOCK_FAIL'] == 'prepare-' + args.profile:
    sys.exit('simulated failure')
(args.dest / 'bin').mkdir(parents=True)  # An existing destination is never acceptable.
python = args.dest / 'bin' / 'python'
python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
python.chmod(0o755)
'''
BUILD = r'''import argparse, hashlib, json, os, sys, tempfile
from pathlib import Path
parser = argparse.ArgumentParser()
for option in ('package', 'version', 'mode'):
    parser.add_argument('--' + option)
parser.add_argument('--out', type=Path)
parser.add_argument('--sdk'); parser.add_argument('--headers')
parser.add_argument('--self-sign', action='store_true')
args = parser.parse_args()
if os.environ['MOCK_FAIL'] == f'{args.package}-{args.mode}':
    sys.exit(3)
port = json.loads((Path(os.environ['MOCK_ROOT']) / 'archives' / args.package[0] / args.package / args.version
                   / 'port.json').read_text())
data = args.out / 'cache' / port['source']['sha256'] / 'data'
seeded = data.is_file()
with open(os.environ['MOCK_CALLS'], 'a') as log:
    log.write(json.dumps(['build', args.package, args.mode, str(args.out), args.sdk, args.headers,
                          args.self_sign, seeded, os.environ.get('OHOS_HOST_CXX_BIN')]) + '\n')
if not seeded:  # What a real offline build must never come to.
    data.parent.mkdir(parents=True)
    data.write_bytes(b'downloaded')
work = Path(tempfile.mkdtemp(prefix=args.package + '-', dir=args.out))
tag = 'cp312-cp312-ohos_aarch64' if args.mode == 'cross' else 'cp312-cp312-linux_x86_64'
wheel = work / 'dist' / f'{args.package}-{args.version}-{tag}.whl'
wheel.parent.mkdir()
wheel.write_bytes(os.urandom(64))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


summary = {'unofficial': True, 'device_tested': False, 'kind': 'port', 'mode': args.mode, 'name': args.package,
           'version': args.version, 'source': port['source'],
           'host_tests': port['test']['commands'] if args.mode == 'host' else [], 'wheel': f'dist/{wheel.name}',
           'audit': {'tag': tag, 'elf_count': 1, 'sha256': digest(wheel)}}
if args.self_sign:
    signed = work / 'dist-signed' / wheel.name
    signed.parent.mkdir()
    signed.write_bytes(wheel.read_bytes() + b'signed')
    summary.update(self_signed_wheel=f'dist-signed/{wheel.name}',
                   signed_audit={'tag': tag, 'elf_count': 1, 'sha256': digest(signed)})
if os.environ['MOCK_TAMPER'] == args.package:
    summary['audit']['sha256'] = '0' * 64
(work / 'local-summary.json').write_text(json.dumps(summary))
'''
SIGN = r'''import argparse, json, os, sys
parser = argparse.ArgumentParser()
parser.add_argument('wheel')
parser.add_argument('--sdk')
parser.add_argument('--check', action='store_true')
args = parser.parse_args()
with open(os.environ['MOCK_CALLS'], 'a') as log:
    log.write(json.dumps(['check', args.wheel, args.sdk, args.check]) + '\n')
if os.environ['MOCK_FAIL'] == 'sign-check':
    sys.exit(2)
print('self-sign')
'''
STEPS = ['prepare-abess', 'prepare-orjson', 'abess-host', 'orjson-host', 'abess-cross', 'abess-sign-check']


def digest(data):
    return hashlib.sha256(data).hexdigest()


class RunProfilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'repo'
        self.source_cache = self.base / 'sdist-cache'
        self.sdk, self.headers = self.base / 'sdk', self.base / 'headers'
        self.deps, self.out = self.base / 'deps', self.base / 'out'
        for directory in (self.sdk, self.headers, self.deps, self.root / 'tools', self.root / 'builders'):
            directory.mkdir(parents=True)
        for name, (version, _) in run_profiles.PROFILES.items():
            recipe = self.root / 'archives' / name[0] / name / version
            recipe.mkdir(parents=True)
            (recipe / 'port.json').write_text(json.dumps({
                'name': name, 'version': version, 'source': {
                    'type': 'sdist', 'url': f'https://example.com/{name}.tar.gz', 'sha256': digest(SDIST[name])},
                'test': {'commands': [f'python tests/test_{name}.py']}}))
            data = self.source_cache / digest(SDIST[name]) / 'data'
            data.parent.mkdir(parents=True)
            data.write_bytes(SDIST[name])
        for path, text in (('tools/prepare_env.py', PREPARE), ('builders/build.py', BUILD),
                           ('tools/sign_wheel.py', SIGN)):
            (self.root / path).write_text(text)
        patcher = mock.patch.dict(os.environ, {'MOCK_ROOT': str(self.root), 'MOCK_CALLS': str(self.base / 'calls'),
                                               'MOCK_FAIL': '', 'MOCK_TAMPER': ''})
        patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, *extra, fail='', tamper=''):
        """Run once; return the exit status, the summary and what the stand-ins were asked to do.

        The run directory is the one main() reports on its first output line, never the newest
        entry of --out chosen by mtime. Run directory names are random and on a filesystem with a
        coarse clock two runs of one test can carry the same mtime, so a loop that ran the tool
        again could read the previous run's summary.json. The directory is also kept as self.run.
        """
        output = io.StringIO()
        with mock.patch.dict(os.environ, {'MOCK_FAIL': fail, 'MOCK_TAMPER': tamper}), \
                redirect_stdout(output), redirect_stderr(io.StringIO()):
            code = run_profiles.main(['--out', str(self.out), '--cache', str(self.deps), '--sdk', str(self.sdk),
                                      '--headers', str(self.headers), *extra], root=self.root)
        reported = [line[len('Profiles: '):] for line in output.getvalue().splitlines()
                    if line.startswith('Profiles: ')]
        run = Path(reported[0]) if reported else None
        self.run = run
        calls = [json.loads(line) for line in (self.base / 'calls').read_text().splitlines()] \
            if (self.base / 'calls').exists() else []
        summary = json.loads((run / 'summary.json').read_text()) if run else None
        return code, summary, calls

    def offline(self, *extra, **options):
        return self.invoke('--offline', '--source-cache', str(self.source_cache), *extra, **options)

    def statuses(self, summary):
        return {step['name']: step['status'] for step in summary['steps']}

    def test_offline_run_seeds_both_sdists_and_passes(self):
        before = sorted(str(path) for path in self.source_cache.rglob('*'))
        code, summary, calls = self.offline()
        self.assertEqual((code, summary['status'], summary['offline']), (0, 'passed', True))
        self.assertEqual(self.statuses(summary), {**dict.fromkeys(STEPS, 'passed'), 'offline-sources': 'passed'})
        prepares = [call for call in calls if call[0] == 'prepare']
        self.assertEqual([(call[1], call[4], call[3]) for call in prepares],
                         [('abess', True, str(self.deps)), ('orjson', True, str(self.deps))])
        run = self.run
        self.assertTrue(all(Path(call[2]).is_relative_to(run) for call in prepares))
        builds = [call for call in calls if call[0] == 'build']
        self.assertEqual([(call[1], call[2], call[7]) for call in builds],
                         [('abess', 'host', True), ('abess', 'cross', True), ('orjson', 'host', True)])
        self.assertTrue(all(Path(call[3]).is_relative_to(run) for call in builds))
        cross, = [call for call in builds if call[2] == 'cross']
        self.assertEqual((cross[4], cross[5], cross[6]), (str(self.sdk), str(self.headers), True))
        self.assertTrue(all(call[6] is False for call in builds if call[2] == 'host'))
        check, = [call for call in calls if call[0] == 'check']
        self.assertEqual(check[2], str(self.sdk))
        # Every step has its own log; the source cache is read-only for the run.
        self.assertEqual(sorted(str(path) for path in self.source_cache.rglob('*')), before)
        for name, directory in (('abess', 'abess-host'), ('orjson', 'orjson-host'), ('abess', 'abess-cross')):
            entries = list((run / directory / 'cache').iterdir())
            self.assertEqual([path.name for path in entries], [digest(SDIST[name])])
            self.assertEqual((entries[0] / 'data').read_bytes(), SDIST[name])
        steps = {step['name']: step for step in summary['steps']}
        self.assertEqual(steps['abess-host']['wheel'], 'abess-0.4.11-cp312-cp312-linux_x86_64.whl')
        self.assertEqual(steps['abess-cross']['wheel'], 'abess-0.4.11-cp312-cp312-ohos_aarch64.whl')
        self.assertNotEqual(steps['abess-cross']['signed_wheel_sha256'], steps['abess-cross']['wheel_sha256'])
        self.assertTrue(check[1].endswith('/dist-signed/' + steps['abess-cross']['signed_wheel'])
                        and check[1].startswith(str(run / 'abess-cross') + '/'))
        self.assertEqual(sorted(path.name for path in run.glob('*.log')),
                         sorted(step['log'] for step in summary['steps'] if 'log' in step))

    def test_offline_missing_or_corrupt_sdist_launches_nothing(self):
        (self.source_cache / digest(SDIST['orjson']) / 'data').unlink()
        code, summary, calls = self.offline()
        self.assertEqual((code, summary['status'], calls), (1, 'failed', []))
        self.assertIn('not a regular file in the source cache', summary['steps'][0]['error'])
        self.assertEqual(self.statuses(summary), {'offline-sources': 'failed', **dict.fromkeys(STEPS, 'skipped')})
        run = self.run
        self.assertFalse((run / 'abess-host').exists())

    def test_offline_wrong_digest_or_unpinned_resource_is_refused(self):
        data = self.source_cache / digest(SDIST['orjson']) / 'data'
        data.write_bytes(b'not the orjson sdist')
        code, summary, calls = self.offline()
        self.assertEqual((code, calls), (1, []))
        self.assertIn('digest mismatch', summary['steps'][0]['error'])
        data.write_bytes(SDIST['orjson'])
        config = self.root / 'archives/a/abess/0.4.11/build'
        config.mkdir()
        for resources, message in (({'eigen': {'sha256': 'f' * 64}}, 'not a regular file'),
                                   ({'eigen': {'sha256': 'unknown'}}, 'no pinned sha256')):
            (config / 'build.json').write_text(json.dumps({'resources': resources}))
            code, summary, calls = self.offline()
            self.assertEqual((code, calls), (1, []))
            self.assertIn(message, summary['steps'][0]['error'])

    def test_online_run_downloads_and_omits_offline(self):
        code, summary, calls = self.invoke()
        self.assertEqual((code, summary['status'], summary['offline']), (0, 'passed', False))
        prepares = [call for call in calls if call[0] == 'prepare']
        self.assertEqual([call[4] for call in prepares], [False, False])
        self.assertEqual([call[7] for call in calls if call[0] == 'build'], [False, False, False])

    def test_failures_are_reported_independently(self):
        cases = [
            ('prepare-orjson', '', {'prepare-orjson': 'failed', 'orjson-host': 'skipped'}),
            ('orjson-host', '', {'orjson-host': 'failed'}),
            ('abess-cross', '', {'abess-cross': 'failed', 'abess-sign-check': 'skipped'}),
            ('sign-check', '', {'abess-sign-check': 'failed'}),
            ('', 'orjson', {'orjson-host': 'failed'}),
        ]
        for fail, tamper, expected in cases:
            with self.subTest(fail=fail, tamper=tamper):
                (self.base / 'calls').unlink(missing_ok=True)
                code, summary, calls = self.offline(fail=fail, tamper=tamper)
                self.assertEqual((code, summary['status']), (1, 'failed'))
                statuses = self.statuses(summary)
                for name in ['offline-sources', *STEPS]:
                    self.assertEqual(statuses[name], expected.get(name, 'passed'), name)
                steps = {step['name']: step for step in summary['steps']}
                self.assertEqual(sorted(name for name, status in expected.items() if status == 'failed'),
                                 sorted(name for name, status in statuses.items() if status == 'failed'))
                for name, status in expected.items():
                    if status == 'skipped':
                        self.assertTrue(steps[name]['reason'].endswith('did not pass'), steps[name])
                failed = [steps[name] for name, status in expected.items() if status == 'failed']
                if tamper:
                    self.assertIn('wheel digest differs from the summary', failed[0]['error'])
                elif fail:
                    self.assertIn('exited with', failed[0]['error'])
                    self.assertEqual(failed[0]['returncode'], 3 if fail in ('orjson-host', 'abess-cross') else 1 if fail == 'prepare-orjson' else 2)

    def test_missing_tool_fails_its_steps_only(self):
        (self.root / 'tools/prepare_env.py').unlink()
        code, summary, calls = self.offline()
        self.assertEqual((code, calls), (1, []))
        statuses = self.statuses(summary)
        self.assertEqual([statuses[name] for name in STEPS], ['failed', 'failed', 'skipped', 'skipped', 'skipped', 'skipped'])
        self.assertIn('missing tool: tools/prepare_env.py', summary['steps'][1]['error'])

    def test_each_run_uses_a_new_directory(self):
        self.offline()
        self.offline()
        runs = sorted(path.name for path in self.out.iterdir())
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(run.startswith('profiles-') for run in runs))

    def test_cxx_bin_reaches_only_the_abess_precheck_and_abess_host_build(self):
        cxx = self.base / 'tools/venv/bin/c++'
        cxx.parent.mkdir(parents=True)
        cxx.write_text('#!/bin/sh\nexit 0\n')
        cxx.chmod(0o755)
        leaked = str(self.base / 'elsewhere/c++')
        with mock.patch.dict(os.environ, {'OHOS_HOST_CXX_BIN': leaked}):
            code, summary, calls = self.offline('--cxx-bin', str(cxx))
            self.assertEqual((code, summary['status'], summary['cxx_bin']), (0, 'passed', str(cxx)))
            prepares = {call[1]: call for call in calls if call[0] == 'prepare'}
            self.assertEqual((prepares['abess'][5], prepares['orjson'][5]), (str(cxx), None))
            builds = {(call[1], call[2]): call[8] for call in calls if call[0] == 'build'}
            self.assertEqual(builds, {('abess', 'host'): str(cxx), ('orjson', 'host'): None,
                                      ('abess', 'cross'): None})
            steps = {step['name']: step for step in summary['steps']}
            self.assertEqual(sorted(name for name, step in steps.items() if step.get('environment')),
                             ['abess-host'])
            self.assertEqual(steps['abess-host']['environment'], 'OHOS_HOST_CXX_BIN')
            # Without --cxx-bin nothing inherits the variable from the invoking environment.
            (self.base / 'calls').unlink()
            code, summary, calls = self.offline()
            self.assertEqual((code, summary['cxx_bin']), (0, None))
            self.assertTrue(all(call[5] is None for call in calls if call[0] == 'prepare'))
            self.assertTrue(all(call[8] is None for call in calls if call[0] == 'build'))
            (cxx.parent / 'host-tools').mkdir()
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                run_profiles.main(['--out', str(self.out), '--cache', str(self.deps), '--sdk', str(self.sdk),
                                   '--headers', str(self.headers), '--cxx-bin', str(cxx.parent)], root=self.root)

    def test_argument_checks(self):
        good = ['--out', str(self.out), '--cache', str(self.deps), '--sdk', str(self.sdk), '--headers', str(self.headers)]
        cases = [
            [*good, '--offline'],  # --offline without --source-cache
            ['--out', str(self.source_cache / 'runs'), *good[2:], '--offline', '--source-cache', str(self.source_cache)],
            ['--out', str(self.deps / 'runs'), *good[2:]],  # inside the dependency cache
            good[:6] + good[8:],  # no --sdk
            good[:6] + ['--sdk', str(self.base / 'missing'), *good[8:]],
        ]
        for argv in cases:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                run_profiles.main(argv, root=self.root)
            self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.out.exists())
        self.assertEqual(sorted(path.name for path in self.source_cache.iterdir()),
                         sorted(digest(data) for data in SDIST.values()))
        self.assertEqual(list(self.deps.iterdir()), [])


if __name__ == '__main__':
    unittest.main()

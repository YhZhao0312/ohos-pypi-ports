"""Offline checks for the isolated host environment bootstrap."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_env', ROOT / 'tools/prepare_env.py')
prepare_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_env)


def sample_wheel(path):
    # A self-contained, pure Python test wheel; no index, build backend or external fixtures.
    info = 'tiny_demo-1.0.dist-info'
    files = {
        'tiny_demo.py': 'def main():\n    print("tiny")\n',
        f'{info}/WHEEL': 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
        f'{info}/METADATA': 'Metadata-Version: 2.1\nName: tiny-demo\nVersion: 1.0\n',
        f'{info}/entry_points.txt': '[console_scripts]\ntiny-demo = tiny_demo:main\n',
    }
    files[f'{info}/RECORD'] = ''.join(f'{name},,\n' for name in [*files, f'{info}/RECORD'])
    with zipfile.ZipFile(path, 'w') as archive:
        for name, contents in files.items():
            archive.writestr(name, contents)
    return hashlib.sha256(path.read_bytes()).hexdigest()


# The bootstrap ends in builders/build.py host mode and its sandbox, which exist only on a Linux
# x86_64 build host.
@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'x86_64', '需要 Linux x86_64 构建主机')
class PrepareEnvTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'project'
        patcher = mock.patch.object(prepare_env, 'ROOT', self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dest = self.root / 'new' / 'venv'
        self.cache = self.root / 'cache'
        self.profile = self.repo / 'builders/profiles/orjson'
        self.profile.mkdir(parents=True)
        self.builder = self.repo / 'builders/build.py'
        self.installer = self.profile / 'install.py'
        self.lock = self.profile / 'requirements.lock'
        self.wheels = self.cache / 'wheels/orjson'
        self.wheels.mkdir(parents=True)
        self.wheel = self.wheels / 'tiny_demo-1.0-py3-none-any.whl'
        self.digest = sample_wheel(self.wheel)
        self.pin = f'tiny-demo==1.0 --hash=sha256:{self.digest}\n'
        self.lock.write_text(self.pin)
        self.installer.write_text('raise AssertionError("unexpected install.py")')
        self.builder.write_text('raise AssertionError("unexpected builder")')
        self.plan = {'kind': 'port', 'mode': 'host', 'port': {'name': 'orjson', 'version': '3.13.0'}}
        self.output = io.StringIO()

    def prepare(self, *, offline=True):
        with contextlib.redirect_stdout(self.output):
            return prepare_env.prepare('orjson', self.dest, self.cache, offline)

    def test_refuse_existing_dest_and_overlaps(self):
        existing = self.root / 'existing'
        existing.mkdir()
        file = existing / 'keep'
        file.write_text('preserve')
        for dest, cache in ((existing, self.cache), (file, self.cache), (self.dest, self.dest),
                            (self.dest, self.dest / 'cache'), (self.cache / 'venv', self.cache),
                            (self.profile / 'venv', self.cache), (self.dest, self.repo / 'archives'),
                            (self.dest, file), (self.dest, self.root / 'invalid/../cache')):
            with self.subTest(dest=dest, cache=cache), self.assertRaises(ValueError):
                prepare_env.check_paths(dest, cache)
        self.assertEqual(file.read_text(), 'preserve')
        (existing / 'pyvenv.cfg').touch()
        with self.assertRaisesRegex(ValueError, 'existing virtual environment'):
            prepare_env.check_paths(existing / 'new', self.cache)
        self.assertFalse(self.dest.exists())

    def test_reject_linked_input_and_output_paths(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.cache, target_is_directory=True)
        dangling = self.root / 'dangling'
        dangling.symlink_to(self.dest)
        for dest, cache in ((alias / 'env', self.root / 'other'), (self.dest, alias), (dangling, self.cache)):
            with self.subTest(dest=dest, cache=cache), self.assertRaisesRegex(ValueError, 'symlink'):
                prepare_env.check_paths(dest, cache)
        for path in (self.installer, self.lock, self.builder, self.wheel, self.wheels):
            with self.subTest(path=path):
                original = path.rename(path.with_name(path.name + '.real'))
                path.symlink_to(original)
                with self.assertRaisesRegex(ValueError, 'symlink|regular wheel'):
                    self.prepare()
                path.unlink()
                original.rename(path)
        self.assertFalse(self.dest.exists())

    def test_reject_untrusted_profiles_and_lock_directives(self):
        with self.assertRaisesRegex(ValueError, 'profile'):
            prepare_env.prepare('../orjson', self.dest, self.cache, True)
        for text in ('', '# no pins', 'tiny-demo==1.0', 'tiny-demo @ https://example.invalid/demo.whl',
                     self.pin + '-r other.txt', self.pin + '--extra-index-url https://example.invalid',
                     self.pin.replace('1.0', '*'), self.pin.replace(self.digest, 'f' * 63),
                     self.pin + self.pin.replace('tiny-demo', 'TINY_demo')):
            self.lock.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(self.dest.exists())

    def test_offline_missing_or_bad_digest_stops_before_venv(self):
        with mock.patch.object(subprocess, 'run') as run:
            self.wheel.write_bytes(b'bad')
            for missing in (False, True):
                if missing:
                    self.wheel.unlink()
                with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'offline.*tiny-demo'):
                    self.prepare()
            run.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.assertNotIn('READY:', self.output.getvalue())

    def test_offline_invocations_use_final_interpreter_and_root_cache(self):
        response = subprocess.CompletedProcess([], 0, json.dumps(self.plan))
        with (mock.patch.dict(os.environ, {'PIP_INDEX_URL': 'https://example.invalid', 'PYTHONPATH': '/bad'}),
              mock.patch.object(subprocess, 'run', return_value=response) as run):
            python = self.prepare()
        self.assertEqual(python, self.dest / 'bin/python')
        self.assertEqual(run.call_count, 5)
        commands = []
        for call in run.call_args_list:
            args = call.args[0]
            self.assertIn('--unshare-net', args)
            self.assertTrue(call.kwargs['check'])
            env = call.kwargs['env']
            self.assertEqual(env['PIP_CONFIG_FILE'], os.devnull)
            self.assertNotIn('PYTHONPATH', env)
            self.assertNotIn('PIP_INDEX_URL', env)
            commands.append(args[args.index('--') + 1:])
        self.assertEqual(commands[0], [sys.executable, '-I', '-m', 'venv', self.dest])
        for command in commands[1:]:
            self.assertEqual(command[:2], [python, '-I'])
        for option in ('--isolated', '--disable-pip-version-check', '--no-index', '--require-hashes',
                       '--only-binary=:all:', '--no-deps', '--find-links', self.lock):
            self.assertIn(option, commands[1])
        self.assertEqual(commands[2][2:], [self.installer, '--cache', self.cache, '--offline'])
        self.assertEqual(commands[3][-1], 'check')
        self.assertEqual(commands[4][2:], [self.builder, '--package', 'orjson', '--version', '3.13.0',
                                          '--mode', 'host', '--plan'])
        self.assertIn('READY:', self.output.getvalue())

    def test_online_fill_uses_only_pypi_then_installs_locally(self):
        data = self.wheel.read_bytes()
        self.wheel.unlink()

        def fake_run(args, **kwargs):
            if 'download' in args:
                self.assertEqual(args[args.index('--index-url') + 1], 'https://pypi.org/simple')
                self.assertIn('--require-hashes', args)
                self.assertIn('--only-binary=:all:', args)
                self.assertIn('--no-deps', args)
                self.assertEqual(args[-1].read_text(), self.pin)
                (Path(args[args.index('--dest') + 1]) / self.wheel.name).write_bytes(data)
            if 'install' in args:
                self.assertIn('--no-index', args)
                self.assertEqual(self.wheel.read_bytes(), data)
            if self.installer in args:
                self.assertNotIn('--offline', args)
                self.assertEqual(args[-1], self.cache)
            return subprocess.CompletedProcess(args, 0, json.dumps(self.plan))

        with mock.patch.object(subprocess, 'run', side_effect=fake_run) as run:
            self.prepare(offline=False)
        self.assertEqual(run.call_count, 6)
        self.assertEqual(list(self.wheels.iterdir()), [self.wheel])

    def test_cxx_bin_is_an_executable_file_passed_only_to_the_abess_preflight(self):
        profile = self.repo / 'builders/profiles/abess'
        profile.mkdir()
        (profile / 'requirements.lock').write_text(self.pin)
        (profile / 'install.py').write_text('raise AssertionError("unexpected install.py")')
        wheels = self.cache / 'wheels/abess'
        wheels.mkdir()
        (wheels / self.wheel.name).hardlink_to(self.wheel)
        cxx = self.root / 'tools/bin/c++'
        cxx.parent.mkdir(parents=True)
        cxx.write_text('#!/bin/sh\nexit 0\n')
        cxx.chmod(0o755)
        plan = {'kind': 'port', 'mode': 'host', 'port': {'name': 'abess', 'version': '0.4.11'}}
        response = subprocess.CompletedProcess([], 0, json.dumps(plan))
        dest = self.root / 'abess-venv'
        with mock.patch.object(subprocess, 'run', return_value=response) as run, contextlib.redirect_stdout(self.output):
            self.assertEqual(prepare_env.prepare('abess', dest, self.cache, True, cxx), dest / 'bin/python')
        self.assertIn('READY:', self.output.getvalue())
        calls = [call.args[0] for call in run.call_args_list]
        # The compiler reaches the preflight only, inside the network-less sandbox.
        self.assertEqual([index for index, args in enumerate(calls) if '--cxx-bin' in args], [2])
        self.assertEqual(calls[2][calls[2].index('--') + 1 + 2:],
                         [profile / 'install.py', '--cache', self.cache, '--offline', '--cxx-bin', cxx])
        self.assertTrue(all('--unshare-net' in args for args in calls))
        with mock.patch.object(subprocess, 'run') as unused, self.assertRaisesRegex(ValueError, 'only used by the abess'):
            prepare_env.prepare('orjson', self.root / 'orjson-venv', self.cache, True, cxx)
        unused.assert_not_called()
        plain = self.root / 'plain'
        plain.write_text('not executable')
        for number, bad in enumerate((cxx.parent, Path('c++'), self.root / 'missing', plain, str(cxx) + ':x')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'absolute executable file'):
                prepare_env.prepare('abess', self.root / f'bad-{number}', self.cache, True, bad)
        self.assertFalse(any((self.root / f'bad-{number}').exists() for number in range(5)))
        self.assertFalse((self.root / 'orjson-venv').exists())

    def test_online_fill_never_overwrites_cached_wheels(self):
        data = self.wheel.read_bytes()
        self.wheel.write_bytes(b'corrupted cache entry')

        def fake_run(args, **kwargs):
            if 'download' in args:
                (Path(args[args.index('--dest') + 1]) / self.wheel.name).write_bytes(data)
            return subprocess.CompletedProcess(args, 0, json.dumps(self.plan))

        with mock.patch.object(subprocess, 'run', side_effect=fake_run), self.assertRaises(OSError):
            self.prepare(offline=False)
        self.assertEqual(self.wheel.read_bytes(), b'corrupted cache entry')
        self.assertNotIn('READY:', self.output.getvalue())

    def test_failed_installer_or_invalid_plan_never_announces_readiness(self):
        for index, failure in enumerate(('installer', 'pip check', 'plan')):
            self.dest = self.root / f'failed-{index}'

            def fake_run(args, **kwargs):
                if ((failure == 'installer' and self.installer in args)
                        or (failure == 'pip check' and args[-1] == 'check')):
                    raise subprocess.CalledProcessError(1, args)
                return subprocess.CompletedProcess(args, 0, '{"mode":"cross"}')

            with (self.subTest(failure=failure), mock.patch.object(subprocess, 'run', side_effect=fake_run),
                  self.assertRaises((ValueError, subprocess.CalledProcessError))):
                self.prepare()
            self.assertNotIn('READY:', self.output.getvalue())

    @unittest.skipUnless(Path(prepare_env.BWRAP).is_file() and sys.version_info[:2] == (3, 12),
                         'requires the Linux CPython 3.12 pilot with bubblewrap')
    def test_real_offline_venv_with_small_local_wheel(self):
        self.installer.write_text('''import sys, socket, tiny_demo
from pathlib import Path
assert sys.flags.isolated and sys.prefix != sys.base_prefix
assert sys.argv[1] == '--cache' and sys.argv[3] == '--offline'
assert (Path(sys.argv[2]) / 'wheels/orjson').is_dir()
assert not any(name != 'lo' for _, name in socket.if_nameindex())
assert Path(tiny_demo.__file__).is_relative_to(sys.prefix)
''')
        self.builder.write_text(f'''import sys, json, tiny_demo
assert sys.flags.isolated and sys.argv[-1] == '--plan'
print(json.dumps({self.plan!r}))
''')
        python = self.prepare()
        self.assertTrue(python.is_file())
        self.assertEqual((self.dest / 'bin/tiny-demo').read_bytes().splitlines()[0], f'#!{python}'.encode())
        self.assertIn('READY:', self.output.getvalue())


if __name__ == '__main__':
    unittest.main()

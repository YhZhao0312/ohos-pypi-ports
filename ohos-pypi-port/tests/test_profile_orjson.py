"""Offline tests for the orjson Rust profile. No actual compiler or network is required."""
import hashlib
import importlib.util
import io
from pathlib import Path
import platform
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


PROFILE = Path(__file__).resolve().parents[1] / 'builders/profiles/orjson'
spec = importlib.util.spec_from_file_location('orjson_install', PROFILE / 'install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


# The installer refuses any host but the Linux x86_64 CPython 3.12 build host.
@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'x86_64', '需要 Linux x86_64 构建主机')
class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / 'cache'
        self.archives = self.cache / 'toolchains/orjson'
        self.archives.mkdir(parents=True)
        self.prefix = self.root / 'venv'
        (self.prefix / 'bin').mkdir(parents=True)
        (self.prefix / 'lib').mkdir()
        (self.prefix / 'pyvenv.cfg').touch()
        self.enterContext(mock.patch.object(sys, 'prefix', str(self.prefix)))
        self.urlopen = self.enterContext(mock.patch.object(installer.urllib.request, 'urlopen'))
        self.enterContext(mock.patch.dict(installer.DIGESTS))

    def archive(self, component, member, kind=tarfile.REGTYPE):
        stem = f'{component}-{installer.VERSION}-{installer.TARGET}'
        file = self.archives / (stem + '.tar.xz')
        package = component if component != 'rust-std' else 'rust-std-' + installer.TARGET
        with tarfile.open(file, 'w:xz') as tar:
            entry = tarfile.TarInfo(f'{stem}/{package}/{member}')
            entry.type = kind
            entry.size = 4 if entry.isfile() else 0
            entry.mode = 0o4755
            tar.addfile(entry, io.BytesIO(b'test'))
            tar.addfile(tarfile.TarInfo(f'{stem}/install.sh'))
        installer.DIGESTS[component] = hashlib.sha256(file.read_bytes()).hexdigest()
        return file

    def test_install_only_in_venv(self):
        self.archive('rustc', 'bin/rustc')
        self.archive('cargo', 'bin/cargo')
        self.archive('rust-std', f'lib/rustlib/{installer.TARGET}/lib/libstd-test.rlib')
        installer.install(self.cache, True)
        self.urlopen.assert_not_called()
        self.assertEqual((self.prefix / 'bin/rustc').stat().st_mode & 0o7777, 0o755)
        self.assertEqual((self.prefix / 'bin/cargo').read_bytes(), b'test')
        self.assertEqual((self.prefix / 'bin/cc').readlink(), Path('/usr/bin/gcc'))
        self.assertFalse(list(self.prefix.rglob('install.sh')))
        with self.assertRaisesRegex(ValueError, 'not overwriting'):
            installer.install(self.cache, True)

    def test_refuse_base_interpreter(self):
        with mock.patch.object(sys, 'base_prefix', sys.prefix), self.assertRaisesRegex(ValueError, 'virtual'):
            installer.install(self.cache, False)
        self.urlopen.assert_not_called()

    def test_missing_or_corrupt_offline(self):
        with self.assertRaisesRegex(ValueError, 'offline'):
            installer.install(self.cache, True)
        self.archive('rustc', 'bin/rustc').write_bytes(b'broken')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            installer.install(self.cache, True)
        self.urlopen.assert_not_called()
        self.assertFalse(list((self.prefix / 'bin').iterdir()))

    def test_bad_download_not_cached(self):
        response = io.BytesIO(b'corrupt')
        response.url = installer.DIST + f'rustc-{installer.VERSION}-{installer.TARGET}.tar.xz'
        self.urlopen.return_value = response
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            installer.install(self.cache, False)
        self.assertFalse(list(self.archives.iterdir()))

    def test_archive_traversal_and_links(self):
        for i, (member, kind) in enumerate([('lib/../../escape', tarfile.REGTYPE), ('lib/link', tarfile.SYMTYPE),
                                            ('lib/link', tarfile.LNKTYPE), ('lib/fifo', tarfile.FIFOTYPE)]):
            with self.subTest(member=member, kind=kind):
                path = self.archive('rustc', member, kind)
                with self.assertRaisesRegex(ValueError, 'unsafe Rust member'):
                    installer.extract(path, 'rustc', self.root / f'extract-{i}')
                path.unlink()
        self.assertFalse((self.root / 'escape').exists())

    def test_no_cache_symlinks(self):
        path = self.archive('rustc', 'bin/rustc')
        original = path.rename(self.root / 'outside')
        path.symlink_to(original)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            installer.install(self.cache, True)
        self.urlopen.assert_not_called()


if __name__ == '__main__':
    unittest.main()

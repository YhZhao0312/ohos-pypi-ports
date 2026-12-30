"""Offline tests. Set PORTS_TEST_CACHE to also replay the four pilot recipes."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from common import resources


def spec(data=b'', kind='file'):
    return {'type': kind, 'url': 'https://example.org/data', 'sha256': hashlib.sha256(data).hexdigest()}


def config(resource, *steps):
    return {'schema_version': 1, 'resources': {'input': resource}, 'prepare': list(steps)}


FETCH = {'action': 'fetch', 'resource': 'input'}
COPY = dict(FETCH, action='copy', target='source', destination='tests/__init__.py')
EXTRACT = dict(FETCH, action='extract', target='resources', destination='vendor')
OVERLAY = dict(FETCH, action='overlay', target='source', destination='.',
               strip_components=1, include=['tests/keep'])
UNSAFE = ('', '/absolute', '..', '../file', 'dir/../file', 'dir//file', 'dir/./file',
          'C:/file', 'dir\\file', 'bad\x00name', 'bad\nname')


def tar_bytes(*entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as archive:
        for name, kind in entries:
            member = tarfile.TarInfo(name)
            member.type = kind
            if member.islnk() or member.issym():
                member.linkname = 'root/tests/keep'
            data = name.encode() if member.isfile() else b''
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return out.getvalue()


def zip_bytes(name, mode=stat.S_IFREG | 0o755):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        member = zipfile.ZipInfo(name)
        member.external_attr = mode << 16
        archive.writestr(member, b'payload')
    return out.getvalue()


class ValidationTests(unittest.TestCase):
    def test_optional_sections(self):
        self.assertIsNone(resources.validate_config({}))
        tools = {'requires': ['cmake', 'ninja', 'g++']}
        options = {'build_isolation': False}
        resources.validate_config({'schema_version': 1, 'toolchain': tools, 'options': options})
        resources.validate_config(config(spec(kind='archive'), FETCH, COPY, EXTRACT, OVERLAY))

    def test_invalid_declarations_even_when_unused(self):
        for invalid in (None, [], {'resources': {}}, {'schema_version': True}, {'schema_version': 2}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resources.validate_config(invalid)
        for invalid in ({'unexpected': 1}, {'resources': []}, {'resources': {'../x': spec()}},
                        {'prepare': {}}, {'prepare': [FETCH]}, {'toolchain': []},
                        {'toolchain': {'path': '/tmp'}}, {'toolchain': {'requires': 'gcc'}},
                        {'toolchain': {'requires': ['cc', 'cc']}}, {'toolchain': {'requires': ['../cc']}},
                        {'options': {'build_isolation': True}}, {'options': {'build_isolation': 0}},
                        {'options': {'unknown': False}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resources.validate_config({'schema_version': 1, **invalid})
        for invalid in (None, {}, {'url': spec()['url'], 'sha256': spec()['sha256']},
                        dict(spec(), type='sdist'), dict(spec(), type='git'), dict(spec(), extra=True),
                        dict(spec(), sha256='A' * 64), dict(spec(), sha256='0' * 63), dict(spec(), sha256=None),
                        dict(spec(), url='http://example.org'), dict(spec(), url='https:///path'),
                        dict(spec(), url='https://user@example.org/data')):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resources.validate_config(config(invalid))

    def test_invalid_steps(self):
        for step in (None, {}, dict(FETCH, resource='missing'), dict(FETCH, action='run'),
                     dict(FETCH, destination='here'), dict(COPY, target='work'), dict(COPY, destination='.'),
                     dict(COPY, overwrite=True), dict(EXTRACT, strip_components=-1),
                     dict(EXTRACT, strip_components=True), dict(EXTRACT, include=['x']),
                     dict(OVERLAY, target='resources'), dict(OVERLAY, strip_components=0),
                     dict(OVERLAY, include=[]), dict(OVERLAY, include=['x', 'x']), dict(OVERLAY, include='x')):
            with self.subTest(step=step), self.assertRaises(ValueError):
                resources.validate_config(config(spec(kind='archive'), step))
        for step in (EXTRACT, OVERLAY):
            with self.assertRaises(ValueError):
                resources.validate_config(config(spec(), step))

    def test_unsafe_paths(self):
        for name in UNSAFE:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    resources.relative(ROOT, name)
                for step in (dict(COPY, destination=name), dict(OVERLAY, include=[name])):
                    with self.assertRaises(ValueError):
                        resources.validate_config(config(spec(kind='archive'), step))

    def test_schema_and_pilot_configs(self):
        schema = json.loads((ROOT / 'builders/schemas/build.schema.json').read_text())
        self.assertEqual(schema['$schema'], 'https://json-schema.org/draft/2020-12/schema')
        defs = schema['$defs']
        path = re.compile(defs['path']['pattern'])
        for unsafe in UNSAFE:
            self.assertIsNone(path.fullmatch(unsafe))
        for recipe in (ROOT / 'archives/a').glob('*/*/build/build.json'):
            data = json.loads(recipe.read_text())
            resources.validate_config(data)
            for item in data['resources'].values():
                for key in ('sha256', 'url'):
                    self.assertRegex(item[key], defs['resource']['properties'][key]['pattern'])
            for step in data['prepare']:
                self.assertEqual(set(step), set(defs[step['action']]['required']))
                for name in step.get('include', []):
                    self.assertIsNotNone(path.fullmatch(name))


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.work / 'source'
        self.source.mkdir()
        self.target = self.work / 'resources'
        self.target.mkdir()
        self.cache = self.work / 'cache'
        self.opener = self.enterContext(mock.patch('urllib.request.build_opener'))
        self.opener.return_value.open.side_effect = AssertionError('unexpected download')

    def seed(self, data, kind='archive'):
        item = spec(data, kind)
        path = self.cache / item['sha256'] / 'data'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return item, path

    def prepare(self, item, *steps):
        resources.prepare_inputs(config(item, *steps), self.work, self.source, self.cache)

    def respond(self, data, url='https://mirror.example.org/file'):
        response = io.BytesIO(data)
        response.url = url
        self.opener.return_value.open.side_effect = [response]

    def test_fetch_only_and_cache_revalidation(self):
        item = spec(b'payload')
        self.respond(b'payload')
        self.prepare(item, FETCH)
        self.assertFalse(list(self.source.iterdir()) or list(self.target.iterdir()))
        path = self.cache / item['sha256'] / 'data'
        self.assertEqual(resources.fetch(item, self.cache), path)
        path.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            resources.fetch(item, self.cache)
        self.opener.return_value.open.assert_called_once()

    def test_fetch_publishes_an_independent_copy_never_a_hard_link(self):
        # The device's user file system refuses hard links: the entry must be a copied file.
        item = spec(b'payload')
        self.respond(b'payload')
        with mock.patch.object(Path, 'hardlink_to', side_effect=AssertionError('hard link')), \
                mock.patch.object(os, 'link', side_effect=AssertionError('hard link')):
            path = resources.fetch(item, self.cache)
        self.assertEqual(path, self.cache / item['sha256'] / 'data')
        self.assertEqual(path.read_bytes(), b'payload')
        self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual([entry.name for entry in self.cache.iterdir()], [item['sha256']])

    def test_fetch_keeps_an_entry_another_build_published_first(self):
        item = spec(b'payload')
        self.respond(b'payload')
        path = self.cache / item['sha256'] / 'data'
        verify = resources.verify

        def racing_verify(target, digest):
            verify(target, digest)
            if target != path and not path.exists():
                # Another build publishes the entry between our download and our publication.
                # fetch() has already created the entry's directory before downloading.
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'payload')
                os.utime(path, (1_000_000_000, 1_000_000_000))
        with mock.patch.object(resources, 'verify', side_effect=racing_verify):
            self.assertEqual(resources.fetch(item, self.cache), path)
        # The existing entry was verified and left exactly as the other build wrote it.
        self.assertEqual(path.read_bytes(), b'payload')
        self.assertEqual(path.stat().st_mtime, 1_000_000_000)
        self.assertEqual(path.stat().st_nlink, 1)
        self.opener.return_value.open.assert_called_once()
        # An entry that lost the race to a corrupt file is refused rather than replaced.
        path.unlink()
        self.respond(b'payload')

        def corrupting_verify(target, digest):
            if target != path and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'corrupt')
            verify(target, digest)
        with mock.patch.object(resources, 'verify', side_effect=corrupting_verify), \
                self.assertRaisesRegex(ValueError, 'hash mismatch'):
            resources.fetch(item, self.cache)
        self.assertEqual(path.read_bytes(), b'corrupt')
        item = spec(b'data')
        for url in ('https://example.org/file', 'http://example.org/file'):
            self.respond(b'wrong', url)
            with self.assertRaises(ValueError):
                resources.fetch(item, self.cache)
            self.assertFalse((self.cache / item['sha256'] / 'data').exists())
        with self.assertRaises(ValueError):
            resources._HTTPSRedirect().redirect_request(None, None, 302, '', {}, 'http://example.org/')

    def test_validation_precedes_download(self):
        with self.assertRaises(ValueError):
            self.prepare(spec(), FETCH, dict(COPY, destination='../escape'))
        self.opener.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_empty_file_and_exclusive_copy(self):
        item, _ = self.seed(b'', 'file')
        self.prepare(item, COPY)
        path = self.source / COPY['destination']
        self.assertEqual(path.read_bytes(), b'')
        path.write_bytes(b'original')
        with self.assertRaises(FileExistsError):
            self.prepare(item, COPY)
        self.assertEqual(path.read_bytes(), b'original')

    def test_reject_links_even_inside_root_or_dangling(self):
        item, cached = self.seed(b'', 'file')
        (self.source / 'real').mkdir()
        (self.source / 'tests').symlink_to('real')
        with self.assertRaises(ValueError):
            self.prepare(item, COPY)
        cached.unlink()
        cached.symlink_to(self.work / 'missing')
        with self.assertRaises(ValueError):
            resources.fetch(item, self.cache)
        self.opener.assert_not_called()
        with self.assertRaises(ValueError):
            resources.verify(cached, item['sha256'])
        with self.assertRaises(ValueError):
            resources.relative(self.source / 'tests', 'child')

    def test_cache_directory_links(self):
        item = spec()
        self.cache.mkdir()
        (self.cache / item['sha256']).symlink_to(self.target)
        (self.target / 'data').write_bytes(b'')
        with self.assertRaises(ValueError):
            resources.fetch(item, self.cache)
        link = self.work / 'linked-cache'
        link.symlink_to(self.target)
        with self.assertRaises(ValueError):
            resources.fetch(item, link)
        self.opener.assert_not_called()

    def test_unpack_single_root(self):
        for i, data in enumerate((tar_bytes(('pkg/main', tarfile.REGTYPE)), zip_bytes('pkg/main'))):
            _, archive = self.seed(data)
            dest = self.work / str(i)
            root = resources.unpack(archive, dest)
            self.assertEqual(root, dest / 'pkg')
            self.assertTrue((root / 'main').is_file())
            with self.assertRaises(FileExistsError):
                resources.unpack(archive, dest)

    def test_unpack_gives_every_member_the_fixed_timestamp(self):
        # __TIMESTAMP__ of a source file is its modification time: unpack() must not leave the
        # moment of this build there, or two rounds would compile different strings. Only the
        # modification time is asserted; the access time changes again as soon as a member is read.
        _, archive = self.seed(tar_bytes(('pkg', tarfile.DIRTYPE), ('pkg/main', tarfile.REGTYPE),
                                         ('pkg/sub/nested', tarfile.REGTYPE)))
        stamps = []
        for name in ('first', 'second'):
            dest = self.work / name
            root = resources.unpack(archive, dest)
            self.assertEqual(root, dest / 'pkg')
            members = [dest, *sorted(dest.rglob('*'))]
            self.assertEqual([path.relative_to(dest).as_posix() for path in members],
                             ['.', 'pkg', 'pkg/main', 'pkg/sub', 'pkg/sub/nested'])
            stamps.append({path.relative_to(dest): path.stat().st_mtime_ns for path in members})
        fixed = resources.DEFAULT_EPOCH * 1_000_000_000
        self.assertEqual(stamps[0], stamps[1])
        self.assertEqual(set(stamps[0].values()), {fixed})

    def test_fix_times_sets_a_symbolic_link_s_own_time_or_reports_that_it_cannot(self):
        root = self.work / 'tree'
        (root / 'dir').mkdir(parents=True)
        (root / 'dir/file').write_bytes(b'')
        link = root / 'link'
        link.symlink_to(root / 'dir/file')
        fixed = resources.DEFAULT_EPOCH * 1_000_000_000
        with redirect_stdout(io.StringIO()) as out:
            resources._fix_times(root)
        # Only the modification time is asserted: the access time is not a deterministic quantity.
        for path in (root, root / 'dir', root / 'dir/file'):
            self.assertEqual(path.stat().st_mtime_ns, fixed)
        if os.utime in os.supports_follow_symlinks:
            # The link's own time is set without following it.
            self.assertEqual(os.lstat(link).st_mtime_ns, fixed)
            self.assertEqual(out.getvalue(), '')
        else:
            self.assertIn('skipped symbolic link', out.getvalue())

    def test_reject_bad_archives(self):
        file = tarfile.REGTYPE
        for i, data in enumerate((tar_bytes(), tar_bytes(('file', file)),
                                  tar_bytes(('a/file', file), ('b/file', file)),
                                  tar_bytes(('a/file', file), ('a/file', file)),
                                  tar_bytes(('/root/file', file)), tar_bytes(('root/../../escape', file)),
                                  tar_bytes(('root/link', tarfile.SYMTYPE)),
                                  tar_bytes(('root/link', tarfile.LNKTYPE)),
                                  tar_bytes(('root/pipe', tarfile.FIFOTYPE)),
                                  zip_bytes('root/../../escape'), zip_bytes('root/link', stat.S_IFLNK),
                                  zip_bytes('root/link/', stat.S_IFLNK))):
            _, archive = self.seed(data)
            with self.subTest(index=i), self.assertRaises(ValueError):
                resources.unpack(archive, self.work / str(i))
        self.assertFalse((self.work / 'escape').exists())

    def test_extract_tar_and_zip_without_overwrite(self):
        item, _ = self.seed(tar_bytes(('pkg', tarfile.DIRTYPE), ('pkg/file', tarfile.REGTYPE)))
        self.prepare(item, EXTRACT)
        self.assertEqual((self.target / 'vendor/pkg/file').read_bytes(), b'pkg/file')
        item, _ = self.seed(zip_bytes('pkg/bin/tool'))
        step = dict(EXTRACT, strip_components=1)
        self.prepare(item, step)
        tool = self.target / 'vendor/bin/tool'
        self.assertEqual(tool.read_bytes(), b'payload')
        self.assertTrue(tool.stat().st_mode & stat.S_IXUSR)
        with self.assertRaises(FileExistsError):
            self.prepare(item, step)

    def test_extract_and_overlay_reject_destination_links(self):
        item, _ = self.seed(zip_bytes('root/tests/keep'))
        for step in (OVERLAY, dict(EXTRACT, target='source', destination='.', strip_components=1)):
            link = self.source / 'tests'
            link.symlink_to(self.target)
            with self.assertRaises(ValueError):
                self.prepare(item, step)
            link.unlink()
            self.assertFalse((self.target / 'keep').exists())

    def test_overlay_reads_only_selected_regular_members(self):
        item, _ = self.seed(tar_bytes(('root/tests/keep', tarfile.REGTYPE), ('root/other', tarfile.REGTYPE),
                                      ('root/link', tarfile.SYMTYPE), ('root/hard', tarfile.LNKTYPE)))
        read = tarfile.TarFile.extractfile
        with mock.patch.object(tarfile.TarFile, 'extractfile', autospec=True, side_effect=read) as opened:
            self.prepare(item, OVERLAY)
            opened.assert_called_once()
            self.assertEqual(opened.call_args.args[1].name, 'root/tests/keep')
        self.assertEqual((self.source / 'tests/keep').read_bytes(), b'root/tests/keep')
        with self.assertRaises(FileExistsError):
            self.prepare(item, OVERLAY)
        for name in ('link', 'hard', 'missing'):
            with self.assertRaises(ValueError):
                self.prepare(item, dict(OVERLAY, include=[name]))
        with self.assertRaises(ValueError):
            self.prepare(item, EXTRACT)

    @unittest.skipUnless(os.environ.get('PORTS_TEST_CACHE'), 'set PORTS_TEST_CACHE for offline pilot replay')
    def test_pilot_cache_read_only(self):
        cache = Path(os.environ['PORTS_TEST_CACHE'])
        for name in ('acefile', 'aiocsv', 'aiohttp', 'apsw'):
            recipe, = (ROOT / 'archives/a' / name).glob('*/port.json')
            port = json.loads(recipe.read_text())
            build = recipe.parent / 'build/build.json'
            data = json.loads(build.read_text()) if build.exists() else {}
            for item in [port['source'], *data.get('resources', {}).values()]:
                self.assertTrue((cache / item['sha256'] / 'data').is_file())
            work = self.work / name
            (work / 'resources').mkdir(parents=True)
            src = resources.unpack(resources.fetch(port['source'], cache), work / 'unpacked')
            resources.prepare_inputs(data, work, src, cache)
            for patch in port['patches']:
                resources.verify(resources.relative(recipe.parent, patch['file']), patch['sha256'])
            if name == 'apsw':
                self.assertEqual((src / 'apsw/tests/__init__.py').read_bytes(), b'')
                self.assertEqual(len(list((work / 'resources/apsw-setup').iterdir())), 4)
            if name == 'aiohttp':
                for path in data['prepare'][0]['include']:
                    self.assertTrue((src / path).is_file())
        self.opener.assert_not_called()


if __name__ == '__main__':
    unittest.main()

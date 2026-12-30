"""Tests for backends.custom. The samples are created here and built in the host sandbox;
they are not historical packages. Run from the repository root:

    python -I -m unittest discover -s tests
"""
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
sys.path.insert(0, str(ROOT / 'builders'))
from backends import custom_runner  # noqa: E402
from backends.custom import build_custom  # noqa: E402
from core import context as context_module  # noqa: E402
from core.context import BuildContext  # noqa: E402

C_SOURCE = '''\
#define PY_SSIZE_T_CLEAN
#include <Python.h>

static PyObject *add(PyObject *self, PyObject *args) {
    long a, b;
    if (!PyArg_ParseTuple(args, "ll", &a, &b)) return NULL;
    return PyLong_FromLong(a + b);
}

static PyMethodDef methods[] = {{"add", add, METH_VARARGS, "Add two integers."}, {NULL, NULL, 0, NULL}};

static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "fast", NULL, -1, methods};

PyMODINIT_FUNC PyInit_fast(void) { return PyModule_Create(&module); }
'''
# build.json: the resource is known by its key, the file by where a copy step puts it.
RESOURCE = 'vendor-data'
DATA = 'vendor/data.txt'
SPEC = {'type': 'file', 'url': 'https://example.com/vendor/data.txt', 'sha256': 'ab' * 32}
COPY = {'action': 'copy', 'resource': RESOURCE, 'target': 'resources', 'destination': DATA}
CONFIG = {'schema_version': 1, 'resources': {RESOURCE: SPEC}, 'prepare': [COPY]}
HOOK = '''\
import shutil
import sys


def prepare(ctx):
    (ctx.build_dir / "prepared").write_text("yes")
    ctx.run([ctx.python, "-I", "-c", "print('prepared')"], cwd=ctx.build_dir)


def build(ctx):
    assert (ctx.build_dir / "prepared").read_text() == "yes"
    assert ctx.python == sys.executable
    assert ctx.source_dir == ctx.source and ctx.dist_dir == ctx.dist and ctx.work_dir == ctx.work
    resource = ctx.resource("vendor-data")
    assert resource == ctx.work / "resources" / "vendor" / "data.txt", resource
    assert resource.read_text() == "vendor data", resource
    shutil.copyfile(resource, ctx.build_dir / "used.txt")
    ctx.build_wheel()
'''


def lookup_hook(name, setup=''):
    """A build hook recording why ctx.resource(name) failed; a wheel means that it did not fail."""
    return ('import os\n\ndef build(ctx):\n' + setup +
            f'    try:\n        ctx.resource({name!r})\n'
            '    except Exception as error:\n        (ctx.build_dir / "error.txt").write_text(str(error))\n'
            '        raise\n'
            '    ctx.build_wheel()\n')


class HookContextTests(unittest.TestCase):
    """The hook context alone: resources are checked again inside the sandbox, without bwrap."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        (self.work / 'resources/vendor').mkdir(parents=True)
        self.data = self.work / 'resources' / DATA
        self.data.write_text('vendor data')

    def context(self, destinations, resources=None):
        spec = {'source': str(self.work / 'unpacked'), 'work': str(self.work),
                'build_dir': str(self.work / 'custom/build'), 'dist': str(self.work / 'dist'),
                'resources': {RESOURCE: destinations} if resources is None else resources}
        return custom_runner.HookContext(spec)

    def test_resource_is_found_by_its_build_json_name(self):
        self.assertEqual(self.context([DATA]).resource(RESOURCE), self.data)
        self.assertEqual(self.context([], {'other': [DATA]}).resources, {'other': [DATA]})

    def test_documented_aliases(self):
        ctx = self.context([])
        self.assertEqual(ctx.python, sys.executable)
        self.assertEqual((ctx.source_dir, ctx.work_dir, ctx.dist_dir), (ctx.source, ctx.work, ctx.dist))
        self.assertEqual((ctx.build_dir, ctx.dist_dir), (ctx.work / 'custom/build', ctx.work / 'dist'))

    def test_resource_refuses_unknown_ambiguous_and_unsafe_declarations(self):
        cases = [
            ('unknown', [DATA], 'other', 'unknown resource'),
            ('not-copied', [], RESOURCE, 'unknown resource'),
            ('not-a-string', [DATA], ['vendor/data.txt'], 'unknown resource'),
            ('ambiguous', [DATA, 'vendor/again.txt'], RESOURCE, 'ambiguous'),
            ('above-resources', ['../outside.txt'], RESOURCE, 'unsafe'),
            ('empty-part', ['vendor//data.txt'], RESOURCE, 'unsafe'),
            ('never-prepared', ['vendor/other.txt'], RESOURCE, 'not a prepared regular file'),
        ]
        for tag, destinations, name, message in cases:
            with self.subTest(tag=tag), self.assertRaisesRegex(custom_runner.HookError, message):
                self.context(destinations).resource(name)

    def test_resource_refuses_links_and_other_files(self):
        ctx = self.context([DATA])
        self.data.unlink()
        with self.assertRaisesRegex(custom_runner.HookError, 'not a prepared regular file'):
            ctx.resource(RESOURCE)
        self.data.mkdir()
        with self.assertRaisesRegex(custom_runner.HookError, 'not a prepared regular file'):
            ctx.resource(RESOURCE)
        self.data.rmdir()
        # Same content elsewhere in the work directory: only the link makes it unacceptable.
        outside = self.work / 'outside.txt'
        outside.write_text('vendor data')
        os.symlink(outside, self.data)
        with self.assertRaisesRegex(custom_runner.HookError, 'link'):
            ctx.resource(RESOURCE)
        self.data.unlink()
        self.data.write_text('vendor data')
        os.rename(self.data.parent, self.work / 'vendor')
        os.symlink('/usr', self.data.parent)
        with self.assertRaisesRegex(custom_runner.HookError, 'link'):
            ctx.resource(RESOURCE)


@unittest.skipUnless(shutil.which('bwrap') and sys.version_info[:2] == (3, 12),
                     'needs bwrap and the CPython 3.12 pilot interpreter')
class CustomBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.recipe = self.root / 'recipe'
        (self.recipe / 'build').mkdir(parents=True)
        # Runtime probing is covered by other tests; the sandbox and the build are real.
        host_compiler = {'CC': 'gcc', 'AR': 'ar', 'LDSHARED': 'gcc -shared', 'CFLAGS': '-fPIC -O2'}
        patcher = mock.patch.object(context_module, 'compiler_env', return_value=host_compiler)
        patcher.start()
        self.addCleanup(patcher.stop)

    def context(self, tag, *, mode='host', backend='custom', script='build/build.py', build_config=CONFIG):
        work = self.root / f'work-{tag}'
        source = work / 'unpacked/demo-1.0.0'
        (source / 'demo').mkdir(parents=True)
        (source / 'demo/__init__.py').write_text('')
        (source / 'demo/fast.c').write_text(C_SOURCE)
        (source / 'pyproject.toml').write_text('[build-system]\nrequires = ["setuptools"]\n'
                                               'build-backend = "setuptools.build_meta"\n[project]\nname = "demo"\n'
                                               'version = "1.0.0"\n')
        (source / 'setup.py').write_text("from setuptools import Extension, setup\n"
                                         "setup(ext_modules=[Extension('demo.fast', ['demo/fast.c'])])\n")
        # What the executor's prepare step leaves behind for CONFIG.
        (work / 'resources/vendor').mkdir(parents=True)
        (work / 'resources' / DATA).write_text('vendor data')
        plan = {'mode': mode, 'runtime': {}, 'env': {}, 'build_config': build_config, 'port': {
            'name': 'demo', 'version': '1.0.0', 'ecosystem': {
                'name': 'python', 'backend': backend, 'script': script}}}
        return BuildContext(self.recipe, work, source, plan, None, None)

    def hook(self, body):
        (self.recipe / 'build/build.py').write_text(body)

    def test_builds_small_c_extension_in_sandbox(self):
        self.hook(HOOK)
        wheel = build_custom(self.context('ok'))
        self.assertEqual(wheel, self.root / 'work-ok/dist/demo-1.0.0-cp312-cp312-linux_x86_64.whl')
        self.assertFalse(wheel.is_symlink())
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            extension, = [name for name in names if name.endswith('.so')]
            self.assertTrue(archive.read(extension).startswith(b'\x7fELF'), 'no native extension in the wheel')
        self.assertEqual((self.root / 'work-ok/custom/build/used.txt').read_text(), 'vendor data')

    def test_resource_refusals_inside_the_sandbox(self):
        cases = [
            ('unknown', CONFIG, lookup_hook('other'), 'unknown resource'),
            ('not-copied', {'schema_version': 1, 'resources': CONFIG['resources'], 'prepare': [
                {'action': 'copy', 'resource': RESOURCE, 'target': 'source', 'destination': DATA}]},
             lookup_hook(RESOURCE), 'unknown resource'),
            ('ambiguous', {'schema_version': 1, 'resources': CONFIG['resources'], 'prepare': [
                COPY, {**COPY, 'destination': 'vendor/again.txt'}]}, lookup_hook(RESOURCE), 'ambiguous'),
            ('linked-file', CONFIG, lookup_hook(RESOURCE,
                '    os.rename(ctx.work / "resources/vendor/data.txt", ctx.work / "moved.txt")\n'
                '    os.symlink(ctx.work / "moved.txt", ctx.work / "resources/vendor/data.txt")\n'), 'link'),
            ('linked-directory', CONFIG, lookup_hook(RESOURCE,
                '    shutil = __import__("shutil")\n    shutil.rmtree(ctx.work / "resources/vendor")\n'
                '    os.symlink("/usr", ctx.work / "resources/vendor")\n'), 'link'),
            ('missing', CONFIG, lookup_hook(RESOURCE,
                f'    os.unlink(ctx.work / "resources/{DATA}")\n'), 'not a prepared regular file'),
        ]
        for tag, config, body, message in cases:
            with self.subTest(tag=tag):
                self.hook(body)
                ctx = self.context(tag, build_config=config)
                with self.assertRaises(subprocess.CalledProcessError):
                    build_custom(ctx)
                self.assertIn(message, (ctx.work / 'custom/build/error.txt').read_text())
                self.assertEqual(list((ctx.work / 'dist').glob('*.whl')), [])

    def test_rejects_unsupported_declarations(self):
        with self.assertRaisesRegex(ValueError, 'missing custom build script'):
            build_custom(self.context('reject-missing'))
        self.hook(HOOK)
        cases = [dict(mode='cross'), dict(backend='setuptools'), dict(script=None),
                 dict(script='tests/build.py'), dict(script='build/other.py'),
                 dict(script='build/../build.py'), dict(script='/build/build.py'),
                 dict(script='build/build.py/'), dict(build_config={'schema_version': 2})]
        for number, case in enumerate(cases):
            with self.subTest(case=case), self.assertRaises(ValueError):
                build_custom(self.context(f'reject-{number}', **case))
        outside = self.root / 'outside.py'
        outside.write_text(HOOK)
        (self.recipe / 'build/build.py').unlink()
        os.symlink(outside, self.recipe / 'build/build.py')
        with self.assertRaisesRegex(ValueError, 'unsafe'):
            build_custom(self.context('reject-link'))
        os.rename(self.recipe / 'build', self.root / 'real-build')
        os.symlink(self.root / 'real-build', self.recipe / 'build')
        with self.assertRaisesRegex(ValueError, 'unsafe'):
            build_custom(self.context('reject-directory-link'))

    def test_missing_build_hook_fails_without_wheel(self):
        self.hook('def prepare(ctx):\n    (ctx.build_dir / "prepared").write_text("yes")\n')
        ctx = self.context('no-build')
        with self.assertRaises(subprocess.CalledProcessError):
            build_custom(ctx)
        self.assertEqual(list((ctx.work / 'dist').iterdir()), [])

    def test_hook_failures_and_unacceptable_outputs(self):
        failures = {
            'raises': 'def build(ctx):\n    raise RuntimeError("hook failed")\n',
            'outside': 'def build(ctx):\n    ctx.run(["touch", "/usr/forbidden"])\n',
            'resource': 'def build(ctx):\n    ctx.resource("../custom/build")\n',
        }
        for tag, body in failures.items():
            with self.subTest(tag=tag):
                self.hook(body)
                ctx = self.context(tag)
                with self.assertRaises(subprocess.CalledProcessError):
                    build_custom(ctx)
                self.assertEqual(list((ctx.work / 'dist').glob('*.whl')), [])
        self.hook('def build(ctx):\n    pass\n')
        with self.assertRaisesRegex(ValueError, 'exactly one regular wheel'):
            build_custom(self.context('nothing'))
        self.hook('def build(ctx):\n    ctx.build_wheel()\n'
                  '    wheel, = ctx.dist.glob("*.whl")\n    shutil_copy = __import__("shutil").copyfile\n'
                  '    shutil_copy(wheel, ctx.dist / "second-1.0.0-py3-none-any.whl")\n')
        with self.assertRaisesRegex(ValueError, 'exactly one regular wheel'):
            build_custom(self.context('two-wheels'))
        self.hook('import os\n\ndef build(ctx):\n'
                  '    os.makedirs(ctx.build_dir / "fake")\n'
                  '    (ctx.build_dir / "fake" / "planted-1.0.0-py3-none-any.whl").write_text("")\n'
                  '    os.rmdir(ctx.dist)\n    os.symlink(ctx.build_dir / "fake", ctx.dist)\n')
        with self.assertRaisesRegex(ValueError, 'regular dist directory'):
            build_custom(self.context('planted'))


if __name__ == '__main__':
    unittest.main()

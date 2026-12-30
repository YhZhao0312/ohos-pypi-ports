"""Offline tests for plan creation. No backend, SDK or runtime registry required."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'builders'))
from core.conditions import matches_when
from core.plan import create_plan


RUNTIME = {'key': 'python-3.12', 'name': 'python', 'version': '3.12.9',
           'arch': 'aarch64', 'abi_generation': 1, 'api_level': 26}


class ConditionsTest(unittest.TestCase):
    def test_grammar_and_precedence(self):
        cases = [
            ('runtime == "python-3.12" and runtime_name != "node"', True),
            ('arch == "x86_64" or api_level >= 26 and abi_generation < 2', True),
            ('arch == "aarch64" or api_level < 20 and abi_generation > 2', True),
            ('(arch == "aarch64" or api_level < 20) and abi_generation > 2', False),
            ('  (api_level > -1 and (abi_generation <= 1))  ', True),
            ('runtime_version > "3.9" and runtime_version < "3.13"', True),
            ('runtime_version == "3.12.9"', True),
            ('runtime_version != "3.12.9"', False),
        ]
        for expr, expected in cases:
            with self.subTest(expr=expr):
                self.assertIs(matches_when(expr, RUNTIME), expected)

    def test_version_and_unknown_levels(self):
        for version in ('3.12', '3.12.0'):
            self.assertTrue(matches_when('runtime_version == "3.12"', dict(RUNTIME, version=version)))
        versions = ['3.12.0.dev1', '3.12.0a1', '3.12.0b1', '3.12.0rc1', '3.12.0', '3.12.0.post1']
        for left, right in zip(versions, versions[1:]):
            self.assertTrue(matches_when(f'runtime_version < "{right}"', dict(RUNTIME, version=left)))
        unknown = dict(RUNTIME, abi_generation=None, api_level=None)
        for expr in ('api_level != 26', 'abi_generation >= 0', 'api_level == 0'):
            self.assertFalse(matches_when(expr, unknown))
        self.assertTrue(matches_when('api_level != 26 or arch == "aarch64"', unknown))

    def test_invalid_syntax_types_and_hidden_branches(self):
        for expr in (None, '', '  ', '()', 'arch', 'arch ==', 'api_level == True',
                     'arch > "a"', 'runtime_name <= "python"', 'abi_generation == "1"',
                     'runtime_version < 3.12', 'runtime_version == "invalid"',
                     "arch == 'aarch64'", 'api_level == 26 == 26', 'api_level == 26 # comment',
                     'mode == "host"', 'runtime.key == "python"', 'not (api_level == 26)',
                     'api_level == 26 or unknown == 1', 'api_level < 1 and arch == 1',
                     'arch == "aarch64" or __import__("os").system("false")',
                     'api_level == 26)', '(api_level == 26', 'api_level == 26 or',
                     '(' * 1000 + 'api_level == 26' + ')' * 1000):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                matches_when(expr, RUNTIME)


class PlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.recipe = Path(tmp.name).resolve() / 'd/demo-lib/1.0'
        self.recipe.mkdir(parents=True)
        self.port = {'schema_version': 1, 'kind': 'port', 'name': 'demo-lib', 'version': '1.0', 'patches': [],
                     'provides': ['demo_lib', 'demo_lib._core2'],
                     'ecosystem': {'name': 'python', 'backend': 'setuptools'},
                     'test': {'commands': ['python -m unittest']}}

    def save(self):
        (self.recipe / (self.port['kind'] + '.json')).write_text(json.dumps(self.port), encoding='utf-8')

    def plan(self, **kwargs):
        self.save()
        return create_plan(self.recipe, RUNTIME, 'cross', **kwargs)

    def add_patch(self, number, **fields):
        name = f'patches/{number:04d}-change.patch'
        path = self.recipe / name
        path.parent.mkdir(exist_ok=True)
        data = f'patch {number}\n'.encode()
        path.write_bytes(data)
        self.port['patches'].append({'file': name, 'sha256': hashlib.sha256(data).hexdigest(), **fields})
        return path

    def test_shared_recipes(self):
        for name, version, count in [('acefile', '0.6.14', 1), ('aiocsv', '1.4.1', 0),
                                     ('aiohttp', '3.13.1', 0), ('apsw', '3.53.4.0', 10),
                                     ('typing-extensions', '4.16.0', 0)]:
            with self.subTest(package=name):
                recipe = ROOT / 'archives' / name[0] / name / version
                kind = 'compat' if name == 'typing-extensions' else 'port'
                mode = 'host' if kind == 'compat' else 'cross'
                plan = create_plan(recipe, RUNTIME, mode)
                self.assertEqual(plan['kind'], kind)
                self.assertEqual(plan['port'], json.loads((recipe / f'{kind}.json').read_text()))
                self.assertEqual(len(plan['patches']), count)
                self.assertEqual(plan['patches_skipped'], [])
                self.assertEqual(plan['commands'], plan['port']['test']['commands'])
                self.assertEqual(plan['env'], plan['port']['ecosystem'].get('env', {}))
                config = recipe / 'build/build.json'
                self.assertEqual(plan['build_config'], json.loads(config.read_text()) if config.exists() else {})
                self.assertEqual(json.loads(json.dumps(plan)), plan)

    def test_conditions_keep_original_series_and_metadata(self):
        self.add_patch(1, when='runtime_version >= "3.13"')
        self.add_patch(2, when='arch == "aarch64"', description='keep me')
        self.add_patch(3)
        self.port['ecosystem'].update(env={'FEATURE': '0', 'EMPTY': ''}, env_overrides=[
            {'when': 'api_level >= 26', 'env': {'FEATURE': '1', 'EXTRA': 'yes'}},
            {'when': 'runtime == "python-3.12"', 'env': {'FEATURE': '2'}},
            {'when': 'arch == "x86_64"', 'env': {'EXTRA': 'no'}},
        ])
        self.port['test'] = {
            'commands': ['first', {'run': 'skip', 'when': 'api_level < 26'},
                         {'run': 'second', 'when': 'runtime_version < "3.13"'}, {'run': 'last'}],
            'env': {'NOT_BUILD_ENV': '1'},
            'known_failures': [{'test': 'foo', 'when': 'abi_generation == 2'}, {'test': 'bar'}],
        }
        plan = self.plan(self_sign=True)
        self.assertEqual(plan['port'], self.port)
        self.assertEqual(plan['mode'], 'cross')
        self.assertTrue(plan['self_sign'])
        self.assertEqual(plan['runtime'], RUNTIME)
        self.assertEqual(plan['patches'], self.port['patches'][1:])
        self.assertEqual(len(plan['patches_skipped']), 1)
        skipped = plan['patches_skipped'][0]
        self.assertEqual(skipped['file'], self.port['patches'][0]['file'])
        self.assertIn('runtime_version', skipped['reason'])
        self.assertEqual(plan['env'], {'FEATURE': '2', 'EMPTY': '', 'EXTRA': 'yes'})
        self.assertEqual(plan['commands'], ['first', 'second', 'last'])
        self.assertEqual(plan['known_failures'], [{'test': 'bar'}])

    def test_skipped_patch_still_requires_original_number_and_hash(self):
        path = self.add_patch(1, when='api_level < 1')
        self.add_patch(2)
        path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'sha256'):
            self.plan()
        path.unlink()
        with self.assertRaisesRegex(ValueError, 'missing'):
            self.plan()
        self.port['patches'].pop(0)
        with self.assertRaisesRegex(ValueError, '0001'):
            self.plan()
        self.port['patches'].clear()
        with self.assertRaisesRegex(ValueError, 'unregistered'):
            self.plan()

    def test_host_requires_provides_but_cross_does_not(self):
        self.port.pop('provides')
        for kind in ('port', 'compat'):
            self.port['kind'] = kind
            for fields in ({}, {'provides': []}):
                with self.subTest(kind=kind, fields=fields), mock.patch.dict(self.port, fields):
                    self.save()
                    with self.assertRaisesRegex(ValueError, 'host verification.*provides.*not an official Schema'):
                        create_plan(self.recipe, RUNTIME, 'host')
                    if kind == 'port':
                        plan = create_plan(self.recipe, RUNTIME, 'cross')
                        self.assertEqual(plan['port'], self.port)
            (self.recipe / f'{kind}.json').unlink()

    def test_host_checks_every_provided_module_name(self):
        for provides in (None, 'demo_lib', [None], [''], ['demo_lib', 'bad-name'], ['pkg.2bad'],
                         ['.pkg'], ['pkg.'], ['pkg..sub'], ['pkg/sub'], ['pkg\n'], ['pkg.模块']):
            with self.subTest(provides=provides), mock.patch.dict(self.port, provides=provides):
                self.save()
                with self.assertRaisesRegex(ValueError, 'provides'):
                    create_plan(self.recipe, RUNTIME, 'host')

    def test_runtime_gates_and_modes(self):
        self.port.update(matrix={'runtimes': [RUNTIME['key']]}, requires_runtime='>=3.9,!=3.12.8,<3.13')
        self.save()
        for mode in ('native', 'host', 'cross'):
            plan = create_plan(self.recipe, dict(RUNTIME, api_level=None, abi_generation=None), mode)
            self.assertEqual(plan['mode'], mode)
            self.assertFalse(plan['self_sign'])
        with self.assertRaisesRegex(ValueError, 'mode'):
            create_plan(self.recipe, RUNTIME, 'other')
        for change in ({'matrix': {'runtimes': ['other']}}, {'requires_runtime': '>=3.13'},
                       {'requires_runtime': '!=3.12.*'}, {'requires_runtime': '^3.10'},
                       {'blockers': [{'reason': 'not ready'}]}):
            with self.subTest(change=change), mock.patch.dict(self.port, change), self.assertRaises(ValueError):
                self.plan()

    def test_canonical_directory_and_kind(self):
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            create_plan(self.recipe, RUNTIME, 'native')
        self.save()
        other = self.recipe / 'compat.json'
        other.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            create_plan(self.recipe, RUNTIME, 'native')
        other.unlink()
        for change in ({'name': 'Demo_Lib'}, {'name': 'demo'}, {'version': '1.1'}, {'version': 'v1.0'}):
            with self.subTest(change=change), mock.patch.dict(self.port, change), self.assertRaises(ValueError):
                self.plan()
        self.recipe = self.recipe.rename(self.recipe.with_name('1_1.0'))
        self.port['version'] = '1!1.0'
        self.assertEqual(self.plan()['port']['version'], '1!1.0')
        (self.recipe / 'port.json').rename(self.recipe / 'compat.json')
        with self.assertRaisesRegex(ValueError, 'kind'):
            create_plan(self.recipe, RUNTIME, 'host')

    def test_reject_noncanonical_and_symlinked_inputs(self):
        patch = self.add_patch(1)
        for name in ('patches/../x.patch', '/tmp/x.patch', 'patches//0001-x.patch', 'patches/0001-x.patch/..'):
            with self.subTest(name=name), mock.patch.dict(self.port['patches'][0], file=name), self.assertRaises(ValueError):
                self.plan()
        external = patch.rename(self.recipe.parent / 'external')
        patch.symlink_to(external)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.plan()
        patch.unlink()
        self.port['patches'].clear()
        (self.recipe / 'build').symlink_to(self.recipe.parent, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'directory'):
            self.plan()
        (self.recipe / 'build').unlink()
        for name in ('../external', 'tests/../external', 'tests//x', 'tests/missing', 'tests/./x'):
            with self.subTest(name=name), mock.patch.dict(self.port['test'], script=name), self.assertRaises(ValueError):
                self.plan()

    def test_recipe_schema_version_requires_integer_one(self):
        for kind in ('port', 'compat'):
            self.port['kind'] = kind
            for version in ('missing', None, True, 1.0, '1', 0, 2):
                with self.subTest(kind=kind, version=version):
                    if version == 'missing':
                        self.port.pop('schema_version')
                    else:
                        self.port['schema_version'] = version
                    self.save()
                    with self.assertRaisesRegex(ValueError, 'schema_version'):
                        create_plan(self.recipe, RUNTIME, 'host')
            (self.recipe / f'{kind}.json').unlink()

    def test_build_config_missing_is_not_an_empty_file_object(self):
        config = self.recipe / 'build/build.json'
        config.parent.mkdir()
        self.assertEqual(self.plan()['build_config'], {})
        config.write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'empty build configuration'):
            self.plan()

    def test_ambiguous_json_and_local_file_links(self):
        self.save()
        metadata = self.recipe / 'port.json'
        original = metadata.read_bytes()
        metadata.write_bytes(b'{"patches": [],' + original[1:])
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            create_plan(self.recipe, RUNTIME, 'host')
        self.save()
        (self.recipe / 'build').mkdir()
        config = self.recipe / 'build/build.json'
        for invalid in ('{"options":{"a":1,"a":2}}', '{"value":NaN}', '{'):
            config.write_text(invalid)
            with self.assertRaisesRegex(ValueError, 'invalid JSON'):
                create_plan(self.recipe, RUNTIME, 'host')
        config.unlink()
        config.symlink_to(metadata)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            create_plan(self.recipe, RUNTIME, 'host')
        config.unlink()
        (config.parent / 'sub').symlink_to(self.recipe, target_is_directory=True)
        for field in ('script', 'cross_file'):
            with mock.patch.dict(self.port['ecosystem'], {field: 'build/sub/port.json'}):
                with self.assertRaisesRegex(ValueError, 'symlink'):
                    self.plan()

    def test_plan_is_read_only_and_does_not_run_scripts(self):
        (self.recipe / 'build').mkdir()
        (self.recipe / 'tests').mkdir()
        for name in ('build/build.py', 'build/cross.ini', 'tests/run.py'):
            (self.recipe / name).write_text('raise AssertionError("must not execute")')
        self.port['ecosystem'].update(backend='custom', script='build/build.py', cross_file='build/cross.ini')
        self.port['test'] = {'commands': [], 'script': 'tests/run.py'}
        self.save()
        config = self.recipe / 'build/build.json'
        config.write_text('[]')
        with self.assertRaisesRegex(ValueError, 'JSON object'):
            create_plan(self.recipe, RUNTIME, 'native')
        config.write_text('{"schema_version":1}')
        original_open = Path.open

        def read_only(path, mode='r', *args, **kwargs):
            self.assertIn(mode, ('r', 'rb'))
            return original_open(path, mode, *args, **kwargs)

        with (mock.patch.object(Path, 'open', read_only),
              mock.patch('subprocess.Popen', side_effect=AssertionError('process')),
              mock.patch('socket.socket', side_effect=AssertionError('network')),
              mock.patch.object(Path, 'mkdir', side_effect=AssertionError('mkdir')),
              mock.patch.dict(os.environ, {'NOT_IN_PLAN': 'x'})):
            plan = create_plan(self.recipe, RUNTIME, 'native')
            self.assertEqual(plan['commands'], [])
            self.assertEqual(plan['env'], {})
            self.assertEqual(plan['build_config'], {'schema_version': 1})


if __name__ == '__main__':
    unittest.main()

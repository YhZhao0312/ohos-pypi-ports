"""Read-only P1 inventory and public host --plan checks. JSON on stdout only.

Exit 0: complete and all plans passed; 1: missing evidence, coverage or unexpected
result; 3: complete with known blockers. No downloads, builds or test execution.
Use --expect NAME or --expect NAME==VERSION to require additional specific entries.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


DEFAULT_REPO = Path(__file__).resolve().parents[2] / 'ohos-pypi-port'
BASELINE = {'acefile', 'aiocsv', 'aiohttp', 'apsw', 'typing-extensions'}
GROUPS = ('abess', 'meson', 'rust', 'lightweight-c')


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def reject_constant(value):
    raise ValueError(f'invalid JSON constant: {value}')


def parse(text):
    value = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError('expected a JSON object')
    return value


def read_object(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'not a regular file: {path}')
    return parse(path.read_text(encoding='utf-8'))


def directories(parent, errors):
    for path in sorted(parent.iterdir()):
        if path.is_symlink():
            errors.append(f'skipping symlink: {path}')
        elif path.is_dir() and not path.name.startswith('.'):
            yield path


def discover(root, errors):
    archives = root / 'archives'
    if archives.is_symlink() or not archives.is_dir():
        errors.append('missing or unsafe archives directory')
        return
    for initial in directories(archives, errors):
        for package in directories(initial, errors):
            if package.name in BASELINE:
                continue
            versions = list(directories(package, errors))
            if not versions:
                errors.append(f'no versions: {package.relative_to(root)}')
            yield from versions


def files_under(recipe, folder, issues):
    directory = recipe / folder
    found = {}
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        issues.append(f'unsafe {folder} directory')
    elif directory.is_dir():
        for path in sorted(directory.rglob('*')):
            name = path.relative_to(recipe).as_posix()
            if path.is_symlink():
                issues.append(f'ignoring symlink: {name}')
            elif path.is_file():
                with path.open('rb') as stream:
                    found[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
                if not path.stat().st_size:
                    issues.append(f'empty file: {name}')
    return found


def groups(name, backend, languages):
    # Lightweight C is a coverage proxy, not a claim about build size or success.
    if name == 'abess':
        return ['abess']
    if backend == 'meson-python':
        return ['meson']
    if backend == 'maturin' or 'rust' in languages:
        return ['rust']
    if backend in ('setuptools', 'cffi') and 'c' in languages and 'c++' not in languages:
        return ['lightweight-c']
    return []


def evidence(recipe, port, item):
    issues = item['issues']
    migration = port.get('migration')
    ecosystem = port.get('ecosystem', {})
    source = port.get('source', {})
    backend = ecosystem.get('backend', ecosystem.get('install'))
    item.update(migration=migration, notes=port.get('notes'), source=source, backend=backend,
                blockers=port.get('blockers', []), patches=port.get('patches', []), test=port.get('test'))
    if not isinstance(migration, dict) or not all(isinstance(migration.get(key), str) and migration[key].strip()
            for key in ('from_repo', 'legacy_status', 'legacy_path', 'migrated_at')):
        issues.append('missing or incomplete migration evidence')
    if not isinstance(backend, str) or not backend:
        issues.append('missing backend')
    if not isinstance(item['blockers'], list) or not all(isinstance(b, dict) and b.get('reason')
                                                        for b in item['blockers']):
        issues.append('invalid blockers')
    if port['kind'] == 'compat':
        artifacts = source.get('artifacts', [])
        if not artifacts or not all(re.fullmatch('[0-9a-f]{64}', a.get('sha256', '')) for a in artifacts):
            issues.append('missing or invalid artifact SHA-256')
    elif source.get('type') == 'git':
        if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', source.get('commit', '')):
            issues.append('missing or invalid git commit')
    elif source.get('type') != 'sdist' or not re.fullmatch('[0-9a-f]{64}', source.get('sha256', '')):
        issues.append('missing or invalid source type/SHA-256')

    tests = item['test_files']
    if not any(name.endswith('.py') and not name.endswith('/__init__.py') for name in tests):
        issues.append('no Python test file')
    test = port.get('test', {})
    for command in test.get('commands', []):
        run = command if isinstance(command, str) else command['run']
        if run.startswith('python tests/') and run.split()[1] not in tests:
            issues.append(f'missing test file: {run}')
    if 'script' in test and test['script'] not in tests:
        issues.append(f'missing test script: {test["script"]}')
    declared = {p['file']: p['sha256'] for p in item['patches']}
    if len(declared) != len(item['patches']) or declared != item['patch_files']:
        issues.append('declared patches differ from files or SHA-256')


def classify(result, port):
    """Only a matching diagnostic on the public error channel is a known block."""
    if result.returncode == 1 and not result.stdout and port:
        error = result.stderr.removesuffix('\n')
        blockers = port.get('blockers')
        if blockers:
            if error == f'build: cannot plan {port["name"]}: blockers: {blockers}':
                return 'blocked', 'declared blockers'
        elif port.get('kind') == 'port':
            # Match the entire diagnostic, including the exact requirement and any marker.
            missing = re.fullmatch(r'build: missing (build|run|PEP 517) dependency: ([^\r\n]+)', error)
            if missing:
                group, requirement = missing.groups()
                backend = port.get('ecosystem', {}).get('backend')
                if group == 'PEP 517':
                    expected = [] if backend == 'custom' else ['build', backend]
                else:
                    expected = port.get('requirements', {}).get(group, [])
                if isinstance(expected, list) and requirement in expected:
                    return 'blocked', error.removeprefix('build: ')
            if re.fullmatch(r'build: missing build tool on sandbox PATH: [A-Za-z0-9][A-Za-z0-9_.+-]*', error):
                return 'blocked', error.removeprefix('build: ')
    if result.returncode != 0 or result.stderr:
        return 'failed', 'unexpected exit code or diagnostic'
    plan = parse(result.stdout)
    if (not port or port.get('blockers') or plan.get('mode') != 'host' or plan.get('self_sign') is not False
            or plan.get('port') != port or plan.get('kind') != port.get('kind')
            or not isinstance(plan.get('commands'), list) or not plan['commands']):
        return 'failed', 'plan does not match the unblocked host recipe'
    return 'passed', None


def check_version(root, recipe):
    name, version = recipe.parts[-2:]
    relative = recipe.relative_to(root).as_posix()
    item = {'path': relative, 'name': name, 'version': version, 'groups': [], 'issues': [],
            'status': 'failed', 'returncode': None}
    port = None
    try:
        item['test_files'] = files_under(recipe, 'tests', item['issues'])
        item['patch_files'] = files_under(recipe, 'patches', item['issues'])
        manifests = [recipe / f'{kind}.json' for kind in ('port', 'compat')]
        found = [p for p in manifests if p.exists() or p.is_symlink()]
        if len(found) != 1:
            raise ValueError('expected exactly one port.json or compat.json')
        manifest = found[0]
        port = read_object(manifest)
        item['kind'] = manifest.stem
        if (port.get('kind'), port.get('name'), port.get('version', '').replace('!', '_')) != (manifest.stem, name, version):
            item['issues'].append('manifest identity differs from path')
        evidence(recipe, port, item)
        package = read_object(recipe.parent / 'package.json')
        if package.get('name') != name:
            item['issues'].append('package name differs from path')
        item['languages'] = package.get('languages', [])
        item['groups'] = groups(name, item['backend'], item['languages'])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        item['issues'].append(f'evidence: {exc}')

    with tempfile.TemporaryDirectory(prefix='p1-plan-') as tmp:
        out = Path(tmp) / 'out'
        cmd = [sys.executable, '-I', '-B', 'builders/build.py', relative, '--mode', 'host', '--plan', '--out', str(out)]
        item['command'] = cmd
        try:
            result = subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, encoding='utf-8', timeout=30)
            item.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
            if out.exists() or out.is_symlink():
                raise ValueError('--plan created --out')
            item['status'], item['reason'] = classify(result, port)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
            item['reason'] = f'plan: {exc}'
    return item


def audit(root, expected=()):
    errors = []
    items = [check_version(root, path) for path in discover(root, errors)]
    coverage = {group: [item['path'] for item in items if group in item['groups']] for group in GROUPS}
    missing = [group for group, paths in coverage.items() if not paths]
    present = {i['name'] for i in items} | {f"{i['name']}=={i['version']}" for i in items}
    missing.extend(sorted(set(expected) - present))
    counts = {status: sum(i['status'] == status for i in items) for status in ('passed', 'blocked', 'failed')}
    counts.update(versions=len(items), packages=len({i['name'] for i in items}), missing=len(missing),
                  evidence_incomplete=sum(bool(i['issues']) for i in items))
    if not items or errors or missing or counts['failed'] or counts['evidence_incomplete']:
        status = 'incomplete' if not counts['failed'] else 'failed'
    else:
        status = 'blocked' if counts['blocked'] else 'passed'
    return {'scope': 'offline host plans only; source pins and migration are declarations, not verified upstream',
            'status': status, 'counts': counts, 'coverage': coverage, 'missing': missing,
            'discovery_errors': errors, 'items': items}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=DEFAULT_REPO,
                        help='target recipe repository (default: sibling ohos-pypi-port)')
    parser.add_argument('--expect', action='append', default=[], metavar='NAME[==VERSION]')
    args = parser.parse_args()
    report = audit(args.repo.resolve(), args.expect)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return {'passed': 0, 'blocked': 3}.get(report['status'], 1)


if __name__ == '__main__':
    sys.exit(main())

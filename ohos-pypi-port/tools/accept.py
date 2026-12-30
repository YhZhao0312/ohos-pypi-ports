"""Reproducibility gate for one native recipe: N independent builds must be byte-identical.

This is the only formal acceptance entry. It never builds anything itself: every round runs the
existing native path (builders/build.py --mode native --self-sign) in a fresh work directory
with its own private copy of the pinned inputs. The first round is the baseline; each later
round is compared with it on the pre-signature wheel SHA-256, the development self-signed copy
SHA-256, the runtime/native/patches records and the sign record (signer tool and every ELF digest
before and after signing). Any difference, or a record a round does not carry, blocks; member,
permission, ELF, RECORD and ZIP metadata differences are reported only to explain the cause.

A passing report is a local, unofficial record. It is not a release record and publishes nothing.
"""
import argparse
import base64
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import zipfile

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
BUILDERS = ROOT / 'builders'
sys.path.insert(0, str(BUILDERS))

MIN_ROUNDS = 2
DEFAULT_ROUNDS = 2
RECORD_FIELDS = ('runtime', 'native', 'patches')  # local-summary.json fields every round must agree on
NATIVE_FIELDS = ('sha256', 'flags', 'commands')  # native.toolchain keys that make the toolchain comparable
SIGN_RECORD = 'dist-signed/sign-record.json'  # written by finalize_native() next to the signed wheel
DIGEST = re.compile('[0-9a-f]{64}')
# Fixed for every round: ZIP timestamps, locale and hash seed cannot differ between the builds.
REPRO_ENV = {'SOURCE_DATE_EPOCH': '315532800', 'PYTHONHASHSEED': '0', 'LANG': 'C.UTF-8',
             'LC_ALL': 'C.UTF-8', 'TZ': 'UTC'}
# Everything the child may see. The native executor builds its own environment from scratch, so
# the gate only passes identity and the operator's native inputs; no compiler, flag or path
# settings leak in. The variable names are the ones builders/core/native.py and the signer read:
# OHOS_NATIVE_LLVM, OHOS_NATIVE_SYSROOT and OHOS_NATIVE_LIBPYTHON select the toolchain parts,
# OHOS_SIGN_TOOL names binary-sign-tool. OHOS_NATIVE is cross-mode only and is deliberately absent,
# so native acceptance never depends on an SDK being discoverable through PATH.
PASS_ENV = {'HOME', 'PATH', 'TMPDIR', 'OHOS_NATIVE_LLVM', 'OHOS_NATIVE_SYSROOT', 'OHOS_NATIVE_LIBPYTHON',
            'OHOS_SIGN_TOOL'}
SUMMARY = 'local-summary.json'


def require(condition, message):
    if not condition:
        raise GateError(message)


class GateError(ValueError):
    """A blocking condition. The message is what the report records as the failure reason."""


def sha256_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sha256(data):
    """Hex digest of wheel member bytes. A str here is a caller bug (digesting a digest) and
    must fail loudly rather than be silently encoded."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f'sha256() expects member bytes, got {type(data).__name__}')
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- native-only gate

def native_environment():
    """Refuse anything that is not a HarmonyOS PC running CPython 3.12 natively.

    The host test mirrors builders/core/runtime.py::_probe exactly (sys.platform or
    platform.system() in the OHOS family). The kernel release name has not been observed on a
    real device, so it must not decide whether the gate runs.
    """
    ohos = ('ohos', 'openharmony', 'harmonyos')
    native = sys.platform.lower() in ohos or platform.system().lower() in ohos
    require(native, f'not a HarmonyOS PC: sys.platform={sys.platform!r}, platform.system()={platform.system()!r}')
    machine = platform.machine().lower()
    require(machine in ('aarch64', 'arm64') and sys.byteorder == 'little',
            f'not an AArch64 little-endian HarmonyOS PC: machine is {platform.machine()!r}')
    require(sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12),
            f'native acceptance requires CPython 3.12, got {platform.python_implementation()} {platform.python_version()}')
    require(sys.flags.isolated == 1, 'run this tool with python -I')
    return {'sysname': platform.system(), 'machine': platform.machine(), 'release': platform.release(),
            'python': platform.python_version(), 'executable': sys.executable}


def trusted_file(path, what):
    """A regular file inside the checkout, without links along the way."""
    path = Path(path)
    require(path.is_absolute(), f'{what} must be an absolute path: {path}')
    for part in (path, *path.parents):
        require(not part.is_symlink(), f'{what} must not contain links: {path}')
    require(path.is_file(), f'{what} is not a regular file: {path}')
    return path


def load_json(path, what):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f'{what}: duplicate JSON key {key!r}')
            result[key] = value
        return result

    def constant(value):
        raise GateError(f'{what}: invalid JSON constant {value}')

    try:
        text = trusted_file(path, what).read_text(encoding='utf-8')
        data = json.loads(text, object_pairs_hook=unique, parse_constant=constant)
    except (OSError, ValueError) as exc:
        if isinstance(exc, GateError):
            raise
        raise GateError(f'{what}: cannot read JSON: {exc}') from exc
    require(isinstance(data, dict), f'{what}: expected a JSON object')
    return data


# ---------------------------------------------------------------- recipe inputs

def recipe_identity(recipe):
    """The version directory must be exactly archives/<initial>/<name>/<version> under ROOT.

    A relative path (the documented usage, e.g. archives/a/aiocsv/1.4.1) resolves against the
    ohos-pypi-port root regardless of the caller's working directory; absolute paths are kept.
    """
    recipe = Path(recipe)
    if not recipe.is_absolute():
        recipe = ROOT / recipe
    require(recipe.resolve() == recipe and recipe.is_dir(), f'recipe directory is not at its real path: {recipe}')
    archives = ROOT / 'archives'
    require(recipe.is_relative_to(archives), f'recipe must be under {archives}: {recipe}')
    parts = recipe.relative_to(archives).parts
    require(len(parts) == 3 and parts[0] == parts[1][0], f'expected archives/<initial>/<name>/<version>: {recipe}')
    return recipe


def pinned_inputs(recipe):
    """Every input all rounds must agree on: recipe files, patches and the source archive.

    Returns {relative path or url: sha256}. A resource or patch that is missing from a round,
    or whose digest changed, makes the two manifests differ and blocks the gate.
    """
    port = load_json(recipe / 'port.json', 'port.json')
    require(port.get('kind') == 'port' and port.get('name') == recipe.parent.name
            and port.get('version') == recipe.name, 'port.json identity does not match the version directory')
    require(port.get('platform_tag') == 'ohos_aarch64' and port['ecosystem'].get('name') == 'python',
            'acceptance is limited to ohos_aarch64 Python ports')
    require(not port.get('blockers'), 'a recipe with blockers cannot be accepted')
    require(port['source'].get('type') == 'sdist' and re.fullmatch('[0-9a-f]{64}', port['source'].get('sha256', '')),
            'the main source must be an sdist pinned by sha256')
    manifest = {'port.json': sha256_file(recipe / 'port.json'), port['source']['url']: port['source']['sha256']}

    for item in port.get('patches', []):
        name = item.get('file', '')
        require(name.startswith('patches/') and '..' not in Path(name).parts, f'unsafe patch path: {name!r}')
        patch = trusted_file(recipe / name, name)
        require(sha256_file(patch) == item.get('sha256'), f'patch sha256 mismatch: {name}')
        manifest[name] = item['sha256']
    patches_dir = recipe / 'patches'
    if patches_dir.is_dir():
        registered = {item['file'] for item in port.get('patches', [])}
        for extra in sorted(patches_dir.iterdir()):
            require(extra.name in {p.split('/', 1)[1] for p in registered}, f'unregistered patch file: {extra.name}')

    config = recipe / 'build/build.json'
    if config.exists() or config.is_symlink():
        data = load_json(config, 'build/build.json')
        manifest['build/build.json'] = sha256_file(config)
        for name, spec in data.get('resources', {}).items():
            require(re.fullmatch('[0-9a-f]{64}', spec.get('sha256', '')), f'invalid resource sha256: {name}')
            manifest[spec['url']] = spec['sha256']
    else:
        manifest['build/build.json'] = None

    for name in sorted((recipe / 'tests').rglob('*')) if (recipe / 'tests').is_dir() else []:
        if name.is_file():
            require(not name.is_symlink(), f'test file must not be a link: {name}')
            manifest[name.relative_to(recipe).as_posix()] = sha256_file(name)
    return port, manifest


def copy_inputs(manifest, cache, destination):
    """Seed a round's private cache with exactly the pinned archives; verify each copy.

    A missing or mismatched cache entry blocks before any build starts. Only <sha256>/data
    entries are copied; work directories, wheels and everything else are never reused.
    """
    copied = []
    for digest in sorted({value for key, value in manifest.items() if re.fullmatch('[0-9a-f]{64}', value or '')
                          and key.startswith('https://')}):
        source = cache / digest / 'data'
        require(source.is_file() and not source.is_symlink() and source.resolve() == source,
                f'source cache entry is missing or is a link: {source}')
        require(sha256_file(source) == digest, f'source cache entry hash mismatch: {source}')
        target = destination / digest / 'data'
        target.parent.mkdir(parents=True)
        with source.open('rb') as inp, target.open('xb') as out:
            while chunk := inp.read(1 << 20):
                out.write(chunk)
        target.chmod(0o444)
        require(sha256_file(target) == digest, f'copied source hash mismatch: {target}')
        copied.append(digest)
    return copied


# ---------------------------------------------------------------- one round

def round_label(index):
    """Directory and report label of round `index` (0-based): round-1, round-2, ..."""
    return f'round-{index + 1}'


def parse_rounds(value):
    """--rounds: an integer >= MIN_ROUNDS. Raises GateError with a readable message otherwise."""
    try:
        rounds = int(str(value).strip())
    except (TypeError, ValueError):
        raise GateError(f'--rounds must be an integer >= {MIN_ROUNDS}, got {value!r}') from None
    require(rounds >= MIN_ROUNDS, f'--rounds must be an integer >= {MIN_ROUNDS}, got {rounds}')
    return rounds


def run_round(recipe, index, port, manifest, source_cache, out):
    """Run builders/build.py once in a brand-new directory. Returns the round's evidence."""
    label = round_label(index)
    work = out / label
    work.mkdir(mode=0o700)
    cache = work / 'cache'
    cache.mkdir()
    report = {'round': label, 'work': str(work), 'command': None, 'status': 'running'}
    try:
        report['inputs'] = dict(manifest)
        report['source_cache'] = copy_inputs(manifest, source_cache, cache) if source_cache else []
        command = [sys.executable, '-I', str(ROOT / 'builders/build.py'), str(recipe),
                   '--mode', 'native', '--self-sign', '--out', str(work)]
        report['command'] = command
        env = {key: os.environ[key] for key in PASS_ENV if key in os.environ}
        env.update(REPRO_ENV)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        report['environment'] = dict(env)
        completed = subprocess.run(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=3600)
        (work / 'build.stdout.log').write_text(completed.stdout, encoding='utf-8')
        (work / 'build.stderr.log').write_text(completed.stderr, encoding='utf-8')
        report['returncode'] = completed.returncode
        require(completed.returncode == 0,
                f'{label}: builders/build.py exited {completed.returncode}: {completed.stderr.strip()[-800:]}')
        work_lines = re.findall(r'^Work:[ \t]*(.+)$', completed.stdout, re.MULTILINE)
        require(len(work_lines) == 1, f'{label}: expected exactly one Work: line, found {len(work_lines)}')
        reported = Path(work_lines[0].strip())
        require(reported.parent == work and reported != work and reported.is_dir()
                and reported.resolve() == reported, f'{label}: Work: line is not inside {work}: {reported}')
        summary_path = reported / SUMMARY
        summary = load_json(summary_path, f'{label}/{SUMMARY}')
        report.update(summary=str(summary_path), local_summary=summary)
        # The manifest is re-read after the build: an input that changed while building blocks.
        _, after = pinned_inputs(recipe)
        report['inputs_after'] = dict(after)
        require(after == manifest, f'{label}: recipe inputs changed during the build')
        evidence = collect(reported, summary, port, label)
        report.update(evidence, status='passed')
        return report
    except Exception as exc:  # a crashed round is a blocked gate, never a missing report
        report.update(status='failed', failure=f'{type(exc).__name__}: {exc}')
        return report


def build_records(summary, label):
    """The runtime, native and patches records of one round, each one required.

    A round that omits any of them cannot be compared, so it fails here with the missing field
    named. Every round that passes carries all three, which is what compare() relies on: two
    rounds that both lack a record never count as agreeing.
    """
    records = {}
    for key in RECORD_FIELDS:
        require(key in summary and summary[key] is not None, f'{label}: local-summary.json has no {key} record')
        records[key] = summary[key]
    native = records['native']
    require(isinstance(native, dict) and native, f'{label}: native record is not a non-empty object')
    toolchain = native.get('toolchain')
    require(isinstance(toolchain, dict), f'{label}: native record has no toolchain object')
    for key in NATIVE_FIELDS:
        require(toolchain.get(key) is not None, f'{label}: native.toolchain has no {key}')
    return records


def read_sign_record(work, artifacts, label):
    """dist-signed/sign-record.json as written by finalize_native(): the signer tool (path and
    sha256) and every ELF member's digest before and after signing.

    The digests must describe this round's own pre-signature and self-signed wheels exactly,
    otherwise the record is not evidence of what was signed. What is returned is compared
    between rounds like the build records: a different signer or different signing digests
    blocks the gate.
    """
    record = load_json(work / SIGN_RECORD, f'{label}/{SIGN_RECORD}')
    tool = record.get('tool')
    require(isinstance(tool, dict) and isinstance(tool.get('path'), str) and tool['path'].strip()
            and isinstance(tool.get('sha256'), str) and DIGEST.fullmatch(tool['sha256']),
            f'{label}: {SIGN_RECORD} does not name the signer tool path and sha256')
    members = record.get('elf_members')
    require(isinstance(members, list), f'{label}: {SIGN_RECORD} has no elf_members list')
    for item in members:
        require(isinstance(item, dict) and isinstance(item.get('name'), str)
                and all(isinstance(item.get(key), str) and DIGEST.fullmatch(item[key])
                        for key in ('sha256_before', 'sha256_after')),
                f'{label}: {SIGN_RECORD} has a malformed elf_members entry: {item!r}')
    before, after = artifacts['wheel']['inspection'], artifacts['self_signed_wheel']['inspection']
    signed = {item['name']: item for item in members}
    require(sorted(signed) == sorted(before['elf']) == sorted(after['elf']),
            f'{label}: {SIGN_RECORD} does not list exactly the ELF members of the wheels')
    for name, item in signed.items():
        require(item['sha256_before'] == before['members'][name] and item['sha256_after'] == after['members'][name],
                f'{label}: {SIGN_RECORD} digests for {name} do not match the pre-signature and '
                'self-signed wheels')
    return {'tool': {'path': tool['path'], 'sha256': tool['sha256']},
            'elf_members': [{'name': item['name'], 'sha256_before': item['sha256_before'],
                             'sha256_after': item['sha256_after']} for item in members]}


def test_commands(port, label):
    """What native_tests may record, from the recipe's test.commands. Returns (required, allowed).

    builders/core/plan.py keeps every string command and, for a {"when": ..., "run": ...} command,
    only its `run`, and only when `when` is absent or holds for the runtime; the executor records
    that list as native_tests. So every string command must appear in native_tests, and so must
    the `run` of a command without `when` (it always holds), while the `run` behind a `when` may
    or may not appear. Nothing else may appear.
    """
    required, allowed = [], []
    for command in port['test']['commands']:
        if isinstance(command, str):
            required.append(command)
            allowed.append(command)
            continue
        require(isinstance(command, dict) and isinstance(command.get('run'), str) and command['run'],
                f'{label}: recipe test command is neither a string nor a dict with run: {command!r}')
        allowed.append(command['run'])
        if 'when' not in command:
            required.append(command['run'])
    return required, allowed


def collect(work, summary, port, label):
    """Validate one round's local-summary.json and artefacts; return the evidence to compare."""
    require(summary.get('mode') == 'native', f'{label}: local-summary.json mode is {summary.get("mode")!r}, not native')
    require(summary.get('kind') == 'port' and summary.get('name') == port['name']
            and summary.get('version') == port['version'], f'{label}: local-summary.json identity mismatch')
    require(summary.get('device_tested') is True and summary.get('test_status') == 'passed',
            f'{label}: native installation or functional tests did not pass')
    commands = summary.get('native_tests')
    required, allowed = test_commands(port, label)
    require(isinstance(commands, list) and commands and all(isinstance(c, str) for c in commands),
            f'{label}: native_tests is not a list of test commands')
    missing = [c for c in required if c not in commands]
    require(not missing, f'{label}: native_tests does not record every recipe test command: missing {missing}')
    foreign = [c for c in commands if c not in allowed]
    require(not foreign, f'{label}: native_tests records commands that are not in the recipe: {foreign}')
    require(summary.get('signing_status') == 'self-signed', f'{label}: signing status is {summary.get("signing_status")!r}')

    artifacts = {}
    for field, directory in (('wheel', 'dist'), ('self_signed_wheel', 'dist-signed')):
        relative = summary.get(field)
        require(isinstance(relative, str) and relative, f'{label}: local-summary.json has no {field}')
        path = work / relative
        require(Path(relative).parts[:1] == (directory,) and len(Path(relative).parts) == 2,
                f'{label}: {field} is not directly under {directory}/: {relative}')
        require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
                f'{label}: {field} is not a fresh regular file: {path}')
        audit = summary.get('audit' if field == 'wheel' else 'signed_audit')
        digest = sha256_file(path)
        require(isinstance(audit, dict) and audit.get('sha256') == digest,
                f'{label}: {field} hash does not match local-summary.json')
        artifacts[field] = {'path': str(path), 'sha256': digest, 'bytes': path.stat().st_size}
    require(artifacts['wheel']['sha256'] != artifacts['self_signed_wheel']['sha256'],
            f'{label}: self-signing did not change the wheel')
    tested = summary.get('tested_wheel')
    require(tested == summary.get('self_signed_wheel') and summary.get('tested_sha256') == artifacts['self_signed_wheel']['sha256'],
            f'{label}: the tested wheel is not the recorded self-signed wheel')
    for field, info in artifacts.items():
        info['inspection'] = inspect_wheel(Path(info['path']), port, label, field)
    # The backend's own output before finalize_native() normalizes it. Evidence only: a
    # difference here is never a gate condition, it just says which layer a difference is in.
    raw_dir = work / 'dist-raw'
    raw = sorted(p for p in raw_dir.glob('*.whl')) if raw_dir.is_dir() else []
    raw_wheel = None
    if len(raw) == 1 and raw[0].is_file() and raw[0].resolve() == raw[0]:
        raw_wheel = {'path': str(raw[0]), 'sha256': sha256_file(raw[0]), 'bytes': raw[0].stat().st_size}
    return {'artifacts': artifacts, 'native_tests': commands, 'raw_wheel': raw_wheel,
            'sign_record': read_sign_record(work, artifacts, label), **build_records(summary, label)}


# ---------------------------------------------------------------- wheel inspection

def elf_sections(data):
    """Section name -> sha256 for one ELF64 little-endian AArch64 member; .text is what matters."""
    require(data[:7] == b'\x7fELF\x02\x01\x01' and int.from_bytes(data[18:20], 'little') == 183,
            'expected an ELF64 little-endian AArch64 member')
    offset = int.from_bytes(data[40:48], 'little')
    size, count, strings = struct.unpack_from('<HHH', data, 58)
    require(size == 64 and 0 < strings < count and offset + count * size <= len(data), 'invalid ELF section table')
    start, length = struct.unpack_from('<QQ', data, offset + strings * size + 24)
    require(start + length <= len(data), 'invalid ELF section name table')
    table = data[start:start + length]
    sections = {}
    for index in range(count):
        pos = offset + index * size
        name, _kind = struct.unpack_from('<II', data, pos)
        address, file_offset, length = struct.unpack_from('<QQQ', data, pos + 16)
        end = table.find(b'\0', name)
        require(end >= name, 'invalid ELF section name')
        if length and file_offset + length <= len(data):
            sections.setdefault(table[name:end].decode(), []).append(sha256(data[file_offset:file_offset + length]))
    return {name: digests for name, digests in sections.items()}


def inspect_wheel(path, port, label, field):
    """Read-only layout: members, permissions, RECORD and ELF details for diagnosis."""
    name, version = port['name'].replace('-', '_'), port['version']
    tag = 'cp312-cp312-ohos_aarch64'
    require(path.name == f'{name}-{version}-{tag}.whl', f'{label}: unexpected wheel name: {path.name}')
    members, payload, executable, record, record_name = {}, {}, set(), None, None
    elf, zip_meta, text_head = {}, {}, {}
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        require(len({i.filename for i in infos}) == len(infos), f'{label}: duplicate wheel members')
        for order, info in enumerate(infos):
            require(not info.is_dir(), f'{label}: unexpected directory member {info.filename!r}')
            require(info.filename.split('/')[0] == f'{name}-{version}.dist-info' or '.dist-info' not in info.filename,
                    f'{label}: unexpected dist-info location {info.filename!r}')
            mode = (info.external_attr >> 16) & 0o7777
            if mode & 0o111:
                executable.add(info.filename)
            data = archive.read(info)
            payload[info.filename] = data          # raw bytes, needed to verify RECORD below
            members[info.filename] = sha256(data)  # hex digest, for the report and comparisons
            # ZIP metadata that may differ while member bytes stay identical.
            zip_meta[info.filename] = {'order': order, 'date_time': list(info.date_time),
                                      'compress_type': info.compress_type, 'external_attr': info.external_attr}
            if info.filename.endswith('.dist-info/RECORD'):
                require(record is None, f'{label}: more than one RECORD member')
                record, record_name = data, info.filename
            if info.filename.endswith('.so') or data[:4] == b'\x7fELF':
                elf[info.filename] = {'sections': elf_sections(data)}
            elif '.dist-info/' in info.filename and not info.filename.endswith('/RECORD'):
                text_head[info.filename] = text_head_lines(data)
    # record_name was set while reading the archive (the real path is <name>-<version>.dist-info/RECORD).
    require(record is not None and record_name in members, f'{label}: no RECORD member')
    rows = {}
    for line in record.decode('utf-8').splitlines():
        parts = line.rsplit(',', 2)
        require(len(parts) == 3, f'{label}: invalid RECORD row')
        rows[parts[0]] = (parts[1], parts[2])
    # RECORD lists sha256=<urlsafe-base64 digest> and the byte length of every member but itself.
    expected = {n: ('sha256=' + base64.urlsafe_b64encode(hashlib.sha256(payload[n]).digest()).rstrip(b'=').decode(),
                    str(len(payload[n])))
                for n in payload if n != record_name}
    record_ok = set(rows) == set(members) and all(rows[n] == v for n, v in expected.items()) \
        and rows[record_name] == ('', '')
    return {'members': members, 'executable': sorted(executable), 'elf': elf, 'zip': zip_meta,
            'text_head': text_head,
            'record_consistent': record_ok, 'record_rows': len(rows), 'member_count': len(members)}


TEXT_HEAD_LINES = 12
TEXT_HEAD_BYTES = 4096


def text_head_lines(data):
    """First lines of a small text member, for showing which field differs. Never for binaries."""
    if len(data) > TEXT_HEAD_BYTES or b'\0' in data:
        return None
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    return text.splitlines()[:TEXT_HEAD_LINES]


# ---------------------------------------------------------------- comparison

def compare(base, other):
    """Compare one round against the baseline. Returns {'equal', 'sha256', 'differences', 'layer',
    'record_differences', 'raw_wheel', 'sign_record'}.

    `equal` is decided by the whole-file SHA-256 of the pre-signature and the signed wheel and by
    the records: runtime, native and patches from local-summary.json, and the sign record (signer
    tool path and sha256, every ELF member's digest before and after signing). They are listed
    under `record_differences`. A record missing on both sides is not agreement. `layer` attributes
    a difference to the compile/link, normalization, signing or record layer; it is derived from
    the recorded evidence and is informative only.
    """
    a, b = base['artifacts'], other['artifacts']
    result = {'equal': True, 'sha256': {}, 'differences': [], 'record_differences': [], 'layer': None}
    for field in ('wheel', 'self_signed_wheel'):
        left, right = a[field], b[field]
        result['sha256'][field] = {base['round']: left['sha256'], other['round']: right['sha256']}
        if left['sha256'] != right['sha256']:
            result['equal'] = False
            result['differences'].extend(diagnose(field, left['inspection'], right['inspection']))
    for key in (*RECORD_FIELDS, 'sign_record'):
        # collect() refuses a round that lacks a record; the None check keeps compare() itself
        # from ever reading two absent records as equal.
        if base.get(key) is None or other.get(key) is None or base[key] != other[key]:
            result['equal'] = False
            result['record_differences'].append(key)
    result['raw_wheel'] = {r['round']: (r['raw_wheel'] or {}) for r in (base, other)}
    result['sign_record'] = {r['round']: r.get('sign_record') for r in (base, other)}
    if not result['equal']:
        result['layer'] = attribute_layer(base, other)
    return result


def compare_all(rounds):
    """Every round after the first against the baseline, plus one overall verdict."""
    base, others = rounds[0], rounds[1:]
    per_round = {other['round']: compare(base, other) for other in others}
    mismatched = [label for label, result in per_round.items() if not result['equal']]
    return {'baseline': base['round'], 'equal': not mismatched, 'mismatched_rounds': mismatched,
            'rounds': per_round}


def attribute_layer(first, second):
    """Name the layer where the first difference appears, from evidence only."""
    fields = ('wheel', 'self_signed_wheel')
    if all(first['artifacts'][f]['sha256'] == second['artifacts'][f]['sha256'] for f in fields):
        return 'records: every wheel is identical, a build record or the sign record differs'
    raw_a, raw_b = first.get('raw_wheel'), second.get('raw_wheel')
    if raw_a is None or raw_b is None:
        return 'undetermined: dist-raw/ wheel missing in at least one round'
    if raw_a['sha256'] != raw_b['sha256']:
        return 'compile/link: the raw backend wheels already differ'
    if first['artifacts']['wheel']['sha256'] != second['artifacts']['wheel']['sha256']:
        return 'normalization: raw backend wheels are identical, normalized wheels differ'
    return 'signing: raw and normalized wheels are identical, self-signed copies differ'


def diagnose(field, left, right):
    """Explain a whole-file difference level by level. Never a substitute for the hash check."""
    found = []
    names = sorted(set(left['members']) | set(right['members']))
    changed = [n for n in names if left['members'].get(n) != right['members'].get(n)]
    if changed:
        found.append(f'{field}: member content differs for {len(changed)} member(s): '
                     + ', '.join(changed[:8]) + (' ...' if len(changed) > 8 else ''))
    if left['executable'] != right['executable']:
        found.append(f'{field}: permissions differ: '
                     + ', '.join(sorted(set(left['executable']) ^ set(right['executable']))[:8]))
    for name in sorted(set(left['elf']) | set(right['elf'])):
        ls = left['elf'].get(name, {}).get('sections', {})
        rs = right['elf'].get(name, {}).get('sections', {})
        sections = sorted(s for s in set(ls) | set(rs) if ls.get(s) != rs.get(s))
        if sections:
            found.append(f'{field}: ELF {name} differs in sections: ' + ', '.join(sections[:10]))
    if left['record_rows'] != right['record_rows'] or left['record_consistent'] != right['record_consistent']:
        found.append(f'{field}: RECORD differs (rows {left["record_rows"]} vs {right["record_rows"]}, '
                     f'consistent {left["record_consistent"]} vs {right["record_consistent"]})')
    found.extend(diagnose_zip(field, left.get('zip', {}), right.get('zip', {})))
    found.extend(diagnose_text(field, left.get('text_head', {}), right.get('text_head', {})))
    if not found:
        found.append(f'{field}: whole-file SHA-256 differs although members, permissions, ELF sections, '
                     'RECORD and known ZIP metadata agree; inspect the archive comment or extra fields')
    return found


def diagnose_text(field, left, right, limit=4):
    """Show the first differing lines of small text members (METADATA, WHEEL, entry_points.txt...)."""
    found = []
    for name in sorted(set(left) | set(right)):
        ls, rs = left.get(name), right.get(name)
        if ls == rs:
            continue
        if ls is None or rs is None:
            found.append(f'{field}: text member {name} present in one round only')
            continue
        lines = [f'{field}: {name} differs (first {limit} differing lines):']
        shown = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ls, rs, autojunk=False).get_opcodes():
            if tag == 'equal':
                continue
            for text in ls[i1:i2]:
                if shown < limit:
                    lines.append(f'  - {text}')
                    shown += 1
            for text in rs[j1:j2]:
                if shown < limit:
                    lines.append(f'  + {text}')
                    shown += 1
            if shown >= limit:
                break
        found.append('\n'.join(lines))
    return found


def diagnose_zip(field, left, right):
    """List ZIP metadata that differs for members whose bytes are identical."""
    found = []
    common = [n for n in left if n in right and left[n] != right[n]]
    if not common:
        return found
    for key, title in (('order', 'member order'), ('date_time', 'date_time'), ('compress_type', 'compress_type'),
                       ('external_attr', 'external_attr')):
        changed = [n for n in common if left[n].get(key) != right[n].get(key)]
        if changed:
            sample = ', '.join(f'{n} ({left[n].get(key)!r} vs {right[n].get(key)!r})' for n in changed[:4])
            found.append(f'{field}: ZIP {title} differs for {len(changed)} member(s): ' + sample
                         + (' ...' if len(changed) > 4 else ''))
    return found


# ---------------------------------------------------------------- entry point

def tool_versions(names=('build', 'setuptools', 'wheel', 'pip')):
    """Installed versions of the build tools, or None for each one that is not installed.

    Only importlib.metadata.version() is consulted; a missing distribution is recorded, never
    an error, so this never interferes with imports elsewhere in the interpreter.
    """
    from importlib import metadata
    versions = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def environment_evidence():
    """Interpreter, build tool versions and the environment whitelist, recorded in the report."""
    return {'interpreter': native_environment(), 'tools': tool_versions(),
            'environment_whitelist': sorted(PASS_ENV), 'fixed_environment': dict(REPRO_ENV)}


def result_table(report):
    """Top-level digest meant to be copied straight into a results table."""
    rows = []
    for item in report['rounds']:
        artifacts = item.get('artifacts') or {}
        signer = (item.get('sign_record') or {}).get('tool') or {}
        rows.append({'round': item['round'], 'status': item['status'],
                     'wheel_sha256': (artifacts.get('wheel') or {}).get('sha256'),
                     'self_signed_sha256': (artifacts.get('self_signed_wheel') or {}).get('sha256'),
                     'raw_wheel_sha256': (item.get('raw_wheel') or {}).get('sha256'),
                     'signer_path': signer.get('path'), 'signer_sha256': signer.get('sha256')})
    interpreter = (report.get('environment') or {}).get('interpreter') or {}
    port = report.get('port') or {}
    return {'name': port.get('name'), 'version': port.get('version'), 'recipe': report.get('recipe'),
            'rounds_requested': report.get('rounds_requested'), 'rounds_completed': sum(
                r['status'] == 'passed' for r in report['rounds']),
            'interpreter_version': interpreter.get('python'), 'status': report['status'],
            'equal': (report.get('comparison') or {}).get('equal'), 'hashes': rows}


def accept(recipe, out, source_cache=None, rounds=DEFAULT_ROUNDS):
    """Run the whole gate. Always returns a report dict; 'passed' is true only when all rounds
    are byte-identical to the baseline."""
    report = {'schema': 'accept/v2', 'official': False, 'status': 'failed', 'recipe': None,
              'rounds_requested': None, 'port': None, 'rounds': [], 'comparison': None,
              'environment': None, 'summary': None, 'failure': None}
    try:
        report['environment'] = environment_evidence()
        report['rounds_requested'] = parse_rounds(rounds)
        report['out'] = None
        recipe = recipe_identity(recipe)
        report['recipe'] = str(recipe)
        out = Path(out)
        if not out.is_absolute():
            out = ROOT / out
        # Resolve links in the parent only: build.py prints the real Work: path, and run_round()
        # compares it with this directory, so both must be built from the same real parent. The
        # leaf itself must not exist yet and is therefore created, never resolved.
        out = out.parent.resolve() / out.name
        require(out.parent.is_dir(), f'--out must be under an existing directory: {out}')
        require(not out.exists() and not out.is_symlink(), f'--out must be a new directory: {out}')
        out.mkdir(mode=0o700)
        report['out'] = str(out)
        if source_cache is not None:
            source_cache = Path(source_cache)
            if not source_cache.is_absolute():
                source_cache = ROOT / source_cache
            require(source_cache.is_dir() and source_cache.resolve() == source_cache,
                    f'--source-cache must be an existing real directory: {source_cache}')
            require(not source_cache.is_relative_to(out) and not out.is_relative_to(source_cache),
                    '--source-cache must be separate from --out')
        report['source_cache'] = str(source_cache) if source_cache else None
        port, manifest = pinned_inputs(recipe)
        report['port'] = {'name': port['name'], 'version': port['version']}
        report['inputs'] = dict(manifest)
        for index in range(report['rounds_requested']):
            report['rounds'].append(run_round(recipe, index, port, manifest, source_cache, out))
            last = report['rounds'][-1]
            if last['status'] != 'passed':
                raise GateError(last['failure'])
        missing = [round_label(i) for i in range(report['rounds_requested'])][len(report['rounds']):]
        require(not missing, f'independent build rounds missing: {", ".join(missing)}')
        report['comparison'] = compare_all(report['rounds'])
        comparison = report['comparison']
        require(comparison['equal'], 'wheel hashes or build records differ from the baseline in rounds: '
                + ', '.join(comparison['mismatched_rounds']))
        report['status'] = 'passed'
    except Exception as exc:  # every failure, including unexpected ones, must reach the report
        report['failure'] = f'{type(exc).__name__}: {exc}'
    report['summary'] = result_table(report)
    return report


def write_report(report, out):
    """Always leave a readable accept.json. If the full report cannot be serialized, fall back to
    a minimal failed report so the gate never exits without one."""
    path = Path(out) / 'accept.json'
    try:
        text = json.dumps(report, ensure_ascii=False, indent=2, default=repr) + '\n'
    except Exception as exc:  # the report itself is evidence; never lose it to a serialization error
        minimal = {'schema': 'accept/v2', 'official': False, 'status': 'failed',
                   'failure': f'report serialization failed: {type(exc).__name__}: {exc}',
                   'original_status': report.get('status'), 'original_failure': report.get('failure'),
                   'recipe': report.get('recipe'), 'out': str(out)}
        text = json.dumps(minimal, ensure_ascii=False, indent=2) + '\n'
    path.write_text(text, encoding='utf-8')
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('recipe', type=Path, help='version directory under archives/ (relative to the repository root)')
    parser.add_argument('--out', type=Path, required=True, help='new directory for the rounds and accept.json')
    parser.add_argument('--source-cache', type=Path, help='read-only cache with <sha256>/data pinned inputs')
    parser.add_argument('--rounds', default=DEFAULT_ROUNDS,
                        help=f'number of independent builds, each compared with the first (integer >= {MIN_ROUNDS}; default {DEFAULT_ROUNDS})')
    args = parser.parse_args(argv)
    try:
        report = accept(args.recipe, args.out, args.source_cache, args.rounds)
    except Exception as exc:  # accept() should not raise; if it does, still leave a failed report
        report = {'schema': 'accept/v2', 'official': False, 'status': 'failed', 'recipe': None,
                  'rounds_requested': None, 'port': None, 'rounds': [], 'comparison': None,
                  'environment': None, 'summary': None, 'failure': f'{type(exc).__name__}: {exc}',
                  'out': None}
        report['summary'] = result_table(report)
    try:
        out = reserve_output(report, args.out)
        path = write_report(report, out)
    except Exception as exc:  # last resort: the gate must never exit without a report
        import tempfile
        fallback = Path(tempfile.mkdtemp(prefix='accept-blocked-'))
        report.update(status='failed', out=str(fallback),
                      failure=f'could not write the report ({type(exc).__name__}: {exc}); '
                              f'original failure: {report.get("failure")}')
        path = write_report(report, fallback)
    print(f'{report["status"].upper()}: {path}', flush=True)
    if report['failure']:
        print(f'accept: {report["failure"]}', file=sys.stderr)
    return 0 if report['status'] == 'passed' else 1


def reserve_output(report, requested):
    """The report location: the run's own --out, or a fresh sibling when it was never created."""
    out = report.get('out')
    if out is not None:
        return Path(out)
    out = Path(requested)
    if not out.is_absolute():
        out = ROOT / out
    # Same normalisation as accept(): the parent is resolved, the leaf is created fresh.
    out = out.parent.resolve() / out.name
    # Blocked before the output root existed (bad --out, non-native host): leave the report
    # beside the requested location without ever writing into an existing directory.
    try:
        out.mkdir(mode=0o700, parents=False)
    except OSError:
        raise GateError(f'--out must be a new directory: {out}') from None
    report['out'] = str(out)
    return out


if __name__ == '__main__':
    sys.exit(main())

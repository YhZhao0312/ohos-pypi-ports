"""Validate build.json v1 and prepare pinned inputs before running a build."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

from common.reproducible import DEFAULT_EPOCH


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _digest(value):
    _require(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value), 'invalid sha256')


def _https(url):
    _require(isinstance(url, str) and url.startswith('https://') and
             not re.search(r'[\s\x00-\x1f\\]', url), 'HTTPS required')
    parts = urllib.parse.urlsplit(url)
    _require(parts.hostname and parts.username is None and parts.port != 0, 'invalid HTTPS URL')


class _HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Check each hop before urllib makes the next request.
        _https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _no_links(path):
    for part in (*reversed(path.parents), path):
        _require(not part.is_symlink(), f'symlink not allowed: {part}')


def _regular(path):
    _no_links(path)
    _require(path.is_file(), f'not a regular file: {path}')


def verify(path: Path, digest: str) -> None:
    _digest(digest)
    _regular(path)
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    _require(actual == digest, f'hash mismatch: {path}')


def _check_spec(spec, *, source=False):
    _require(isinstance(spec, dict), 'expected resource object')
    kinds = ('file', 'archive', 'sdist') if source else ('file', 'archive')
    _require((source and set(spec) == {'url', 'sha256'}) or
             (set(spec) == {'type', 'url', 'sha256'} and spec['type'] in kinds), 'unsupported resource')
    _digest(spec['sha256'])
    _https(spec['url'])


def fetch(spec: dict, cache: Path) -> Path:
    """Reuse verified cache entries, including zero-byte files, without writing on hits."""
    _check_spec(spec, source=True)
    digest = spec['sha256']
    path = cache / digest / 'data'
    _no_links(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            download = Path(tmp) / 'data'
            opener = urllib.request.build_opener(_HTTPSRedirect())
            with opener.open(spec['url'], timeout=60) as response, download.open('xb') as out:
                _https(response.url)
                shutil.copyfileobj(response, out)
            verify(download, digest)
            # Publish as an exclusive copy: the cache may live on a file system without hard links.
            try:
                copy_new(download, path)
            except FileExistsError:
                # Another build won the race. Verify its entry rather than replacing it.
                pass
            # Check the published entry before the download is deleted with the temporary directory.
            verify(path, digest)
    verify(path, digest)
    return path


def _check_name(name, *, allow_root=False):
    _require(isinstance(name, str) and not re.search(r'[:\\\x00-\x1f]', name) and
             ((allow_root and name == '.') or
              all(part not in ('', '.', '..') for part in name.split('/'))), f'unsafe path: {name!r}')


def relative(root: Path, name: str) -> Path:
    _check_name(name, allow_root=True)
    path = root.absolute() / name
    _no_links(path)
    return path


def _write_new(stream, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('xb') as out:
        shutil.copyfileobj(stream, out)


def copy_new(src: Path, dest: Path) -> None:
    _regular(src)
    _no_links(dest)
    with src.open('rb') as stream:
        _write_new(stream, dest)


def _member_info(member):
    """Return the original name, directory/regular flags and permissions without following links."""
    if isinstance(member, tarfile.TarInfo):
        return member.name, member.isdir(), member.isfile(), member.mode
    mode = member.external_attr >> 16
    kind = stat.S_IFMT(mode)  # Some ZIP writers store permissions but no file type.
    directory = member.orig_filename.endswith('/')
    return (member.orig_filename.removesuffix('/'), directory and kind in (0, stat.S_IFDIR),
            not directory and kind in (0, stat.S_IFREG), mode)


def _extract(archive, dest, *, strip=0, include=None, single_root=False):
    _regular(archive)
    _no_links(dest)
    wanted = set(include) if include is not None else None
    is_zip = zipfile.is_zipfile(archive)
    with zipfile.ZipFile(archive) if is_zip else tarfile.open(archive) as package:
        members = package.infolist() if is_zip else package.getmembers()
        read = package.open if is_zip else package.extractfile
        roots = set()
        selected = {}
        for member in members:
            name, directory, regular, mode = _member_info(member)
            _check_name(name)
            parts = name.split('/')
            roots.add(parts[0])
            target = '/'.join(parts[strip:])
            # Overlay archives may contain unrelated links. Never open those members.
            if wanted is not None and target not in wanted:
                continue
            _require(regular or (directory and wanted is None), f'unsupported archive member: {name}')
            if not target and directory:
                continue
            _require(target and target not in selected, f'empty or duplicate archive target: {name}')
            selected[target] = member, directory, mode

        if single_root or wanted is not None:
            _require(len(roots) == 1, 'expected one source directory')
        if wanted is not None:
            missing = wanted - selected.keys()
            _require(not missing, f'missing overlay files: {missing}')
        if single_root:
            root, = roots
            _require(root not in selected or selected[root][1], 'expected one source directory')
        dest.mkdir(parents=True, exist_ok=not single_root)
        for name, (member, directory, mode) in selected.items():
            path = relative(dest, name)
            if directory:
                path.mkdir(parents=True, exist_ok=True)
            else:
                with read(member) as stream:
                    _write_new(stream, path)
                if mode & stat.S_IXUSR:
                    path.chmod(0o755)
        if single_root:
            return dest / root


def _fix_times(root: Path) -> None:
    """Give root and everything below it the fixed archive timestamp, DEFAULT_EPOCH.

    _write_new() creates every member anew, so its modification time is the moment of this build,
    and a source file using __TIMESTAMP__ would compile a different string in every round. The
    value is the one finalize_native() applies to the wheel. unpack() never creates symbolic
    links; should one be met, its own time is set without following it where the platform allows
    that, and otherwise it is skipped and reported.
    """
    times = (DEFAULT_EPOCH, DEFAULT_EPOCH)
    os.utime(root, times)
    for directory, subdirectories, files in os.walk(root):
        for name in (*subdirectories, *files):
            path = os.path.join(directory, name)
            if not os.path.islink(path):
                os.utime(path, times)
            elif os.utime in os.supports_follow_symlinks:
                try:
                    os.utime(path, times, follow_symlinks=False)
                except (NotImplementedError, OSError) as exc:
                    print(f'Timestamp: skipped symbolic link {path}: {exc}', flush=True)
            else:
                print(f'Timestamp: skipped symbolic link {path}: os.utime cannot set a link here',
                      flush=True)


def unpack(archive: Path, dest: Path) -> Path:
    """Unpack an sdist into a fresh directory and return its sole top-level directory.

    Every extracted file and directory then carries the fixed timestamp, see _fix_times().
    """
    root = _extract(archive, dest, single_root=True)
    _fix_times(dest)
    return root


def _validate_step(step, resources):
    _require(isinstance(step, dict), 'expected prepare step object')
    action = step.get('action')
    name = step.get('resource')
    _require(isinstance(name, str) and name in resources, f'unknown resource: {name}')
    fields = {'action', 'resource'}
    if action == 'fetch':
        _require(set(step) == fields, 'unsupported fetch options')
        return
    _require(action in ('copy', 'extract', 'overlay'), f'unsupported action: {action}')
    fields.update(('target', 'destination'))
    _require(step.get('target') in ('source', 'resources'), 'unsupported target')
    _check_name(step.get('destination'), allow_root=action != 'copy')
    if action != 'copy':
        _require(resources[name]['type'] == 'archive', f'{action} requires an archive')
        strip = step.get('strip_components', 0)
        _require(type(strip) is int and strip >= 0, 'invalid strip_components')
        if 'strip_components' in step:
            fields.add('strip_components')
        if action == 'overlay':
            fields.add('include')
            include = step.get('include')
            _require(step['target'] == 'source' and strip == 1 and isinstance(include, list) and include,
                     'overlay requires source, strip_components=1 and a nonempty include list')
            for path in include:
                _check_name(path)
            _require(len(set(include)) == len(include), 'duplicate overlay path')
    _require(set(step) == fields, f'unsupported {action} options')


def validate_config(config: dict) -> None:
    """Check all declarations and references before performing any I/O. {} means no build.json."""
    _require(isinstance(config, dict), 'expected build.json object')
    if not config:
        return
    _require(type(config.get('schema_version')) is int and config['schema_version'] == 1 and
             set(config) <= {'schema_version', 'resources', 'prepare', 'toolchain', 'options'},
             'unsupported build.json')
    resources = config.get('resources', {})
    steps = config.get('prepare', [])
    _require(isinstance(resources, dict) and isinstance(steps, list), 'invalid resources or prepare')
    for name, spec in resources.items():
        _require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name),
                 f'invalid resource name: {name}')
        _check_spec(spec)
    for step in steps:
        _validate_step(step, resources)

    tools = config.get('toolchain', {})
    _require(isinstance(tools, dict) and set(tools) <= {'requires'}, 'unsupported toolchain')
    requires = tools.get('requires', [])
    _require(isinstance(requires, list) and all(isinstance(tool, str) and
             re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+-]*', tool) for tool in requires) and
             len(set(requires)) == len(requires), 'invalid toolchain.requires')
    options = config.get('options', {})
    _require(isinstance(options, dict) and set(options) <= {'build_isolation'} and
             options.get('build_isolation', False) is False, 'unsupported build options')


def prepare_inputs(config: dict, work: Path, source: Path, cache: Path) -> None:
    validate_config(config)
    roots = {'source': source, 'resources': work / 'resources'}
    for step in config.get('prepare', []):
        action = step['action']
        artifact = fetch(config['resources'][step['resource']], cache)
        if action == 'fetch':
            continue
        dest = relative(roots[step['target']], step['destination'])
        if action == 'copy':
            copy_new(artifact, dest)
        else:
            _extract(artifact, dest, strip=step.get('strip_components', 0), include=step.get('include'))

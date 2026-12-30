"""Host-only verification of a pinned, dependency-free pure Python wheel."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wheel_url(port, filename, digest):
    name, version = port['name'], port['version']
    url = f'https://pypi.org/pypi/{name}/{version}/json'
    with urllib.request.urlopen(url, timeout=60) as response:
        require(response.url == url, 'unexpected PyPI redirect')
        release = json.load(response)
    info = release['info']
    require(re.sub('[-_.]+', '-', info['name'].lower()) == name and info['version'] == version,
            'unexpected PyPI release')
    matches = [item for item in release['urls'] if item['filename'] == filename
               and item['packagetype'] == 'bdist_wheel' and item['digests']['sha256'] == digest]
    require(len(matches) == 1, 'no unique PyPI wheel matching filename and sha256')
    url = matches[0]['url']
    require(url.startswith('https://files.pythonhosted.org/') and url.endswith('/' + filename),
            'unexpected PyPI wheel URL')
    return url


def verify_digest(path, digest):
    with path.open('rb') as stream:
        require(hashlib.file_digest(stream, 'sha256').hexdigest() == digest, 'wheel hash mismatch')


def fetch_wheel(port, work, cache):
    artifact, = port['source']['artifacts']
    filename, digest = artifact['filename'], artifact['sha256']
    name, version = port['name'], port['version']
    require(re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', name) and
            re.fullmatch(r'[0-9][a-zA-Z0-9._+!]*', version), 'invalid project or version')
    stem = name.replace('-', '_') + '-' + version
    require(filename == stem + '-py3-none-any.whl', 'expected a py3-none-any wheel for this release')
    require(re.fullmatch('[0-9a-f]{64}', digest), 'invalid sha256')
    cached = cache / digest / 'data'
    if not cached.exists():
        url = wheel_url(port, filename, digest)
        cached.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            download = Path(tmp) / filename
            with urllib.request.urlopen(url, timeout=60) as response, download.open('xb') as out:
                require(response.url == url, 'unexpected wheel redirect')
                shutil.copyfileobj(response, out)
            verify_digest(download, digest)
            download.replace(cached)

    wheel = work / 'wheel' / filename
    wheel.parent.mkdir()
    shutil.copyfile(cached, wheel)
    verify_digest(wheel, digest)
    with zipfile.ZipFile(wheel) as archive:
        metadata = archive.read(stem + '.dist-info/WHEEL').decode().splitlines()
        require('Root-Is-Purelib: true' in metadata and 'Tag: py3-none-any' in metadata,
                'expected pure Python wheel metadata')
        for member in archive.infolist():
            with archive.open(member) as stream:
                require(not member.filename.endswith(('.so', '.pyd', '.dll', '.dylib')) and
                        stream.read(4) != b'\x7fELF', f'native wheel member: {member.filename}')
    return wheel


def sandbox():
    cmd = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
           '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
           '--symlink', 'usr/bin', '/bin', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp',
           '--setenv', 'HOME', '/tmp', '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'PATH', '/usr/bin:/bin']
    for prefix in dict.fromkeys((sys.base_prefix, sys.prefix)):
        if prefix != '/usr':
            cmd += ['--ro-bind', prefix, prefix]
    return cmd


# -I -S excludes the script directory, PYTHONPATH and both system and venv site-packages.
RUN_TEST = """\
import importlib, runpy, sys
from pathlib import Path
root = Path('/installed')
sys.path.append(str(root))
for name in sys.argv[2:]:
    module = importlib.import_module(name)
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise ImportError(f'{name} was not imported from {root}')
sys.argv = sys.argv[1:2]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def verify_compat(recipe: Path, plan: dict, work: Path, cache: Path) -> None:
    port = plan['port']
    require(plan['mode'] == 'host', 'compat verification is host-only')
    require(port['kind'] == 'compat' and port['ecosystem'] == {'name': 'python', 'install': 'wheel'},
            'expected Python wheel compat recipe')
    test = port['test']
    require(port['provides'] and plan['commands'] and not any(test.get(k) for k in ('script', 'env', 'requires')),
            'expected provided modules and standalone Python test commands')
    recipe = recipe.resolve()
    scripts = []
    for command in plan['commands']:
        match = re.fullmatch(r'python (tests/(?:[\w-]+/)*[\w.-]+\.py)', command)
        require(match, 'expected python tests/<file>.py')
        script = recipe / match[1]
        require(script.is_file() and script.resolve() == script, f'invalid test path: {script}')
        scripts.append(match[1])

    wheel = fetch_wheel(port, work, cache)
    installed = work / 'installed'
    installed.mkdir()
    cmd = sandbox()

    def run(mounts, cwd, args, timeout):
        subprocess.run([*cmd, *mounts, '--chdir', cwd, '--', sys.executable, '-I', '-B', *args],
                       env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL, check=True, timeout=timeout)

    run(['--ro-bind', wheel.parent.resolve(), '/wheel', '--bind', installed.resolve(), '/installed'], '/tmp',
        ['-m', 'pip', '--isolated', '--disable-pip-version-check', 'install', '--no-index', '--no-deps',
         '--no-cache-dir', '--no-compile', '--target', '/installed', '/wheel/' + wheel.name], 600)
    for script in scripts:
        run(['--ro-bind', installed.resolve(), '/installed', '--ro-bind', recipe, '/recipe'], '/recipe',
            ['-S', '-c', RUN_TEST, script, *port['provides']], test.get('timeout_sec', 600))
    print(f'PASS (host only): {wheel.name} and functional tests', flush=True)

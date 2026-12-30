"""Self-sign or check every ELF member of an OHOS ARM64 wheel with the SDK binary-sign-tool.

Only the SDK's development self-signature status is checked, not certificate trust or release
signatures. The input wheel is never modified; signing writes a new file.
Wheel contents are untrusted: members are read into memory, never extracted under their own
names and never executed. SdkSigner runs the tool inside bwrap without network or home directory;
DeviceSigner runs the trusted tool of the HarmonyOS device itself, where no bwrap exists.
"""
import argparse
import base64
import csv
from email.parser import HeaderParser
import hashlib
import io
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import tempfile
import zipfile

TAG = 'ohos_aarch64'
UNSIGNED = 'code signature is not found'
SELF_SIGNED = 'code signature is self-sign'
# Statuses display-sign may report for a member before it is signed. Fresh output of the cross
# build host is unsigned. The device linker already writes a self-signature into every .so it
# links, so DeviceSigner also accepts self-sign there; the status then cannot tell linker output
# from an SDK-signed file. Only a byte change after signing proves that binary-sign-tool signed
# the member, and the file size does not change.
SIGNABLE_STATUSES = (UNSIGNED,)
SANDBOX = ['bwrap', '--unshare-all', '--die-with-parent', '--clearenv',
           '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
           '--dev', '/dev', '--proc', '/proc']
SIGN_TOOL = 'binary-sign-tool'
# Searched below the device's tool roots when the tool is neither in OHOS_SIGN_TOOL nor on PATH.
# The device layout is ~/usr/local/commandline-tools/<version>/sdk/default/openharmony/toolchains/lib.
TOOL_LAYOUTS = ('bin/binary-sign-tool',
                'commandline-tools/bin/binary-sign-tool',
                'command-line-tools/bin/binary-sign-tool',
                'sdk/default/openharmony/toolchains/lib/binary-sign-tool',
                '*/sdk/*/openharmony/toolchains/lib/binary-sign-tool',
                '*/*/sdk/*/openharmony/toolchains/lib/binary-sign-tool',
                '*/openharmony/toolchains/lib/binary-sign-tool',
                '*/toolchains/lib/binary-sign-tool')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def executable_tool(path, source):
    path = Path(path)
    require(path.is_absolute() and path.is_file() and os.access(path, os.X_OK),
            f'{source} must be the absolute path of an executable binary-sign-tool: {path}')
    return path.resolve()


def find_sign_tool():
    """Locate the official SDK binary-sign-tool on the target device for DeviceSigner.

    OHOS_SIGN_TOOL is the explicit override; otherwise the real PATH and the usual SDK install
    layouts below the device's tool roots are searched. Nothing is downloaded or guessed.
    """
    if os.environ.get('OHOS_SIGN_TOOL'):
        # An explicit path may use ~; anything relative would depend on the current directory.
        return executable_tool(Path(os.environ['OHOS_SIGN_TOOL']).expanduser(), 'OHOS_SIGN_TOOL')
    located = shutil.which(SIGN_TOOL)
    if located:
        return executable_tool(located, 'PATH')
    home = Path.home()
    for root in (home / 'usr' / 'local', home, Path('/opt'), Path('/usr/local')):
        if not root.is_dir():
            continue
        for layout in TOOL_LAYOUTS:
            for candidate in sorted(root.glob(layout)):
                if candidate.is_file():
                    return executable_tool(candidate, str(root))
    raise ValueError('binary-sign-tool not found: set OHOS_SIGN_TOOL to its absolute path, add it to PATH '
                     'or install the OHOS SDK commandline-tools')


def is_ohos_elf(data):
    # 64-bit little-endian ELF for AArch64, whatever the file name is (APSW ships nameless tools).
    return data[:6] == b'\x7fELF\x02\x01' and int.from_bytes(data[18:20], 'little') == 183


def record_field(data):
    return 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()


class Signer:
    """Runs binary-sign-tool on plain files in a private work directory."""

    # Development self-signature: no key store, certificate or provision profile is involved.
    SIGN_ARGUMENTS = ('sign', '-selfSign', '1', '-inFile', 'in.bin', '-outFile', 'out.bin')
    # Fresh output of the cross build host is unsigned, so only "not found" may be signed.
    SIGNABLE_STATUSES = (UNSIGNED,)
    # The tool is a native executable and gets nothing from the parent environment but these.
    ENVIRONMENT_KEYS = ('PATH', 'HOME', 'TZ')

    def __init__(self):
        self.work = Path(tempfile.mkdtemp(prefix='sign-wheel-'))
        self.cmd = []  # Command prefix that runs the tool; members are passed relative to it.
        self.directory = None  # Working directory of the tool process, if it needs one.

    def close(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def _run(self, name, *arguments):
        environment = {key: os.environ[key] for key in self.ENVIRONMENT_KEYS if key in os.environ}
        result = subprocess.run([*self.cmd, *arguments], capture_output=True, text=True, timeout=120,
                                cwd=self.directory, env=environment)
        output = (result.stdout + '\n' + result.stderr).strip()
        require(result.returncode == 0, f'{name}: binary-sign-tool {arguments[0]} failed: {output[-600:]}')
        return output

    def display(self, data, name):
        (self.work / 'in.bin').write_bytes(data)
        return self._run(name, 'display-sign', '-inFile', 'in.bin')

    def sign(self, data, name):
        (self.work / 'in.bin').write_bytes(data)
        (self.work / 'out.bin').unlink(missing_ok=True)
        self._run(name, *self.SIGN_ARGUMENTS)
        output = self.work / 'out.bin'
        require(output.is_file(), f'{name}: binary-sign-tool wrote no output')
        return output.read_bytes()


class SdkSigner(Signer):
    """Runs binary-sign-tool, located next to the SDK's openharmony/native directory."""

    def __init__(self, sdk):
        tool = Path(sdk).resolve().parent / 'toolchains/lib/binary-sign-tool'
        require(tool.is_file(), f'binary-sign-tool not found next to the SDK: {tool}')
        require(shutil.which('bwrap'), 'bwrap is required to run binary-sign-tool')
        super().__init__()
        self.cmd = [*SANDBOX, '--ro-bind', str(tool), '/signer', '--bind', str(self.work), '/work',
                    '--chdir', '/work', '--', '/signer']


class DeviceSigner(Signer):
    """Runs the trusted local binary-sign-tool of the HarmonyOS device itself.

    The device offers no bwrap, so the native tool is run without a sandbox and inherits the
    environment. Only the member being processed is ever placed in the private work directory,
    under a fixed name. A successful signature is accepted only after display-sign reports
    self-sign and the member's bytes changed.
    """

    # Argument order verified on the device tool 26.0.0.201. Its [Warn] compare_elf lines are
    # part of a successful run; only the exit code and the display-sign text decide.
    SIGN_ARGUMENTS = ('sign', '-inFile', 'in.bin', '-outFile', 'out.bin', '-selfSign', '1')
    # The device linker signs its own output, so a fresh member reports self-sign as well.
    SIGNABLE_STATUSES = (SELF_SIGNED, UNSIGNED)

    def __init__(self, tool):
        self.tool = executable_tool(tool, 'signing tool')
        super().__init__()
        self.directory = self.work
        self.cmd = [str(self.tool)]


def wheel_tags(filename):
    require(filename.endswith(f'-{TAG}.whl'), f'only {TAG} wheels are accepted: {filename}')
    parts = filename[:-4].split('-')
    require(len(parts) in (5, 6) and all(parts) and (len(parts) == 5 or parts[2][0].isdigit()),
            f'invalid wheel filename: {filename}')
    # A compressed filename tag represents one WHEEL header per Python/ABI combination.
    python, abi = (field.split('.') for field in parts[-3:-1])
    for field in (python, abi):
        require(len(field) == len(set(field)) and all(re.fullmatch(r'[a-zA-Z0-9_]+', item) for item in field),
                f'invalid wheel tag: {filename}')
    return {f'{py}-{a}-{TAG}' for py in python for a in abi}


def validate_members(infos):
    names = [info.filename for info in infos]
    require(len(set(names)) == len(names), 'duplicate zip entries')
    files = {name for name in names if not name.endswith('/')}
    for info in infos:
        name = info.filename
        path = name.removesuffix('/')
        require(info.orig_filename == name and not PureWindowsPath(path).drive and '\\' not in name
                and not any(c in name for c in '\r\n')
                and all(part not in ('', '.', '..') for part in path.split('/')), f'unsafe member path: {name}')
        require((info.external_attr >> 16) & 0o170000 != 0o120000, f'link member is not allowed: {name}')
        if info.is_dir():
            require(not info.file_size and path not in files, f'invalid directory entry: {name}')
        require(not any(str(parent) in files for parent in Path(path).parents), f'file used as directory: {name}')
        require(not path.lower().endswith(('.dist-info/record.jws', '.dist-info/record.p7s')),
                f'wheel signature is not allowed: {name}')
    return files


def load(path, *, filename=None):
    """Validate layout, tags and RECORD. For a temporary copy, use its intended wheel filename."""
    tags = wheel_tags(Path(path).name if filename is None else filename)
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        files = validate_members(infos)
        contents = {info.filename: archive.read(info) for info in infos}
    roots = {name.split('/')[0] for name in contents if name.split('/')[0].endswith('.dist-info')}
    require(len(roots) == 1, 'expected one .dist-info directory')
    root, = roots
    record, wheel = f'{root}/RECORD', f'{root}/WHEEL'
    require({name for name in files if name.endswith(('.dist-info/RECORD', '.dist-info/WHEEL'))}
            == {record, wheel}, 'expected WHEEL and RECORD in the same .dist-info directory')
    headers = HeaderParser().parsestr(contents[wheel].decode())
    internal = [value.strip() for value in headers.get_all('Tag', [])]
    require(not headers.defects and not headers.get_payload().strip()
            and len(internal) == len(tags) and set(internal) == tags, 'invalid internal wheel tag')
    try:
        rows = list(csv.reader(io.StringIO(contents[record].decode(), newline=''), strict=True))
    except csv.Error as exc:
        raise ValueError(f'invalid RECORD CSV: {exc}') from exc
    require(all(len(row) == 3 and row[0] for row in rows), 'invalid RECORD row: expected path,hash,size')
    listed = {row[0]: row[1:] for row in rows}
    require(len(listed) == len(rows) and set(listed) == files, 'RECORD does not list every file exactly once')
    require(listed[record] == ['', ''], 'RECORD must have empty hash and size for itself')
    for name in files - {record}:
        digest, size = listed[name]
        require(digest == record_field(contents[name]) and size == str(len(contents[name])),
                f'RECORD mismatch: {name}')
    return infos, contents, rows


def elf_members(contents):
    elves = [name for name, data in contents.items() if data.startswith(b'\x7fELF')]
    require(elves, 'no ELF member')
    for name in elves:
        require(is_ohos_elf(contents[name]), f'not an OHOS ARM64 ELF: {name}')
    return elves


def signature_status(output):
    """The one place that interprets display-sign output.

    Returns the text of the single "code signature is ..." status line, or None when the output
    has no such line, several, or an error quoting one. Everything else the tool prints, such as
    the permission table, is skipped. display-sign exits 0 even for unsigned input, so the exit
    code and the presence of a .codesign section prove nothing.
    """
    statuses = [line.strip() for line in output.splitlines() if 'code signature is' in line]
    if len(statuses) != 1:
        return None
    # Accept the bare status or the SDK's timestamped INFO message, never an error quoting it.
    match = re.fullmatch(r'(?:(?:\d\d-\d\d \d\d:\d\d:\d\d\.\d+ )?INFO\s+-\s+)?code signature is (.+)',
                         statuses[0])
    return 'code signature is ' + match[1] if match else None


def has_status(output, expected):
    return signature_status(output) == expected


def check_wheel(wheel, signer):
    """Read-only SDK status check, not certificate or release signature verification."""
    _, contents, _ = load(wheel)
    elves = elf_members(contents)
    failed = [name for name in elves if not has_status(signer.display(contents[name], name), SELF_SIGNED)]
    require(not failed, f'self-signature not confirmed: {", ".join(failed)}')
    print(f'{Path(wheel).name}: SDK reports self-sign for all {len(elves)} ELF files; '
          'certificate trust and release signatures not verified', flush=True)


def signed_members(wheel, signer):
    """Validate `wheel`, confirm every ELF may be signed, sign each one and return the new contents.

    Returns (infos, original, signed): `signed` maps every member name to the bytes of the signed
    copy, with the ELF members replaced and RECORD rewritten. Each signed member must report
    self-sign and differ from its original bytes. Nothing is written to disk.
    """
    wheel = Path(wheel)
    infos, original, rows = load(wheel)
    record, = [name for name in original if name.endswith('.dist-info/RECORD')]
    elves = elf_members(original)
    # Read from the class: a plain stand-in without the attribute gets the module default.
    signable = getattr(type(signer), 'SIGNABLE_STATUSES', SIGNABLE_STATUSES)
    for name in elves:
        # Only the tool's own text may say whether a member can be signed; a .codesign section is
        # always present on the device and is no evidence either way.
        status = signature_status(signer.display(original[name], name))
        require(status in signable,
                f'already signed or unknown state: {name} (display-sign reported {status!r})')
    signed = dict(original)
    for name in elves:
        signed[name] = signer.sign(original[name], name)
        # Fresh linker output already reports self-sign, so the status alone proves nothing.
        require(is_ohos_elf(signed[name]) and has_status(signer.display(signed[name], name), SELF_SIGNED),
                f'self-signature not confirmed: {name}')
        require(signed[name] != original[name], f'self-signature did not change the ELF bytes: {name}')
        print(f'Signed {name}: {len(original[name])} -> {len(signed[name])} bytes', flush=True)
    lines = io.StringIO(newline='')
    writer = csv.writer(lines, lineterminator='\n')
    for name, digest, size in rows:
        if name in elves:
            digest, size = record_field(signed[name]), len(signed[name])
        writer.writerow((name, digest, size))
    signed[record] = lines.getvalue().encode()
    return infos, original, signed


def exclusive_copy(source, target):
    """Create `target` with the bytes of `source`, never replacing an existing file.

    The user storage of the device refuses hard links, so publication is a copy rather than a
    link. The copy is read back and compared with the source; one that fails to verify is
    removed again while the source stays intact.
    """
    data = Path(source).read_bytes()
    created = False
    try:
        with open(target, 'xb') as stream:
            created = True
            stream.write(data)
        require(Path(target).read_bytes() == data, f'published file differs from its source: {target}')
    except BaseException:
        if created:
            Path(target).unlink(missing_ok=True)
        raise


def sign_wheel(wheel, out_dir, signer):
    """Write a self-signed copy of `wheel` into `out_dir` under the same file name."""
    wheel, out_dir = Path(wheel), Path(out_dir)
    infos, original, signed = signed_members(wheel, signer)
    record, = [name for name in original if name.endswith('.dist-info/RECORD')]
    elves = elf_members(original)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / wheel.name
    require(not target.exists(), f'not overwriting existing file: {target}')
    fd, temporary = tempfile.mkstemp(prefix=wheel.name + '.', suffix='.tmp', dir=out_dir)
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, 'w') as archive:
            for info in infos:  # Reusing the infos keeps member order, timestamps, modes and compression.
                archive.writestr(info, signed[info.filename])
        output_infos, output, _ = load(temporary, filename=wheel.name)
        require([info.filename for info in output_infos] == [info.filename for info in infos]
                and all(a.external_attr == b.external_attr for a, b in zip(infos, output_infos)), 'layout changed')
        require(all(output[name] == original[name] for name in original if name not in elves and name != record),
                'unexpected content change')
        mask = os.umask(0)  # mkstemp creates 0600 files; publish with ordinary file permissions.
        os.umask(mask)
        # Exclusive creation: another writer's target is never replaced or reused.
        try:
            exclusive_copy(temporary, target)
        except FileExistsError as exc:
            raise ValueError(f'not overwriting existing file: {target}') from exc
        os.chmod(target, 0o666 & ~mask)
    finally:
        os.unlink(temporary)
    print(f'{wheel.name}: {len(elves)} ELF files self-signed -> {target}', flush=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wheel', type=Path, help=f'existing {TAG} wheel, left unchanged')
    parser.add_argument('--sdk', type=Path, required=True, help='SDK openharmony/native directory')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--out', type=Path, help='directory for the signed copy')
    mode.add_argument('--check', action='store_true', help='check SDK self-sign status only; write no wheel')
    args = parser.parse_args()
    signer = SdkSigner(args.sdk)
    try:
        if args.check:
            check_wheel(args.wheel, signer)
        else:
            sign_wheel(args.wheel, args.out, signer)
    finally:
        signer.close()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f'sign_wheel: {exc}') from exc

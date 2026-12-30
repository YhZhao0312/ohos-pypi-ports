"""Link pilot extensions against a maintainer-provided target libpython, without loading it.

Historical wheels came from a shared-libpython CPython whose LDSHARED carried ``-lpython3.12``:
every extension recorded ``DT_NEEDED libpython3.12.so.1.0``. The pilot has no target runtime
library, so an ordinary cross build links no libpython and is not equivalent to those wheels.
``--target-libpython`` names the target runtime file instead: it is validated by static ELF
inspection only, mounted read-only at one fixed sandbox path and added to the link flags.
Nothing here loads target code, runs ldd or modifies an existing ELF.
"""
import hashlib
from pathlib import Path
import re
import struct
import zipfile


SONAME = 'libpython3.12.so.1.0'
# The development name the linker is given inside the sandbox; the real path stays outside.
LINK_NAME = 'libpython3.12.so'
LIBRARY_DIR = Path('/target-python')
LINK_ARGS = ['-L/target-python', '-Wl,--push-state', '-Wl,--no-as-needed', '-lpython3.12',
             '-Wl,--pop-state', '-Wl,--no-undefined']
STATUSES = ('experimental', 'strict')
REQUIRED = {'Py_Initialize', 'Py_FinalizeEx', 'Py_GetVersion', 'Py_NewInterpreterFromConfig',
            'PyModule_Create2', 'PyLong_FromLong', 'PyUnicode_FromString', 'PyErr_SetString'}
PILOT_REASON = (f'No target libpython (--target-libpython): extensions are not linked against {SONAME} '
                'as historical wheels were; the pilot build is not equivalent')
STRICT_REASON = (f'Extensions link the validated target {SONAME}; equivalence with a historical wheel '
                 'still requires the member, ELF and functional comparison')


def require(condition, message):
    if not condition:
        raise ValueError(message)


class DynamicELF:
    """ELF64 LE AArch64: follow the loader's PT_DYNAMIC and file-backed PT_LOAD mappings."""

    def __init__(self, data, library=True):
        """`library` rejects executables: a libpython is a shared object without PT_INTERP."""
        self.data = data
        require(data[:7] == b'\x7fELF\x02\x01\x01', 'expected ELF64 little-endian')
        kind, machine, version, _, phoff, self.shoff, _, _, entsize, count, self.shsize, self.shnum = self.read(
            '<HHIQQQIHHHHH', 16)
        require(kind == 3, f'expected a shared object (ET_DYN), got ELF type {kind}')
        require(machine == 183, f'expected AArch64 (EM_AARCH64 = 183), got ELF machine {machine}')
        require(version == 1 and entsize == 56 and 0 < count < 65535, 'invalid ELF header or program headers')
        self.loads = []
        dynamic = []
        for i in range(count):
            typ, flags, offset, addr, _, size, memory, _ = self.read('<IIQQQQQQ', phoff + i * entsize)
            require(offset + size <= len(data), 'truncated ELF segment')
            require(not library or typ != 3, 'unexpected PT_INTERP in shared library')
            if typ == 1:
                require(memory >= size, 'invalid PT_LOAD')
                self.loads.append((addr, offset, size, flags))
            if typ == 2:
                dynamic.append((addr, offset, size))
        require(len(dynamic) == 1, 'expected one PT_DYNAMIC')
        addr, start, size = dynamic[0]
        require(size % 16 == 0 and self.offset(addr, size) == start, 'invalid PT_DYNAMIC')
        tags = {}
        for pos in range(start, start + size, 16):
            tag, value = self.read('<QQ', pos)
            if tag == 0:
                break
            tags.setdefault(tag, []).append(value)
        else:
            raise ValueError('unterminated PT_DYNAMIC')
        self.tags = tags
        self.strsize = self.one(10)  # DT_STRSZ / DT_STRTAB
        self.strtab = self.offset(self.one(5), self.strsize)
        self.needed = [self.string(index) for index in tags.get(1, [])]

    def read(self, fmt, offset):
        require(offset + struct.calcsize(fmt) <= len(self.data), 'truncated ELF structure')
        return struct.unpack_from(fmt, self.data, offset)

    def offset(self, address, length, flags=0):
        for addr, offset, size, permissions in self.loads:
            if addr <= address and address + length <= addr + size and permissions & flags == flags:
                return offset + address - addr
        raise ValueError('ELF address outside file-backed load segment')

    def executable(self, address, size):
        """True when the whole range lies in a file-backed executable PT_LOAD segment."""
        try:
            return self.offset(address, size, 1) >= 0
        except ValueError:
            return False

    def one(self, tag):
        values = self.tags.get(tag, [])
        require(len(values) == 1, f'missing or duplicate ELF dynamic tag {tag}')
        return values[0]

    def string(self, index):
        start = self.strtab + index
        end = self.data.find(b'\0', start, self.strtab + self.strsize)
        require(end > start, 'invalid dynamic string')
        return self.data[start:end].decode('utf-8')

    def rpath(self):
        return [self.string(value) for tag in (15, 29) for value in self.tags.get(tag, [])]

    def exports(self):
        # DT_HASH gives the dynamic symbol count even on sectionless libraries.
        # For GNU-hash-only inputs require a .dynsym matching DT_SYMTAB.
        addr = self.one(6)
        require(self.one(11) == 24, 'invalid DT_SYMENT')
        if 4 in self.tags:
            _, count = self.read('<II', self.offset(self.one(4), 8))
        else:
            require(self.shsize == 64, 'missing dynamic symbol table')
            sections = [self.read('<IIQQQQ', self.shoff + i * self.shsize) for i in range(self.shnum)]
            sizes = [s[5] for s in sections if s[1] == 11 and s[3] == addr and s[4] == self.offset(addr, s[5])]
            require(len(sizes) == 1 and sizes[0] % 24 == 0, 'invalid dynamic symbol table')
            count = sizes[0] // 24
        start = self.offset(addr, count * 24)
        for i in range(1, count):
            name, info, other, section, value, size = self.read('<IBBHQQ', start + i * 24)
            if name and 0 < section < 0xff00 and info >> 4 in (1, 2) and other & 3 in (0, 3):
                yield self.string(name), (info & 15, value, size)


def libpython(needed):
    return [dep for dep in needed if dep.rsplit('/', 1)[-1].startswith('libpython')]


def validate_library(data, version):
    """Static identity of a target libpython: shared object, SONAME, CPython exports and Py_Version."""
    elf = DynamicELF(data)
    soname = elf.string(elf.one(14)) if 14 in elf.tags else None
    require(soname == SONAME, f'expected DT_SONAME {SONAME}, got {soname!r}')
    require('libc.so' in elf.needed and 'libc.so.6' not in elf.needed,
            f'expected a dependency on the target libc.so, got DT_NEEDED {elf.needed}')
    symbols = dict(elf.exports())
    # A soname, a few stub functions or undefined imports are not a CPython runtime.
    functions = {name for name, (kind, addr, size) in symbols.items()
                 if kind == 2 and size and name.startswith(('Py', '_Py')) and elf.executable(addr, size)}
    require(REQUIRED <= functions, f'missing CPython exports: {sorted(REQUIRED - functions)}')
    require(len(functions) >= 500, f'only {len(functions)} Py* functions exported: not a CPython runtime')
    kind, addr, size = symbols.get('Py_Version', (0, 0, 0))
    require(kind == 1 and size == 8, 'missing exported Py_Version object')
    value, = elf.read('<Q', elf.offset(addr, size))
    actual = f'{value >> 24}.{value >> 16 & 255}.{value >> 8 & 255}'
    require(actual.startswith('3.12.'), f'not a CPython 3.12 runtime: Py_Version {actual}')
    require(actual == version, f'Py_Version {actual} differs from the target runtime {version}')
    return {'soname': SONAME, 'version': actual, 'sha256': hashlib.sha256(data).hexdigest()}


def target_link(path, runtime):
    """Describe the link mode of a cross plan. Neither mode claims equivalence with a historical wheel."""
    if path is None:
        return {'status': 'experimental', 'equivalent': False, 'reason': PILOT_REASON,
                'library': None, 'path': None, 'link_args': []}
    path = Path(path)
    if not path.is_absolute() or '\0' in str(path):
        raise ValueError(f'target libpython must be an absolute path to the real {SONAME} file: {path}')
    if path.name != SONAME:
        raise ValueError(f'expected the target runtime file named {SONAME}, got {path.name}')
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'target libpython must be a regular file at its real path, not a link: {path}')
    info = validate_library(path.read_bytes(), runtime['version'])
    return {'status': 'strict', 'equivalent': False, 'reason': STRICT_REASON, 'library': info,
            'path': str(path), 'link_args': list(LINK_ARGS)}


def check_link(link):
    """Validate the plan field before any input is fetched."""
    require(isinstance(link, dict) and link.get('status') in STATUSES and link.get('equivalent') is False
            and isinstance(link.get('reason'), str) and link.get('link_args') in ([], list(LINK_ARGS)),
            'invalid target link description')
    strict = link['status'] == 'strict'
    require(strict == bool(link['link_args']) and strict == (link.get('path') is not None),
            'inconsistent target link mode')
    library = link.get('library')
    if strict:
        require(Path(link['path']).is_absolute() and Path(link['path']).name == SONAME
                and isinstance(library, dict) and library.get('soname') == SONAME
                and isinstance(library.get('sha256'), str) and re.fullmatch('[0-9a-f]{64}', library['sha256'])
                and isinstance(library.get('version'), str) and library['version'].startswith('3.12.'),
                'invalid target library record')
    else:
        require(library is None, 'pilot link mode must not name a library')
    return link


def library_file(link):
    """The validated runtime file and its sandbox path, re-checked whenever it is mounted."""
    check_link(link)
    require(link['status'] == 'strict', 'no target libpython in pilot link mode')
    path = Path(link['path'])
    require(path.resolve() == path and path.is_file(), f'target libpython is no longer a regular file: {path}')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    require(digest == link['library']['sha256'], f'target libpython changed since it was validated: {path}')
    return path, LIBRARY_DIR / LINK_NAME


def elf_members(wheel):
    """Every ELF member of a wheel, read into memory without extraction or execution."""
    members = {}
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            with archive.open(info) as stream:
                if stream.read(4) == b'\x7fELF':
                    members[info.filename] = archive.read(info)
    return members


def check_wheel(wheel, link):
    """Verify the libpython linkage of every ELF member; return diagnostics for the summary.

    Strict mode: each CPython extension records DT_NEEDED SONAME and no search path into the
    sandbox link directory. Pilot mode: no member links an unvalidated libpython.
    """
    check_link(link)
    strict = link['status'] == 'strict'
    report = {'elf_members': 0, 'extensions': 0, 'linked_extensions': 0, 'linked_others': 0, 'rpath': {}}
    problems = []
    for name, data in elf_members(wheel).items():
        try:
            elf = DynamicELF(data, library=False)
        except ValueError as exc:
            raise ValueError(f'{name}: {exc}') from exc
        report['elf_members'] += 1
        python = libpython(elf.needed)
        basename = name.rsplit('/', 1)[-1]
        # Like audit(): a CPython extension by name, or by its exported module initializer.
        extension = ('.cpython-' in basename or basename.endswith('.abi3.so')
                     or any(symbol.startswith('PyInit_') and kind == 2 for symbol, (kind, _, _) in elf.exports()))
        if extension:
            report['extensions'] += 1
            report['linked_extensions'] += python == [SONAME]
        else:
            report['linked_others'] += python == [SONAME]
        if strict and extension and python != [SONAME]:
            problems.append(f'{name}: expected DT_NEEDED {SONAME}, found {elf.needed}')
        if not strict and python:
            problems.append(f'{name}: DT_NEEDED {python} without --target-libpython; that library is not validated')
        rpath = elf.rpath()
        if rpath:
            report['rpath'][name] = rpath
        if strict and any(p.rstrip('/') == str(LIBRARY_DIR) or p.startswith(str(LIBRARY_DIR) + '/') for p in rpath):
            problems.append(f'{name}: search path {rpath} points into the sandbox link directory')
    require(not problems, f'target link check failed for {Path(wheel).name}: ' + '; '.join(problems))
    return report

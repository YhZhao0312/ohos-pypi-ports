"""Read-only host C++ preflight for abess. No toolchain is installed."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


PROBE = b'''\
#include <optional>
#include <vector>
static_assert(__cplusplus >= 201703L);
std::optional<std::vector<int>> values;
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    # Accepted for compatibility with prepare_env.py; this check never uses the cache.
    parser.add_argument('--cache', type=Path, help='unused; no tools are downloaded')
    parser.add_argument('--offline', action='store_true', help='always offline')
    parser.add_argument('--cxx-bin', type=Path, help='trusted preinstalled c++ executable to check instead')
    args = parser.parse_args()

    if args.cxx_bin is not None and (not args.cxx_bin.is_absolute() or not args.cxx_bin.is_file()):
        parser.error('--cxx-bin requires an absolute executable file')
    candidates = [str(args.cxx_bin)] if args.cxx_bin is not None else [
        compiler for name in ('c++', 'g++', 'clang++') if (compiler := shutil.which(name, path=f'{sys.prefix}/bin:/usr/bin:/bin'))]
    errors = []
    for compiler in candidates:
        if not os.access(compiler, os.X_OK):
            errors.append(f'{compiler}: not executable')
            continue
        try:
            result = subprocess.run([compiler, '-std=c++17', '-x', 'c++', '-fsyntax-only', '-'],
                                    input=PROBE, capture_output=True, timeout=30,
                                    env={'PATH': f'{os.path.dirname(compiler)}:/usr/bin:/bin', 'LC_ALL': 'C'})
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f'{compiler}: {exc}')
            continue
        if result.returncode == 0:
            print(f'abess: C++17 syntax and standard headers OK: {compiler} (linking not checked)')
            if args.cxx_bin is not None:
                print('External probe only: host builds get this compiler read-only through OHOS_HOST_CXX_BIN.')
            return 0
        errors.append(f'{compiler}: {result.stderr.decode(errors="replace").strip()[-500:]}')

    for message in errors:
        print(message, file=sys.stderr)
    print('abess: host build unavailable: a preinstalled C++17 compiler and standard headers are required '
          'on the build sandbox PATH. No toolchain was installed.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())

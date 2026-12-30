"""Preview a local recipe, build a native-extension wheel or verify a compatibility recipe."""
import sys

# Preview must not populate bytecode caches, even on the first import.
sys.dont_write_bytecode = True

import argparse
import json
import os
from pathlib import Path
import subprocess
import tarfile
import zipfile

from packaging.utils import canonicalize_name
from packaging.version import Version

# -I removes the script directory. Import only the checked-in builder modules, not the recipe.
BUILDERS = Path(__file__).resolve().parent
ROOT = BUILDERS.parent
sys.path.insert(0, str(BUILDERS))

from core.plan import create_plan
from core.runtime import resolve_runtime
from core.executor import check_support, execute


def recipe_dir(args):
    root = ROOT / 'archives'
    if args.recipe:
        if args.package or args.version:
            raise ValueError('use either a directory or --package and --version')
        path = Path(os.path.abspath(args.recipe))
    else:
        if not args.package or not args.version:
            raise ValueError('provide a version directory or --package and --version')
        name = canonicalize_name(args.package, validate=True)
        version = str(Version(args.version)).replace('!', '_')
        path = root / name[0] / name / version
    if (path.resolve() != path or not path.is_relative_to(root)
            or len(path.relative_to(root).parts) != 3 or not path.is_dir()):
        raise ValueError(f'expected archives/<initial>/<name>/<version>: {path}')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('recipe', nargs='?', type=Path, help='version directory under archives/')
    parser.add_argument('--package', help='distribution name (requires --version)')
    parser.add_argument('--version', help='upstream version')
    parser.add_argument('--out', type=Path, default=ROOT / 'out/work', help='local work and cache root')
    parser.add_argument('--mode', choices=['host', 'cross', 'native'], help='default: cross with --sdk, else host')
    parser.add_argument('--registry', type=Path, help='external runtime registry, otherwise builders/runtimes.json')
    parser.add_argument('--runtime', help='runtime key such as python-3.12')
    parser.add_argument('--sdk', type=Path, help='OHOS SDK native directory')
    parser.add_argument('--headers', type=Path, help='OHOS CPython headers')
    parser.add_argument('--self-sign', action='store_true', help='cross/native: keep a development self-signed copy')
    parser.add_argument('--target-libpython', type=Path,
                        help='cross only: target runtime libpython3.12.so.1.0; strict link mode for extensions')
    parser.add_argument('--plan', action='store_true', help='print the resolved JSON plan, no downloads or build')
    args = parser.parse_args()
    try:
        recipe = recipe_dir(args)
        if args.mode is None and bool(args.sdk) != bool(args.headers):
            raise ValueError('provide both --sdk and --headers for implicit cross mode')
        mode = args.mode or ('cross' if args.sdk else 'host')
        sdk = headers = None
        if mode == 'cross':
            if not args.sdk and not os.getenv('OHOS_NATIVE'):
                raise ValueError('cross requires --sdk or OHOS_NATIVE')
            sdk = (args.sdk or Path(os.environ['OHOS_NATIVE'])).resolve()
            headers = (args.headers or Path(os.getenv('OHOS_PYTHON_HEADERS', ROOT / 'out/headers/python-dev'))).resolve()
        elif args.sdk or args.headers or args.target_libpython:
            raise ValueError('--sdk, --headers and --target-libpython are for cross builds only')
        elif args.self_sign and mode != 'native':
            raise ValueError('--self-sign requires cross or native mode')
        registry = args.registry or BUILDERS / 'runtimes.json'
        if args.registry and not registry.is_file():
            raise ValueError(f'missing runtime registry: {registry}')
        runtime = resolve_runtime(registry, args.runtime, mode, sdk, headers)
        plan = create_plan(recipe, runtime, mode, args.self_sign, args.target_libpython)
        if args.plan:
            check_support(plan)
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return
        execute(recipe, plan, args.out.resolve(), sdk, headers)
    except (ValueError, KeyError, OSError, RuntimeError, tarfile.TarError, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        parser.exit(1, f'build: {exc}\n')


if __name__ == '__main__':
    main()

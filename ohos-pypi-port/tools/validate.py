"""Run the official ohos-ports-spec validator against this repository's archives/."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', default=os.environ.get('SPEC'),
                        help='local ohos-ports-spec root (default: SPEC)')
    parser.add_argument('--repo', type=Path, default=ROOT, help='project root containing archives/')
    parser.add_argument('--strict', action='store_true', help='fail on warnings')
    parser.add_argument('--json', action='store_true', help='request JSON output')
    args = parser.parse_args()

    if not args.spec:
        parser.error('provide --spec or set SPEC to the local ohos-ports-spec root')
    validator = Path(args.spec).resolve() / 'tools/validate'
    if not validator.is_file():
        parser.error(f'official validator not found: {validator}')
    repo = args.repo.resolve()
    archives = repo / 'archives'
    if not archives.is_dir():
        parser.error(f'archives directory not found: {archives}')
    runtimes = repo / 'builders/runtimes.json'

    with tempfile.TemporaryDirectory(prefix='ohos-ports-validate-') as tmp:
        view = Path(tmp).resolve()
        (view / 'packages').symlink_to(archives, target_is_directory=True)
        command = [sys.executable, '-I', validator, '--repo', view]
        if runtimes.is_file():
            command.extend(['--runtimes', runtimes])
        if args.strict:
            command.append('--strict')
        if args.json:
            command.append('--json')
        return subprocess.run(command, cwd=view).returncode


if __name__ == '__main__':
    sys.exit(main())

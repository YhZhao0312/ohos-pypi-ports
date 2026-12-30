"""Recover the pinned CPython 3.12.9 OHOS development headers, never run the legacy script."""
import argparse
import base64
import hashlib
import io
from pathlib import Path
import re
import tarfile
import urllib.request


URL = 'https://gitcode.com/ohos-pc-tpc-python/aiocsv/pull/1.diff'
SHA256 = '24bf379d8d7155c1dfeb7f6ade4518647c8f5755c29543bd7962e96b01546462'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dest', type=Path, help='new output directory')
    args = parser.parse_args()
    with urllib.request.urlopen(URL, timeout=60) as response:
        diff = response.read(8 * 1024 * 1024)
    for data in re.findall(rb"base64\.b64decode\('(H4sI[A-Za-z0-9+/=]+)'", diff):
        archive = base64.b64decode(data, validate=True)
        if hashlib.sha256(archive).hexdigest() == SHA256:
            break
    else:
        raise ValueError('Pinned OHOS Python header archive not found in PR')
    args.dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as tar:
        tar.extractall(args.dest, filter='data')
    print(args.dest / 'python-dev')


if __name__ == '__main__':
    main()

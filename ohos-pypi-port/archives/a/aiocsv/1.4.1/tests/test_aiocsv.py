import asyncio
import io
from importlib.machinery import EXTENSION_SUFFIXES

import aiocsv._parser as native
from aiocsv import AsyncReader


class Stream:
    def __init__(self, text):
        self.buffer = io.StringIO(text)

    async def read(self, size):
        return self.buffer.read(min(size, 3))


async def main():
    assert native.__file__.endswith(tuple(EXTENSION_SUFFIXES))
    rows = [row async for row in AsyncReader(Stream('name,value\r\n"甲,乙","a""b"\r\n'))]
    assert rows == [['name', 'value'], ['甲,乙', 'a"b']], rows


if __name__ == '__main__':
    asyncio.run(main())

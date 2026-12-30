from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.machinery import EXTENSION_SUFFIXES

import orjson
import orjson.orjson as native


@dataclass
class Entry:
    name: str
    timestamp: datetime


def main():
    assert orjson.__version__ == '3.13.0'
    assert native.__file__.endswith(tuple(EXTENSION_SUFFIXES))
    assert orjson.dumps is native.dumps and orjson.loads is native.loads

    entry = Entry('北京', datetime(2026, 10, 7, 12, 30, tzinfo=timezone.utc))
    payload = orjson.dumps({'ok': True, 'entry': entry}, option=orjson.OPT_SORT_KEYS | orjson.OPT_UTC_Z)
    assert payload == '{"entry":{"name":"北京","timestamp":"2026-10-07T12:30:00Z"},"ok":true}'.encode()
    assert orjson.loads(memoryview(payload)) == {
        'ok': True, 'entry': {'name': '北京', 'timestamp': '2026-10-07T12:30:00Z'}
    }
    for invalid in (b'{"x":}', b'"\xff"'):
        try:
            orjson.loads(invalid)
        except orjson.JSONDecodeError:
            continue
        raise AssertionError(f'accepted invalid JSON: {invalid!r}')


if __name__ == '__main__':
    main()

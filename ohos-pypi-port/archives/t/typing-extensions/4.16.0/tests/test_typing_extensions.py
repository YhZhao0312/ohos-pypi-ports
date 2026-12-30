from importlib.metadata import distribution
from io import StringIO
from pathlib import Path

import typing_extensions as te


class Entry(te.TypedDict):
    name: te.ReadOnly[str]
    count: te.NotRequired[int]


@te.runtime_checkable
class Reader(te.Protocol):
    def read(self) -> str: ...


def main():
    dist = distribution('typing-extensions')
    assert dist.version == '4.16.0'
    assert Path(te.__file__).samefile(dist.locate_file('typing_extensions.py'))
    assert Entry.__required_keys__ == {'name'}
    assert Entry.__optional_keys__ == {'count'}
    assert Entry.__readonly_keys__ == {'name'}
    assert te.get_type_hints(Entry) == {'name': str, 'count': int}
    assert te.get_type_hints(Entry, include_extras=True)['name'] == te.ReadOnly[str]

    assert te.get_protocol_members(Reader) == {'read'}
    assert isinstance(StringIO('text'), Reader)
    assert not isinstance('text', Reader)


if __name__ == '__main__':
    main()

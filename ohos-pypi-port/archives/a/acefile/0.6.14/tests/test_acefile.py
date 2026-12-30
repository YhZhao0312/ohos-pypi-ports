import io
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import metadata

import acebitstream
import acefile


if __name__ == '__main__':
    # 上游允许编译失败时退回纯 Python；本配方必须加载原生扩展。
    assert acebitstream.__file__.endswith(tuple(EXTENSION_SUFFIXES))
    assert metadata('acefile')['Description-Content-Type'] == 'text/plain'
    assert acefile.ace_crc32(b'123456789') == 873187033
    assert acefile.ace_crc16(b'123456789') == 50905
    assert not acefile.is_acefile(io.BytesIO(b'not an ACE archive'))

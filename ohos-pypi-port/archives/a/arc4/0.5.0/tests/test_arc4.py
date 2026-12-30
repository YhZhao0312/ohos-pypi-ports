"""Exercise the Usage example in the arc4 0.5.0 README.rst."""
from importlib.machinery import EXTENSION_SUFFIXES

import arc4


def main():
    assert arc4.__file__.endswith(tuple(EXTENSION_SUFFIXES)), arc4.__file__
    plain = b'some plain text to encrypt'
    cipher = arc4.ARC4(b'key').encrypt(plain)
    assert isinstance(cipher, bytes) and len(cipher) == len(plain) and cipher != plain
    # The example starts a fresh stream for decryption.
    assert arc4.ARC4(b'key').decrypt(cipher) == plain


if __name__ == '__main__':
    main()

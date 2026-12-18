"""Notes public keys v1. No database lookups, including for deleted targets."""

import re
from uuid import UUID

from sqids import Sqids


# Pin all encoding inputs. The third-party default blocklist can change.
_codec = Sqids(alphabet='abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789',
               min_length=6, blocklist=[])


class FolderKey:
    regex = r'f-[a-zA-Z0-9]{6,12}'

    def to_url(self, value):
        if type(value) is not int or not 0 < value < 2**63:
            raise ValueError('Invalid folder')
        return 'f-' + _codec.encode([value])

    def to_python(self, value):
        if not isinstance(value, str) or not re.fullmatch(self.regex, value):
            raise ValueError('Invalid folder key')
        numbers = _codec.decode(value[2:])
        if len(numbers) != 1 or self.to_url(numbers[0]) != value:
            raise ValueError('Noncanonical folder key')
        return numbers[0]


# One UUID exceeds the library's integer range. Split it into unsigned
# 46/41/41-bit words, most significant first, in a single Sqids string.
_RADIX = 1 << 41


class _ObjectKey:
    def to_url(self, value):
        if isinstance(value, str):
            value = UUID(value)
        if not isinstance(value, UUID):
            raise ValueError('Expected an internal UUID')
        rest, low = divmod(value.int, _RADIX)
        high, middle = divmod(rest, _RADIX)
        return self.prefix + _codec.encode([high, middle, low])

    def to_python(self, value):
        if not isinstance(value, str) or not re.fullmatch(self.regex, value):
            raise ValueError('Invalid object key')
        words = _codec.decode(value[len(self.prefix):])
        if len(words) != 3:
            raise ValueError('Invalid object key')
        high, middle, low = words
        if high >= 2**46 or middle >= _RADIX or low >= _RADIX:
            raise ValueError('Object key out of range')
        key = UUID(int=(high * _RADIX + middle) * _RADIX + low)
        if self.to_url(key) != value:
            raise ValueError('Noncanonical object key')
        return key


class NoteKey(_ObjectKey):
    prefix = 'n-'
    regex = prefix + r'[a-zA-Z0-9]{6,25}'


class SectionKey(_ObjectKey):
    prefix = 's-'
    regex = prefix + r'[a-zA-Z0-9]{6,25}'


class LabelKey(_ObjectKey):
    prefix = 'l-'
    regex = prefix + r'[a-zA-Z0-9]{6,25}'

"""In-memory index structures, built without Python's ``dict``.

``SortedIndex`` keeps keys in a sorted Python list with a parallel list of
values. Lookups use binary search (O(log n)), inserts and deletes shift the
list (O(n)), and range scans come for free because the keys are already in
lexicographic order.

``FieldMap`` is a tiny insertion-ordered association list used for the
fields of a hash value. Hashes are expected to be small, so a linear scan
is fine.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from typing import Any


class SortedIndex:
    """Map of string keys to values, ordered lexicographically by key."""

    def __init__(self) -> None:
        self._keys: list[str] = []
        self._values: list[Any] = []

    def __len__(self) -> int:
        return len(self._keys)

    def _find(self, key: str) -> int:
        """Return the position of ``key``, or -1 if it is not present."""
        pos = bisect_left(self._keys, key)
        if pos < len(self._keys) and self._keys[pos] == key:
            return pos
        return -1

    def get(self, key: str) -> Any | None:
        """Return the value stored for ``key``, or ``None``."""
        pos = self._find(key)
        return self._values[pos] if pos >= 0 else None

    def contains(self, key: str) -> bool:
        return self._find(key) >= 0

    def put(self, key: str, value: Any) -> None:
        """Insert or replace ``key``. The latest write always wins."""
        pos = bisect_left(self._keys, key)
        if pos < len(self._keys) and self._keys[pos] == key:
            self._values[pos] = value
        else:
            self._keys.insert(pos, key)
            self._values.insert(pos, value)

    def remove(self, key: str) -> bool:
        """Delete ``key``. Return True if it existed."""
        pos = self._find(key)
        if pos < 0:
            return False
        del self._keys[pos]
        del self._values[pos]
        return True

    def clear(self) -> None:
        self._keys = []
        self._values = []

    def keys_between(self, start: str | None, end: str | None) -> list[str]:
        """Return keys with ``start <= key <= end``; ``None`` means unbounded."""
        lo = 0 if start is None else bisect_left(self._keys, start)
        hi = len(self._keys) if end is None else bisect_right(self._keys, end)
        return self._keys[lo:hi]

    def items(self) -> Iterator[tuple[str, Any]]:
        """Yield (key, value) pairs in key order."""
        return iter(list(zip(self._keys, self._values)))


class FieldMap:
    """Insertion-ordered field -> value association list for hash values."""

    def __init__(self) -> None:
        self._fields: list[str] = []
        self._values: list[str] = []

    def __len__(self) -> int:
        return len(self._fields)

    def get(self, field: str) -> str | None:
        for i, name in enumerate(self._fields):
            if name == field:
                return self._values[i]
        return None

    def set(self, field: str, value: str) -> bool:
        """Set ``field``. Return True if the field is new."""
        for i, name in enumerate(self._fields):
            if name == field:
                self._values[i] = value
                return False
        self._fields.append(field)
        self._values.append(value)
        return True

    def items(self) -> list[tuple[str, str]]:
        return list(zip(self._fields, self._values))

    def copy(self) -> FieldMap:
        clone = FieldMap()
        clone._fields = list(self._fields)
        clone._values = list(self._values)
        return clone

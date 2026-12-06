"""The in-memory data model and the rules for changing it.

Every change to the data goes through ``KeyValueStore.apply(record)``. A
record is the same list that is written to the log, so applying a record
live and replaying it from disk on startup run exactly the same code.

Values come in three types: strings, hashes (``FieldMap``) and lists. A key
may carry an absolute expiry time. Expired keys are removed lazily, the
next time they are looked at, and that removal is reported through
``on_expire`` so it can be written to the log as well.
"""

from __future__ import annotations

import time
from typing import Callable

from .index import FieldMap, SortedIndex

STRING = "string"
HASH = "hash"
LIST = "list"


class StoreError(Exception):
    """A command was rejected; the message is shown to the user."""


class WrongTypeError(StoreError):
    def __init__(self) -> None:
        super().__init__("WRONGTYPE Operation against a key holding the wrong kind of value")


class Entry:
    """A stored value plus its type and optional expiry (Unix seconds)."""

    __slots__ = ("kind", "value", "expires_at")

    def __init__(self, kind: str, value: object, expires_at: float | None = None) -> None:
        self.kind = kind
        self.value = value
        self.expires_at = expires_at

    def copy(self) -> Entry:
        value = self.value
        if self.kind == HASH:
            value = value.copy()  # type: ignore[attr-defined]
        elif self.kind == LIST:
            value = list(value)  # type: ignore[call-overload]
        return Entry(self.kind, value, self.expires_at)


class KeyValueStore:
    """All keys and values, plus the operations that read and change them."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.index = SortedIndex()
        self.clock = clock
        # Lazy expiry is switched off while replaying the log, so records are
        # re-applied against the same state they originally saw.
        self.expiry_enabled = True
        self.on_expire: Callable[[str], None] | None = None

    # ------------------------------------------------------------------ lookup

    def _is_expired(self, entry: Entry) -> bool:
        return (
            self.expiry_enabled
            and entry.expires_at is not None
            and entry.expires_at <= self.clock()
        )

    def lookup(self, key: str) -> Entry | None:
        """Return the live entry for ``key``, expiring it first if it is due."""
        entry = self.index.get(key)
        if entry is None:
            return None
        if self._is_expired(entry):
            self.index.remove(key)
            if self.on_expire is not None:
                self.on_expire(key)
            return None
        return entry

    def _typed(self, key: str, kind: str) -> Entry | None:
        """Look up ``key`` and make sure it holds a ``kind`` value."""
        entry = self.lookup(key)
        if entry is not None and entry.kind != kind:
            raise WrongTypeError()
        return entry

    def purge_expired(self) -> None:
        """Remove every expired key (used once replay has finished)."""
        for key, _ in self.index.items():
            self.lookup(key)

    # ------------------------------------------------------------------- reads

    def get(self, key: str) -> str | None:
        entry = self._typed(key, STRING)
        return None if entry is None else entry.value  # type: ignore[return-value]

    def exists(self, key: str) -> bool:
        return self.lookup(key) is not None

    def ttl(self, key: str) -> int:
        """Seconds left to live: -2 if the key is missing, -1 if it never expires."""
        entry = self.lookup(key)
        if entry is None:
            return -2
        if entry.expires_at is None:
            return -1
        remaining = entry.expires_at - self.clock()
        return max(0, int(remaining + 0.999))  # round partial seconds up

    def keys_in_range(self, start: str | None, end: str | None) -> list[str]:
        return [k for k in self.index.keys_between(start, end) if self.lookup(k) is not None]

    def hget(self, key: str, field: str) -> str | None:
        entry = self._typed(key, HASH)
        return None if entry is None else entry.value.get(field)  # type: ignore[attr-defined]

    def hgetall(self, key: str) -> list[tuple[str, str]]:
        entry = self._typed(key, HASH)
        return [] if entry is None else entry.value.items()  # type: ignore[attr-defined]

    def lrange(self, key: str, start: int, stop: int) -> list[str]:
        """Return list elements ``start..stop`` inclusive; negatives count from the end."""
        entry = self._typed(key, LIST)
        if entry is None:
            return []
        items: list[str] = entry.value  # type: ignore[assignment]
        length = len(items)
        if start < 0:
            start = max(0, length + start)
        if stop < 0:
            stop = length + stop
        stop = min(stop, length - 1)
        if start > stop:
            return []
        return items[start : stop + 1]

    # ----------------------------------------------------------------- writes

    def apply(self, record: list) -> object:
        """Apply one log record to the in-memory state and return its result.

        Raises ``StoreError`` *before* changing anything if the record cannot
        be applied, so a failed command never leaves partial changes behind.
        """
        op = record[0]
        args = record[1:]
        handler = getattr(self, "_apply_" + str(op).lower(), None)
        if handler is None:
            raise StoreError(f"ERR unknown log record '{op}'")
        return handler(*args)

    def _apply_set(self, key: str, value: str) -> None:
        # A plain SET replaces any existing value and clears its expiry.
        self.index.put(key, Entry(STRING, value))

    def _apply_mset(self, *pairs: str) -> None:
        for i in range(0, len(pairs), 2):
            self._apply_set(pairs[i], pairs[i + 1])

    def _apply_del(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.lookup(key) is not None:
                self.index.remove(key)
                removed += 1
        return removed

    def _apply_expireat(self, key: str, when: float) -> int:
        entry = self.lookup(key)
        if entry is None:
            return 0
        entry.expires_at = when
        if self._is_expired(entry):
            self.lookup(key)  # already due: remove it right away
        return 1

    def _apply_incrby(self, key: str, delta: int) -> int:
        entry = self._typed(key, STRING)
        current = 0
        if entry is not None:
            try:
                current = int(entry.value)  # type: ignore[call-overload]
            except ValueError:
                raise StoreError("ERR value is not an integer or out of range") from None
        result = current + int(delta)
        if entry is None:
            self.index.put(key, Entry(STRING, str(result)))
        else:
            entry.value = str(result)  # keep any existing expiry, like Redis
        return result

    def _apply_hset(self, key: str, *pairs: str) -> int:
        entry = self._typed(key, HASH)
        if entry is None:
            entry = Entry(HASH, FieldMap())
            self.index.put(key, entry)
        added = 0
        for i in range(0, len(pairs), 2):
            if entry.value.set(pairs[i], pairs[i + 1]):  # type: ignore[attr-defined]
                added += 1
        return added

    def _push(self, key: str, values: tuple[str, ...], left: bool) -> int:
        entry = self._typed(key, LIST)
        if entry is None:
            entry = Entry(LIST, [])
            self.index.put(key, entry)
        items: list[str] = entry.value  # type: ignore[assignment]
        for value in values:
            if left:
                items.insert(0, value)
            else:
                items.append(value)
        return len(items)

    def _apply_lpush(self, key: str, *values: str) -> int:
        return self._push(key, values, left=True)

    def _apply_rpush(self, key: str, *values: str) -> int:
        return self._push(key, values, left=False)

    def _pop(self, key: str, left: bool) -> str | None:
        entry = self._typed(key, LIST)
        if entry is None:
            return None
        items: list[str] = entry.value  # type: ignore[assignment]
        value = items.pop(0) if left else items.pop()
        if not items:
            self.index.remove(key)  # empty lists disappear, like Redis
        return value

    def _apply_lpop(self, key: str) -> str | None:
        return self._pop(key, left=True)

    def _apply_rpop(self, key: str) -> str | None:
        return self._pop(key, left=False)

    def _apply_flushdb(self) -> None:
        self.index.clear()

    def _apply_txn(self, *records: list) -> None:
        """A committed transaction: every record inside it, in order."""
        for record in records:
            self.apply(record)

    # ----------------------------------------------------------- transactions

    def snapshot(self) -> SortedIndex:
        """Return a deep copy of the index so a transaction can be rolled back."""
        clone = SortedIndex()
        for key, entry in self.index.items():
            clone.put(key, entry.copy())
        return clone

    def restore(self, snapshot: SortedIndex) -> None:
        self.index = snapshot

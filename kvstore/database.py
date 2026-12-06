"""Ties the in-memory store to the on-disk log and handles transactions."""

from __future__ import annotations

import time
from typing import Callable

from .index import SortedIndex
from .storage import AppendOnlyLog
from .store import KeyValueStore, StoreError

DEFAULT_PATH = "data.db"


class TransactionError(StoreError):
    """BEGIN/COMMIT/ABORT used in the wrong order."""


class Database:
    """A persistent key-value database backed by an append-only log.

    Writes outside a transaction are applied in memory and appended to the
    log before the call returns. Inside a transaction (``begin``), writes are
    applied in memory so later reads see them, but their log records are
    held back. ``commit`` writes them all as a single log line, so after a
    crash a transaction is either fully on disk or not there at all.
    ``abort`` puts the in-memory state back to how it was at ``begin``.
    """

    def __init__(self, path: str = DEFAULT_PATH, clock: Callable[[], float] = time.time) -> None:
        self.log = AppendOnlyLog(path)
        self.store = KeyValueStore(clock=clock)
        self._pending: list[list] | None = None
        self._snapshot: SortedIndex | None = None
        self._load()

    def _load(self) -> None:
        """Rebuild the in-memory index by replaying the log."""
        self.store.expiry_enabled = False
        for record in self.log.replay():
            try:
                self.store.apply(record)
            except (StoreError, TypeError, ValueError):
                # A record that cannot be applied is skipped rather than
                # stopping startup; it never changed state when first run.
                continue
        self.store.expiry_enabled = True
        # Expiries that came due while the program was stopped are removed
        # now, and logged like any other expiry.
        self.store.on_expire = self._record_expiry
        self.store.purge_expired()

    def _record_expiry(self, key: str) -> None:
        # Write expiries straight to the log, even inside a transaction: the
        # key really is gone, and later records may depend on that.
        self.log.append(["DEL", key])

    @property
    def in_transaction(self) -> bool:
        return self._pending is not None

    def write(self, record: list) -> object:
        """Apply a change, then persist it (or hold it until COMMIT)."""
        result = self.store.apply(record)
        if self._pending is not None:
            self._pending.append(record)
        else:
            self.log.append(record)
        return result

    def begin(self) -> None:
        if self._pending is not None:
            raise TransactionError("ERR transaction already in progress")
        self._snapshot = self.store.snapshot()
        self._pending = []

    def commit(self) -> None:
        if self._pending is None:
            raise TransactionError("ERR COMMIT without BEGIN")
        if self._pending:
            self.log.append(["TXN", *self._pending])
        self._pending = None
        self._snapshot = None

    def abort(self) -> None:
        if self._pending is None or self._snapshot is None:
            raise TransactionError("ERR ABORT without BEGIN")
        self.store.restore(self._snapshot)
        self._pending = None
        self._snapshot = None

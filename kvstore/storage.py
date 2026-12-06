"""Append-only log file used for persistence.

Each mutation is written as one line of JSON (a list such as
``["SET", "key", "value"]``) and flushed to disk with ``fsync`` before the
command returns. JSON keeps values with spaces, quotes or newlines safe.

On startup the log is replayed from the top to rebuild the in-memory index.
If the program crashed mid-write the last line may be incomplete; that
partial line is ignored and trimmed so later appends start on a clean line.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator

Record = list


class AppendOnlyLog:
    """A newline-delimited JSON log that only ever grows."""

    def __init__(self, path: str) -> None:
        self.path = path

    def append(self, record: Record) -> None:
        """Durably append one record to the end of the log."""
        line = json.dumps(record, separators=(",", ":")) + "\n"
        # Opening per write keeps things simple and means the file is
        # recreated if something removes it while the program is running.
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def replay(self) -> Iterator[Record]:
        """Yield every complete, valid record in the order it was written."""
        if not os.path.exists(self.path):
            return

        good_bytes = 0
        with open(self.path, "rb") as handle:
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # torn write at the tail: stop here
                try:
                    record = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    break  # corrupt record: nothing after it can be trusted
                good_bytes += len(raw)
                if isinstance(record, list) and record:
                    yield record

        # Drop any damaged tail so the next append starts on a fresh line.
        if os.path.getsize(self.path) != good_bytes:
            with open(self.path, "r+b") as handle:
                handle.truncate(good_bytes)

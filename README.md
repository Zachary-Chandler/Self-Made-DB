# Self-Made-DB

A simple persistent key-value store written in Python (standard library only).
Commands arrive on STDIN, replies go to STDOUT, and every write is appended to
`data.db` and flushed to disk before the reply is printed.

## Running

```bash
python3 main.py
```

Requires Python 3.9 or newer. There are no third-party dependencies. When you run
it at a terminal it shows a `> ` prompt. When input is piped in, no prompt is
printed, so automated testers get clean output.

```text
> SET greeting "hello world"
OK
> GET greeting
hello world
> GET missing

> EXIT
```

### Gradebot

```bash
gradebot project1 --dir /path/to/Self-Made-DB --run "python3 main.py"
```

## Commands

| Command | Reply |
| --- | --- |
| `SET <key> <value>` | `OK` |
| `GET <key>` | the value, or an empty line if missing |
| `DEL <key> [key ...]` | number of keys removed |
| `EXISTS <key> [key ...]` | number of keys that exist |
| `MSET <k1> <v1> [k2 v2 ...]` | `OK` |
| `MGET <k1> [k2 ...]` | one line per key (empty if missing) |
| `EXPIRE <key> <seconds>` | `1` if set, `0` if the key is missing |
| `TTL <key>` | seconds left, `-1` = no expiry, `-2` = missing/expired |
| `RANGE <start> <end>` | keys with `start <= key <= end`, one per line, then `END`; `""` leaves that end open |
| `BEGIN` / `COMMIT` / `ABORT` | `OK` |
| `HSET <hash> <field> <value> [field value ...]` | number of new fields |
| `HGET <hash> <field>` | the value, or an empty line |
| `HGETALL <hash>` | field and value on alternating lines |
| `LPUSH` / `RPUSH <key> <value> [value ...]` | new list length |
| `LPOP` / `RPOP <key>` | the removed element, or an empty line |
| `LRANGE <key> <start> <stop>` | elements, one per line (negative indexes count from the end) |
| `INCR` / `DECR <key>` | the new value (missing keys start at 0) |
| `FLUSHDB` | `OK` |
| `EXIT` | closes the program |

Command names are case-insensitive. Wrap a value in quotes to include spaces:
`SET k "two words"`. Errors are printed as a line starting with `ERR`, or
`WRONGTYPE` when a command is used on the wrong type of value.

## Design

```text
main.py            entry point
kvstore/
  cli.py           read-eval-print loop over STDIN/STDOUT
  tokenizer.py     splits a line into tokens (supports quotes and "")
  commands.py      one cmd_<name> method per command; formats replies
  database.py      connects the store to the log; transactions
  store.py         data model: strings, hashes, lists, expiry
  index.py         SortedIndex and FieldMap (no dict used for data)
  storage.py       append-only log: write + fsync, replay on startup
tests/
  test_units.py    unit tests for each layer
  test_blackbox.py runs main.py as a subprocess and kills/restarts it
```

**Index.** `SortedIndex` keeps the keys in a sorted list with a parallel list
of values. Binary search makes lookups O(log n), the latest `SET` replaces the
old value in place (last write wins), and `RANGE` is a slice between two
binary-search positions. Hash fields use `FieldMap`, a small association list.
Neither uses Python's `dict`.

**Persistence.** Each change is stored as one JSON line, for example
`["SET","k","v"]`. The line is appended to `data.db` and `fsync`ed before the
command replies. On startup the log is replayed from the beginning to rebuild
the index. If the last line was only half-written during a crash, it is
ignored and trimmed. Replay and live commands use the same `apply()` code, so
they always produce the same result.

**Expiry.** `EXPIRE` is saved as an absolute time (`EXPIREAT`), so a TTL keeps
counting down while the program is stopped. Expired keys are removed lazily,
the next time they are read, and that removal is also written to the log. This
stops an expired key from coming back on replay.

**Transactions.** `BEGIN` takes a snapshot. Writes inside the transaction are
applied in memory, so later reads see them, but they are held back from the
log. `COMMIT` writes them all as one `["TXN", ...]` line, so a crash leaves the
whole transaction on disk or none of it. `ABORT` restores the snapshot.

## Development

```bash
python3 -m unittest discover -s tests -t . -v   # tests
ruff check . && ruff format --check .           # lint + formatting
```

GitHub Actions (`.github/workflows/ci.yml`) runs both on every push.

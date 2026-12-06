"""Turn command lines into database calls and format the replies.

Each ``cmd_<name>`` method handles one command. It receives the arguments
(everything after the command name) and returns the lines to print.

Reply conventions (one reply per command, so a piped client always gets
an answer):

* writes print ``OK`` or an integer;
* a missing value prints an empty line;
* multi-value replies print one value per line; ``RANGE`` ends with ``END``;
* errors print a line starting with ``ERR`` (or ``WRONGTYPE``).
"""

from __future__ import annotations

from .database import Database
from .store import StoreError
from .tokenizer import TokenizeError, tokenize

OK = "OK"
NIL = ""  # what a missing value looks like on the wire
RANGE_END = "END"


class ExitRequested(Exception):  # noqa: N818 - a control-flow signal, not an error
    """Raised by EXIT to stop the read loop."""


class CommandError(StoreError):
    """Bad usage of a command (wrong arguments, bad number, ...)."""


def _arity(
    args: list[str], name: str, exact: int | None = None, minimum: int | None = None
) -> None:
    if (exact is not None and len(args) != exact) or (minimum is not None and len(args) < minimum):
        raise CommandError(f"ERR wrong number of arguments for '{name}'")


def _pairs(args: list[str], name: str) -> None:
    """Require a non-empty, even number of arguments (key/value pairs)."""
    if not args or len(args) % 2:
        raise CommandError(f"ERR wrong number of arguments for '{name}'")


def _integer(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise CommandError("ERR value is not an integer or out of range") from None


class CommandProcessor:
    """Parses and runs commands against a ``Database``."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def handle(self, line: str) -> list[str]:
        """Run one command line and return the reply lines.

        Raises ``ExitRequested`` when the command is EXIT.
        """
        try:
            tokens = tokenize(line)
        except TokenizeError as exc:
            return [f"ERR {exc}"]
        if not tokens:
            return []

        name, args = tokens[0].upper(), tokens[1:]
        handler = getattr(self, "cmd_" + name.lower(), None)
        if handler is None:
            return [f"ERR unknown command '{tokens[0]}'"]
        try:
            return handler(args)
        except StoreError as exc:
            return [str(exc)]

    # ----------------------------------------------------------------- basics

    def cmd_set(self, args: list[str]) -> list[str]:
        _arity(args, "SET", exact=2)
        self.db.write(["SET", args[0], args[1]])
        return [OK]

    def cmd_get(self, args: list[str]) -> list[str]:
        _arity(args, "GET", exact=1)
        value = self.db.store.get(args[0])
        return [NIL if value is None else value]

    def cmd_exit(self, args: list[str]) -> list[str]:
        raise ExitRequested()

    cmd_quit = cmd_exit

    # ------------------------------------------------------- delete / exists

    def cmd_del(self, args: list[str]) -> list[str]:
        _arity(args, "DEL", minimum=1)
        # Only log keys that are actually there, so the log stays small.
        present = [k for k in args if self.db.store.exists(k)]
        if not present:
            return ["0"]
        return [str(self.db.write(["DEL", *present]))]

    def cmd_exists(self, args: list[str]) -> list[str]:
        _arity(args, "EXISTS", minimum=1)
        return [str(sum(1 for k in args if self.db.store.exists(k)))]

    # ------------------------------------------------------------ multi-ops

    def cmd_mset(self, args: list[str]) -> list[str]:
        _pairs(args, "MSET")
        self.db.write(["MSET", *args])
        return [OK]

    def cmd_mget(self, args: list[str]) -> list[str]:
        _arity(args, "MGET", minimum=1)
        replies = []
        for key in args:
            try:
                value = self.db.store.get(key)
            except StoreError:
                value = None  # MGET treats non-string keys as missing
            replies.append(NIL if value is None else value)
        return replies

    # ------------------------------------------------------------ expiration

    def cmd_expire(self, args: list[str]) -> list[str]:
        _arity(args, "EXPIRE", exact=2)
        seconds = _integer(args[1])
        if not self.db.store.exists(args[0]):
            return ["0"]
        when = self.db.store.clock() + seconds
        return [str(self.db.write(["EXPIREAT", args[0], when]))]

    def cmd_ttl(self, args: list[str]) -> list[str]:
        _arity(args, "TTL", exact=1)
        return [str(self.db.store.ttl(args[0]))]

    # ---------------------------------------------------------------- range

    def cmd_range(self, args: list[str]) -> list[str]:
        """RANGE <start> <end>: keys with start <= key <= end. "" = open end."""
        _arity(args, "RANGE", exact=2)
        start = args[0] or None
        end = args[1] or None
        return [*self.db.store.keys_in_range(start, end), RANGE_END]

    # --------------------------------------------------------- transactions

    def cmd_begin(self, args: list[str]) -> list[str]:
        _arity(args, "BEGIN", exact=0)
        self.db.begin()
        return [OK]

    def cmd_commit(self, args: list[str]) -> list[str]:
        _arity(args, "COMMIT", exact=0)
        self.db.commit()
        return [OK]

    def cmd_abort(self, args: list[str]) -> list[str]:
        _arity(args, "ABORT", exact=0)
        self.db.abort()
        return [OK]

    # ---------------------------------------------------------------- hashes

    def cmd_hset(self, args: list[str]) -> list[str]:
        _arity(args, "HSET", minimum=3)
        _pairs(args[1:], "HSET")
        return [str(self.db.write(["HSET", *args]))]

    def cmd_hget(self, args: list[str]) -> list[str]:
        _arity(args, "HGET", exact=2)
        value = self.db.store.hget(args[0], args[1])
        return [NIL if value is None else value]

    def cmd_hgetall(self, args: list[str]) -> list[str]:
        """Print field and value on alternating lines, like redis-cli."""
        _arity(args, "HGETALL", exact=1)
        lines: list[str] = []
        for field, value in self.db.store.hgetall(args[0]):
            lines.extend((field, value))
        return lines or [NIL]

    # ----------------------------------------------------------------- lists

    def cmd_lpush(self, args: list[str]) -> list[str]:
        _arity(args, "LPUSH", minimum=2)
        return [str(self.db.write(["LPUSH", *args]))]

    def cmd_rpush(self, args: list[str]) -> list[str]:
        _arity(args, "RPUSH", minimum=2)
        return [str(self.db.write(["RPUSH", *args]))]

    def _pop(self, args: list[str], name: str) -> list[str]:
        _arity(args, name, exact=1)
        if not self.db.store.exists(args[0]):
            return [NIL]
        value = self.db.write([name, args[0]])
        return [NIL if value is None else str(value)]

    def cmd_lpop(self, args: list[str]) -> list[str]:
        return self._pop(args, "LPOP")

    def cmd_rpop(self, args: list[str]) -> list[str]:
        return self._pop(args, "RPOP")

    def cmd_lrange(self, args: list[str]) -> list[str]:
        _arity(args, "LRANGE", exact=3)
        items = self.db.store.lrange(args[0], _integer(args[1]), _integer(args[2]))
        return items or [NIL]

    # -------------------------------------------------------------- counters

    def cmd_incr(self, args: list[str]) -> list[str]:
        _arity(args, "INCR", exact=1)
        return [str(self.db.write(["INCRBY", args[0], 1]))]

    def cmd_decr(self, args: list[str]) -> list[str]:
        _arity(args, "DECR", exact=1)
        return [str(self.db.write(["INCRBY", args[0], -1]))]

    # ------------------------------------------------------------ management

    def cmd_flushdb(self, args: list[str]) -> list[str]:
        _arity(args, "FLUSHDB", exact=0)
        self.db.write(["FLUSHDB"])
        return [OK]

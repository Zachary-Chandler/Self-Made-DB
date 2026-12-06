"""Unit tests for the tokenizer, index, log and database layers."""

from __future__ import annotations

import os
import tempfile
import unittest

from kvstore.commands import CommandProcessor, ExitRequested
from kvstore.database import Database
from kvstore.index import FieldMap, SortedIndex
from kvstore.storage import AppendOnlyLog
from kvstore.tokenizer import TokenizeError, tokenize


class FakeClock:
    """A clock the tests can move forward by hand."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class TokenizerTests(unittest.TestCase):
    def test_plain_words(self) -> None:
        self.assertEqual(tokenize("SET  key   value "), ["SET", "key", "value"])

    def test_quotes_and_empty_tokens(self) -> None:
        self.assertEqual(tokenize('RANGE "" c'), ["RANGE", "", "c"])
        self.assertEqual(tokenize("SET k 'a b'"), ["SET", "k", "a b"])
        self.assertEqual(tokenize(r'SET k "say \"hi\""'), ["SET", "k", 'say "hi"'])

    def test_unbalanced_quote(self) -> None:
        with self.assertRaises(TokenizeError):
            tokenize('SET k "oops')


class SortedIndexTests(unittest.TestCase):
    def test_last_write_wins_and_order(self) -> None:
        index = SortedIndex()
        for key, value in [("b", 1), ("a", 2), ("c", 3), ("b", 4)]:
            index.put(key, value)
        self.assertEqual(index.get("b"), 4)
        self.assertEqual(len(index), 3)
        self.assertEqual([k for k, _ in index.items()], ["a", "b", "c"])

    def test_remove_and_range(self) -> None:
        index = SortedIndex()
        for key in "abcde":
            index.put(key, key)
        self.assertTrue(index.remove("c"))
        self.assertFalse(index.remove("c"))
        self.assertEqual(index.keys_between("b", "d"), ["b", "d"])
        self.assertEqual(index.keys_between(None, "b"), ["a", "b"])
        self.assertEqual(index.keys_between("d", None), ["d", "e"])

    def test_field_map(self) -> None:
        fields = FieldMap()
        self.assertTrue(fields.set("x", "1"))
        self.assertFalse(fields.set("x", "2"))
        self.assertEqual(fields.get("x"), "2")
        self.assertIsNone(fields.get("missing"))


class LogTests(unittest.TestCase):
    def test_torn_tail_is_ignored_and_trimmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "data.db")
            log = AppendOnlyLog(path)
            log.append(["SET", "a", "1"])
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('["SET","b"')  # simulated crash mid-write
            self.assertEqual(list(log.replay()), [["SET", "a", "1"]])
            log.append(["SET", "c", "3"])
            self.assertEqual(list(log.replay()), [["SET", "a", "1"], ["SET", "c", "3"]])


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "data.db")
        self.clock = FakeClock()
        self.cli = self.open()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def open(self) -> CommandProcessor:
        """(Re)open the database, as if the program had restarted."""
        return CommandProcessor(Database(self.path, clock=self.clock))

    def run_cmd(self, line: str, cli: CommandProcessor | None = None) -> list[str]:
        return (cli or self.cli).handle(line)

    def test_set_get_overwrite_and_missing(self) -> None:
        self.assertEqual(self.run_cmd("SET k v1"), ["OK"])
        self.assertEqual(self.run_cmd("SET k v2"), ["OK"])
        self.assertEqual(self.run_cmd("GET k"), ["v2"])
        self.assertEqual(self.run_cmd("GET nope"), [""])

    def test_persistence_across_restart(self) -> None:
        self.run_cmd("SET k v")
        self.run_cmd("HSET h f x")
        self.run_cmd("RPUSH l 1 2 3")
        self.run_cmd("INCR n")
        restarted = self.open()
        self.assertEqual(self.run_cmd("GET k", restarted), ["v"])
        self.assertEqual(self.run_cmd("HGET h f", restarted), ["x"])
        self.assertEqual(self.run_cmd("LRANGE l 0 -1", restarted), ["1", "2", "3"])
        self.assertEqual(self.run_cmd("GET n", restarted), ["1"])

    def test_del_exists(self) -> None:
        self.run_cmd("SET k v")
        self.assertEqual(self.run_cmd("EXISTS k"), ["1"])
        self.assertEqual(self.run_cmd("DEL k"), ["1"])
        self.assertEqual(self.run_cmd("DEL k"), ["0"])
        self.assertEqual(self.run_cmd("EXISTS k"), ["0"])
        self.assertEqual(self.run_cmd("GET k", self.open()), [""])

    def test_mset_mget(self) -> None:
        self.run_cmd("MSET a 1 b 2")
        self.assertEqual(self.run_cmd("MGET b a z"), ["2", "1", ""])
        self.assertTrue(self.run_cmd("MSET a")[0].startswith("ERR"))

    def test_expire_and_ttl(self) -> None:
        self.run_cmd("SET k v")
        self.assertEqual(self.run_cmd("TTL k"), ["-1"])
        self.assertEqual(self.run_cmd("EXPIRE k 10"), ["1"])
        self.assertEqual(self.run_cmd("TTL k"), ["10"])
        self.assertEqual(self.run_cmd("EXPIRE missing 10"), ["0"])
        self.clock.now += 10
        self.assertEqual(self.run_cmd("GET k"), [""])
        self.assertEqual(self.run_cmd("TTL k"), ["-2"])

    def test_expiry_survives_restart_without_resurrecting(self) -> None:
        self.run_cmd("SET k 1")
        self.run_cmd("EXPIRE k 5")
        self.run_cmd("INCR k")
        self.clock.now += 6
        restarted = self.open()
        self.assertEqual(self.run_cmd("GET k", restarted), [""])
        # A new value under the same key must not collide with the old one.
        self.run_cmd("LPUSH k a", restarted)
        self.assertEqual(self.run_cmd("LRANGE k 0 -1", self.open()), ["a"])

    def test_range(self) -> None:
        self.run_cmd("MSET a 1 b 2 c 3 d 4 e 5")
        self.assertEqual(self.run_cmd("RANGE b d"), ["b", "c", "d", "END"])
        self.assertEqual(self.run_cmd('RANGE "" c'), ["a", "b", "c", "END"])
        self.assertEqual(self.run_cmd('RANGE d ""'), ["d", "e", "END"])

    def test_transaction_abort(self) -> None:
        self.run_cmd("SET keep 1")
        self.run_cmd("BEGIN")
        self.run_cmd("SET t v")
        self.run_cmd("DEL keep")
        self.assertEqual(self.run_cmd("GET t"), ["v"])  # read your own writes
        self.assertEqual(self.run_cmd("ABORT"), ["OK"])
        self.assertEqual(self.run_cmd("GET t"), [""])
        self.assertEqual(self.run_cmd("GET keep"), ["1"])
        self.assertEqual(self.run_cmd("GET t", self.open()), [""])

    def test_transaction_commit_persists(self) -> None:
        self.run_cmd("BEGIN")
        self.run_cmd("SET t v")
        self.run_cmd("COMMIT")
        self.assertEqual(self.run_cmd("GET t", self.open()), ["v"])

    def test_uncommitted_transaction_is_lost_on_restart(self) -> None:
        self.run_cmd("BEGIN")
        self.run_cmd("SET t v")
        self.assertEqual(self.run_cmd("GET t", self.open()), [""])

    def test_transaction_misuse(self) -> None:
        self.assertTrue(self.run_cmd("COMMIT")[0].startswith("ERR"))
        self.assertTrue(self.run_cmd("ABORT")[0].startswith("ERR"))
        self.run_cmd("BEGIN")
        self.assertTrue(self.run_cmd("BEGIN")[0].startswith("ERR"))

    def test_hashes(self) -> None:
        self.assertEqual(self.run_cmd("HSET h f1 v1"), ["1"])
        self.assertEqual(self.run_cmd("HSET h f2 v2"), ["1"])
        self.assertEqual(self.run_cmd("HSET h f1 new"), ["0"])
        self.assertEqual(self.run_cmd("HGET h f1"), ["new"])
        self.assertEqual(self.run_cmd("HGET h nope"), [""])
        self.assertEqual(self.run_cmd("HGETALL h"), ["f1", "new", "f2", "v2"])

    def test_lists(self) -> None:
        self.run_cmd("LPUSH l item1")
        self.run_cmd("RPUSH l item2")
        self.run_cmd("LPUSH l item3")
        self.assertEqual(self.run_cmd("LRANGE l 0 -1"), ["item3", "item1", "item2"])
        self.assertEqual(self.run_cmd("LRANGE l 1 1"), ["item1"])
        self.assertEqual(self.run_cmd("LPOP l"), ["item3"])
        self.assertEqual(self.run_cmd("LRANGE l 0 -1", self.open()), ["item1", "item2"])

    def test_counters(self) -> None:
        self.assertEqual(self.run_cmd("INCR c"), ["1"])
        self.assertEqual(self.run_cmd("INCR c"), ["2"])
        self.assertEqual(self.run_cmd("DECR c"), ["1"])
        self.run_cmd("SET s text")
        self.assertTrue(self.run_cmd("INCR s")[0].startswith("ERR"))

    def test_wrong_type(self) -> None:
        self.run_cmd("SET s text")
        self.assertTrue(self.run_cmd("LPUSH s x")[0].startswith("WRONGTYPE"))
        self.assertEqual(self.run_cmd("GET s"), ["text"])

    def test_flushdb(self) -> None:
        self.run_cmd("MSET a 1 b 2")
        self.assertEqual(self.run_cmd("FLUSHDB"), ["OK"])
        self.assertEqual(self.run_cmd("GET a"), [""])
        self.assertEqual(self.run_cmd("GET b", self.open()), [""])

    def test_errors_and_exit(self) -> None:
        self.assertTrue(self.run_cmd("NOPE")[0].startswith("ERR"))
        self.assertTrue(self.run_cmd("GET")[0].startswith("ERR"))
        self.assertEqual(self.run_cmd("   "), [])
        with self.assertRaises(ExitRequested):
            self.run_cmd("EXIT")


if __name__ == "__main__":
    unittest.main()

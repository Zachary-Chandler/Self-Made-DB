"""Black-box tests: drive ``main.py`` over STDIN/STDOUT like Gradebot does.

The program is started as a real subprocess, commands are written one at a
time, and its replies are read back. Restarts use SIGKILL so persistence is
tested against a hard crash, not a clean shutdown.
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Program:
    """A running copy of the database we can talk to line by line."""

    def __init__(self, workdir: str) -> None:
        self.workdir = workdir
        self.proc: subprocess.Popen[str] | None = None
        self.lines: queue.Queue[str] = queue.Queue()

    def start(self) -> None:
        self.lines = queue.Queue()
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "main.py")],
            cwd=self.workdir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        threading.Thread(target=self._pump, args=(self.proc, self.lines), daemon=True).start()

    @staticmethod
    def _pump(proc: subprocess.Popen[str], lines: queue.Queue[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line.rstrip("\n"))

    def do(self, command: str) -> list[str]:
        """Send one command; collect replies until output goes quiet."""
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()
        out = [self.lines.get(timeout=5)]  # wait for the first line
        while True:
            try:
                out.append(self.lines.get(timeout=0.05))
            except queue.Empty:
                return out

    def kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            for pipe in (self.proc.stdin, self.proc.stdout):
                if pipe is not None:
                    pipe.close()
            self.proc = None


class BlackBoxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workdir = tempfile.mkdtemp()
        self.program = Program(self.workdir)
        self.program.start()

    def tearDown(self) -> None:
        self.program.kill()
        shutil.rmtree(self.workdir, ignore_errors=True)

    def restart(self) -> None:
        self.program.kill()
        self.program.start()

    def test_data_file_created_after_set(self) -> None:
        self.assertEqual(self.program.do("SET key1 value1"), ["OK"])
        self.assertTrue(os.path.exists(os.path.join(self.workdir, "data.db")))

    def test_persistence_after_kill(self) -> None:
        self.program.do("SET key1 first")
        self.program.do("SET key1 second")
        self.restart()
        self.assertEqual(self.program.do("GET key1"), ["second"])

    def test_nonexistent_get_prints_empty_line(self) -> None:
        self.assertEqual(self.program.do("GET doesnotexist"), [""])

    def test_ttl_expires_lazily(self) -> None:
        self.program.do("SET k v")
        self.assertEqual(self.program.do("EXPIRE k 1"), ["1"])
        self.assertEqual(self.program.do("GET k"), ["v"])
        time.sleep(1.1)
        self.assertEqual(self.program.do("GET k"), [""])
        self.assertEqual(self.program.do("TTL k"), ["-2"])

    def test_range_after_flush(self) -> None:
        self.program.do("SET zzz 1")
        self.program.do("FLUSHDB")
        self.program.do("MSET a 1 b 2 c 3 d 4 e 5")
        self.assertEqual(self.program.do("RANGE b d"), ["b", "c", "d", "END"])
        self.assertEqual(self.program.do('RANGE "" c'), ["a", "b", "c", "END"])
        self.assertEqual(self.program.do('RANGE d ""'), ["d", "e", "END"])

    def test_commit_survives_kill(self) -> None:
        self.program.do("BEGIN")
        self.program.do("SET t aborted")
        self.program.do("ABORT")
        self.program.do("BEGIN")
        self.program.do("SET c committed")
        self.program.do("COMMIT")
        self.restart()
        self.assertEqual(self.program.do("GET c"), ["committed"])
        self.assertEqual(self.program.do("GET t"), [""])

    def test_lists_hashes_counters(self) -> None:
        self.program.do("LPUSH l item1")
        self.program.do("RPUSH l item2")
        self.program.do("LPUSH l item3")
        self.assertEqual(self.program.do("LRANGE l 0 -1"), ["item3", "item1", "item2"])
        self.assertEqual(self.program.do("LPOP l"), ["item3"])
        self.program.do("HSET h field1 hashval1")
        self.program.do("HSET h field2 hashval2")
        self.assertEqual(self.program.do("HGET h field1"), ["hashval1"])
        self.assertEqual(self.program.do("HGETALL h"), ["field1", "hashval1", "field2", "hashval2"])
        self.assertEqual(self.program.do("INCR n"), ["1"])
        self.assertEqual(self.program.do("DECR n"), ["0"])

    def test_exit_closes_cleanly(self) -> None:
        proc = self.program.proc
        assert proc is not None and proc.stdin is not None
        proc.stdin.write("EXIT\n")
        proc.stdin.flush()
        self.assertEqual(proc.wait(timeout=5), 0)


if __name__ == "__main__":
    unittest.main()

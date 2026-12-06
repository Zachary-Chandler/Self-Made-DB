"""Command-line entry point: read commands on STDIN, write replies to STDOUT."""

from __future__ import annotations

import sys
from typing import TextIO

from .commands import CommandProcessor, ExitRequested
from .database import DEFAULT_PATH, Database

PROMPT = "> "


def run(stdin: TextIO, stdout: TextIO, path: str = DEFAULT_PATH, interactive: bool = False) -> int:
    """Serve commands until EXIT or end of input. Returns the exit status."""
    processor = CommandProcessor(Database(path))

    while True:
        if interactive:
            stdout.write(PROMPT)
            stdout.flush()
        line = stdin.readline()
        if not line:  # end of input
            break
        try:
            replies = processor.handle(line.rstrip("\r\n"))
        except ExitRequested:
            break
        for reply in replies:
            stdout.write(reply + "\n")
        # Flush after every command: when STDOUT is a pipe Python buffers it,
        # and a test harness waiting for our reply would otherwise hang.
        stdout.flush()
    return 0


def main() -> int:
    # Only show a prompt to a human at a terminal, never to a script.
    return run(sys.stdin, sys.stdout, interactive=sys.stdin.isatty())

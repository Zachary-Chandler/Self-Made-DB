"""Split a raw command line into tokens.

Tokens are separated by whitespace. A token may be wrapped in double or
single quotes so it can contain spaces or be empty (``RANGE "" c``). Inside
double quotes a backslash escapes the next character.
"""

from __future__ import annotations


class TokenizeError(ValueError):
    """Raised when a command line cannot be tokenized (e.g. unbalanced quotes)."""


def tokenize(line: str) -> list[str]:
    """Return the tokens in ``line``.

    >>> tokenize('SET greeting "hello world"')
    ['SET', 'greeting', 'hello world']
    >>> tokenize('RANGE "" c')
    ['RANGE', '', 'c']
    """
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        # Skip whitespace between tokens.
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break

        if line[i] in ('"', "'"):
            token, i = _read_quoted(line, i)
        else:
            start = i
            while i < n and not line[i].isspace():
                i += 1
            token = line[start:i]
        tokens.append(token)
    return tokens


def _read_quoted(line: str, start: int) -> tuple[str, int]:
    """Read a quoted token beginning at ``start``; return (token, next_index)."""
    quote = line[start]
    chars: list[str] = []
    i = start + 1
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and quote == '"' and i + 1 < n:
            chars.append(line[i + 1])
            i += 2
            continue
        if ch == quote:
            i += 1
            # A closing quote must be followed by whitespace or end of line.
            if i < n and not line[i].isspace():
                raise TokenizeError("closing quote must be followed by a space")
            return "".join(chars), i
        chars.append(ch)
        i += 1
    raise TokenizeError("unbalanced quotes")

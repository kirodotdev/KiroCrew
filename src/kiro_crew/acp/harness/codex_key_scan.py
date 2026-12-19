"""Read the MCP server names a codex ``config.toml`` may define, without parsing it.

codex parses TOML 1.1 (inline tables over several lines, ``\\e`` and ``\\xHH``
escapes); stdlib ``tomllib`` refuses those files, and a name Crew cannot read is a
server it cannot hold (``codex._read_codex_mcp_disable_overrides``). This module
lists every string such a file may use as a key, which over-reaches on purpose.
"""

from __future__ import annotations

import bisect
import contextlib
import re
from collections.abc import Callable
from pathlib import Path

from kiro_crew.atomic_write import read_bytes_with_retry

__all__ = ["read_config_text", "server_transports"]


def read_config_text(
    config_file: Path, on_skip: Callable[[str, Exception], None] | None = None
) -> str | None:
    """The text of one ``config.toml``, or ``None`` when it is missing or unreadable.

    Bytes that are not UTF-8 are decoded with replacement, so a caller that only
    scans for key names still sees every ASCII one. *on_skip* hears ``("unreadable",
    exc)`` or ``("undecodable", exc)``. Blocking file I/O.
    """
    try:
        if not config_file.is_file():
            return None
        data = read_bytes_with_retry(config_file)
    except OSError as exc:
        if on_skip is not None:
            on_skip("unreadable", exc)
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        if on_skip is not None:
            on_skip("undecodable", exc)
        return data.decode("utf-8-sig", errors="replace")


#: A token that may be a TOML key starts after one of these (blanks skipped), and is
#: followed (blanks skipped) by ``=``, ``.`` or ``]``: the only places the grammar
#: puts a key, in TOML 1.0 and 1.1 alike.
_KEY_BEFORE = frozenset("\n\r[.{,")
_KEY_AFTER = re.compile(r"[ \t]*[=.\]]")
_BARE_TOKEN = re.compile(r"[^\s=.\[\]{},\"'#]+")
_BASIC_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", "e": "\x1b"}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}


def _key_starts_here(text: str, start: int) -> bool:
    before = start - 1
    while before >= 0 and text[before] in " \t":
        before -= 1
    return before < 0 or text[before] in _KEY_BEFORE


def _basic_string_at(text: str, start: int) -> tuple[str, int] | None:
    """The one-line basic string opening at ``text[start] == '"'``, decoded with TOML
    1.1's escapes, and the index after its closing quote; ``None`` if none closes."""
    out: list[str] = []
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch in "\r\n":
            return None
        if ch == "\\" and i + 1 < len(text):
            code = text[i + 1]
            width = _HEX_ESCAPES.get(code, 0)
            digits = text[i + 2 : i + 2 + width]
            if (
                width
                and len(digits) == width
                and all(c in "0123456789abcdefABCDEF" for c in digits)
            ):
                with contextlib.suppress(ValueError):
                    out.append(chr(int(digits, 16)))
                i += 2 + width
                continue
            out.append(_BASIC_ESCAPES.get(code, code))
            i += 2
            continue
        out.append(ch)
        i += 1
    return None


def key_candidates(text: str) -> dict[str, int]:
    """Every string a key of *text* may spell, for a file ``tomllib`` cannot read.

    codex parses TOML 1.1 (inline tables over several lines, ``\\e`` and ``\\xHH``
    escapes), which stdlib ``tomllib`` refuses, so a server name of such a file is
    found here without parsing it: each bare token, literal string and basic string
    that stands where the grammar puts a key (:data:`_KEY_BEFORE`, :data:`_KEY_AFTER`).
    It over-reaches -- table names, other keys, and text in comments come out too --
    and that is the point: a name that is not a server only gets a disabled entry.
    Maps each name to the end of its first occurrence as a key. Linear: a key-start
    quote always closes any string opened before it.
    """
    found: dict[str, int] = {}
    for match in _BARE_TOKEN.finditer(text):
        if _key_starts_here(text, match.start()) and _KEY_AFTER.match(text, match.end()):
            found.setdefault(match.group(), match.end())
    for start, ch in enumerate(text):
        if ch not in "'\"" or not _key_starts_here(text, start):
            continue
        if ch == "'":
            end = text.find("'", start + 1)
            line_end = text.find("\n", start + 1)
            if end == -1 or (line_end != -1 and line_end < end):
                continue
            name, after = text[start + 1 : end], end + 1
        else:
            decoded = _basic_string_at(text, start)
            if decoded is None:
                continue
            name, after = decoded
        if _KEY_AFTER.match(text, after):
            found.setdefault(name, after)
    return found


_TRANSPORT_KEY = re.compile(r"(?:^|(?<=[\s{,.]))(command|url)[ \t]*=", re.MULTILINE)


def server_transports(text: str) -> dict[str, str]:
    """Each :func:`key_candidates` name of *text*, with the transport key it looks to use.

    ``"url"`` when the first ``command`` / ``url`` key after the name's first
    occurrence is ``url``, else ``"command"``: codex refuses an entry carrying both,
    so a disable entry must carry the one the server has.

    shortcut: a layout that sets a server's ``url`` before naming it, or behind
    another server's ``command``, gets ``"command"``, and codex then refuses the
    session's config instead of starting the server; parse TOML 1.1 if such files
    show up.
    """
    transports = [(m.start(), m.group(1)) for m in _TRANSPORT_KEY.finditer(text)]
    starts = [position for position, _kind in transports]
    found: dict[str, str] = {}
    for name, end in key_candidates(text).items():
        index = bisect.bisect_left(starts, end)
        found[name] = transports[index][1] if index < len(transports) else "command"
    return found

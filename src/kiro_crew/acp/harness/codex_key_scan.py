"""Read the MCP server names a codex ``config.toml`` may define, without parsing it.

codex parses TOML 1.1 (inline tables over several lines, ``\\e`` and ``\\xHH``
escapes); stdlib ``tomllib`` refuses those files, and a name Crew cannot read is a
server it cannot hold (``codex._read_codex_mcp_disable_overrides``). This module
lists every string such a file may use as a key, which over-reaches on purpose.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from pathlib import Path

from kiro_crew.atomic_write import read_bytes_with_retry

__all__ = ["read_config_text", "server_transports", "top_level_keys"]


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
#: A token that may be a TOML key starts after one of these (blanks skipped), and is
#: followed (blanks skipped) by ``=``, ``.`` or ``]``: the only places the grammar
#: puts a key, in TOML 1.0 and 1.1 alike.
_KEY_BEFORE = frozenset("\n\r[.{,")
_KEY_AFTER = re.compile(r"[ \t]*[=.\]]")
_BARE_TOKEN = re.compile(r"[^\s=.\[\]{},\"'#]+")
_BASIC_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", "e": "\x1b"}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}
_TRANSPORTS = frozenset(("command", "url"))
_ASSIGN_AFTER = re.compile(r"[ \t]*=")
_INLINE_TABLE_AFTER = re.compile(r"[ \t]*=[ \t]*\{")
_DOT_AFTER = re.compile(r"[ \t]*\.[ \t]*")
_HEADER_END_AFTER = re.compile(r"[ \t]*\]")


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


def _string_end(text: str, start: int) -> tuple[int, bool] | None:
    """``(index after it, one-line?)`` for the string opening at ``text[start]``.

    TOML's own lexing: three quotes open a multi-line string, closed by the last three
    quotes of the first run of three to five; a one-line string ends at its quote and
    holds no line break; in a basic (double-quoted) string a backslash takes the next
    character with it. ``None`` when the string does not close that way.
    """
    quote = text[start]
    escapes = quote == '"'
    if text.startswith(quote * 3, start):
        i = start + 3
        while i < len(text):
            if escapes and text[i] == "\\":
                i += 2
                continue
            if text.startswith(quote * 3, i):
                run = 3
                while i + run < len(text) and text[i + run] == quote:
                    run += 1
                return (i + run, False) if run <= 5 else None
            i += 1
        return None
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == quote:
            return i + 1, True
        if ch in "\r\n":
            return None
        i += 2 if escapes and ch == "\\" else 1
    return None


def _masked(text: str) -> tuple[str, list[tuple[int, int]]] | None:
    """*text* with each string's inside and each comment blanked (line breaks kept),
    and the ``(start, end)`` of every one-line string; ``None`` when a string does not
    close as TOML closes it (:func:`_string_end`).

    Outside strings and comments, a valid TOML file holds a quote or ``#`` only where
    one opens (no bare key or value contains either), so this one pass finds the same
    strings and comments codex's own lexer does. A name inside a string value, such as
    a URL host, or inside a comment is then not read as a key.
    """
    out = list(text)
    strings: list[tuple[int, int]] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "#":
            end = text.find("\n", i)
            end = len(text) if end == -1 else end
            out[i:end] = " " * (end - i)
            i = end
        elif ch in "\"'":
            found = _string_end(text, i)
            if found is None:
                return None
            end, one_line = found
            quotes = 1 if one_line else 3
            for j in range(i + quotes, end - quotes):
                if out[j] not in "\r\n":
                    out[j] = " "
            if one_line:
                strings.append((i, end))
            i = end
        else:
            i += 1
    return "".join(out), strings


def _key_occurrences(text: str) -> tuple[str, list[tuple[str, int, int]]] | None:
    """The :func:`_masked` text and ``(name, start, end)`` of every key it may spell,
    in file order; ``None`` when the text does not lex.

    Each bare token, and each one-line string (TOML 1.1 escapes decoded), that stands
    where the grammar puts a key (:data:`_KEY_BEFORE`, :data:`_KEY_AFTER`) outside
    string values and comments. Table names and other tables' keys come out too.
    """
    lexed = _masked(text)
    if lexed is None:
        return None
    masked, strings = lexed
    found: list[tuple[str, int, int]] = []
    for match in _BARE_TOKEN.finditer(masked):
        if _key_starts_here(masked, match.start()) and _KEY_AFTER.match(masked, match.end()):
            found.append((match.group(), match.start(), match.end()))
    for start, end in strings:
        if not _key_starts_here(masked, start) or not _KEY_AFTER.match(masked, end):
            continue
        if text[start] == "'":
            name = text[start + 1 : end - 1]
        else:
            decoded = _basic_string_at(text, start)
            if decoded is None:
                continue
            name = decoded[0]
        found.append((name, start, end))
    found.sort(key=lambda key: key[1])
    return masked, found


def _unmasked_candidates(text: str) -> dict[str, int]:
    """:func:`key_candidates` for a file that does not lex: string values and comments
    are read as keys too, so nothing a key may spell is missed."""
    found: dict[str, int] = {}
    for match in _BARE_TOKEN.finditer(text):
        if _key_starts_here(text, match.start()) and _KEY_AFTER.match(text, match.end()):
            found.setdefault(match.group(), match.end())
    line_end = -2  # the next "\n" after the last quote looked at; -1 when none is left
    for start, ch in enumerate(text):
        if ch not in "'\"" or not _key_starts_here(text, start):
            continue
        if ch == "'":
            end = text.find("'", start + 1)
            if line_end != -1 and line_end <= start:
                # Looked up once per line, so a long line of quotes stays linear.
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


def key_candidates(text: str) -> dict[str, int]:
    """Every string a key of *text* may spell, for a file ``tomllib`` cannot read.

    codex parses TOML 1.1 (inline tables over several lines, ``\\e`` and ``\\xHH``
    escapes), which stdlib ``tomllib`` refuses, so a server name of such a file is
    found here without parsing it (:func:`_key_occurrences`). It over-reaches --
    table names and other keys come out too -- and that is the point: a name that is
    not a server only gets a disabled entry. A name only inside a string value or a
    comment is left out. Maps each name to the end of its first occurrence as a key.
    """
    lexed = _key_occurrences(text)
    if lexed is None:
        return _unmasked_candidates(text)
    found: dict[str, int] = {}
    for name, _start, end in lexed[1]:
        found.setdefault(name, end)
    return found


def _before(masked: str, start: int) -> tuple[str, bool]:
    """The last character before *start* that is no blank or line break (``""`` at the
    text's start), and whether only spaces and tabs stand before *start* on its line."""
    i = start - 1
    while i >= 0 and masked[i] in " \t":
        i -= 1
    line_start = i < 0 or masked[i] in "\r\n"
    while i >= 0 and masked[i] in " \t\r\n":
        i -= 1
    return (masked[i] if i >= 0 else ""), line_start


def _direct_transports(
    masked: str, keys: list[tuple[str, int, int]]
) -> tuple[dict[int, str], dict[int, str], dict[int, int]]:
    """One pass over *masked*: ``(by_brace, by_header, header_of)``.

    *by_brace* maps an inline table's ``{`` index to the first ``command`` / ``url``
    key of that table itself; *by_header* maps a ``[header]``'s ``[`` index to the
    first such key on its own lines, outside inline tables; *header_of* maps the index
    in *keys* of a key written inside a header to that header's ``[`` index. A
    ``[`` at a line start outside any inline table or array opens a header.
    """
    by_brace: dict[int, str] = {}
    by_header: dict[int, str] = {}
    header_of: dict[int, int] = {}
    braces: list[int] = []
    arrays = 0
    header = -1
    header_close = -1
    k = 0
    i = 0
    while i <= len(masked):
        while k < len(keys) and keys[k][1] == i:
            name, start, end = keys[k]
            if start < header_close:
                header_of[k] = header
            elif name in _TRANSPORTS and _ASSIGN_AFTER.match(masked, end):
                before, line_start = _before(masked, start)
                if braces and before and before in "{,":
                    by_brace.setdefault(braces[-1], name)
                elif not braces and not arrays and header >= 0 and line_start:
                    by_header.setdefault(header, name)
            k += 1
        if i == len(masked):
            break
        ch = masked[i]
        if ch == "{":
            braces.append(i)
        elif ch == "}" and braces:
            braces.pop()
        elif ch == "[" and not braces and not arrays and _before(masked, i)[1]:
            line_end = masked.find("\n", i)
            header = i
            header_close = len(masked) if line_end == -1 else line_end
        elif ch == "[" and i >= header_close:
            arrays += 1
        elif ch == "]" and i >= header_close and arrays:
            arrays -= 1
        i += 1
    return by_brace, by_header, header_of


def server_transports(text: str) -> dict[str, str]:
    """Each :func:`key_candidates` name of *text*, with the transport key it uses.

    codex refuses an entry carrying both ``command`` and ``url``, so a disable entry
    must carry the one the server has: the first ``command`` / ``url`` key of the
    table the name itself names (``name.url =``, ``name = { url = ... }``, or the
    lines under a ``[... .name]`` header), never one of a table nested in it, at any
    occurrence of the name. A name with none -- not a server, or one with no
    transport of its own -- gets ``"command"``, which codex accepts beside ``env``.
    A file that does not lex gets ``"command"`` for every name; codex refuses it.
    """
    lexed = _key_occurrences(text)
    if lexed is None:
        return dict.fromkeys(_unmasked_candidates(text), "command")
    masked, keys = lexed
    by_brace, by_header, header_of = _direct_transports(masked, keys)
    own: dict[str, str | None] = {}
    for index, (name, _start, end) in enumerate(keys):
        if own.get(name) is not None:
            continue
        transport: str | None = None
        dot = _DOT_AFTER.match(masked, end)
        inline = _INLINE_TABLE_AFTER.match(masked, end)
        if dot:
            nxt = keys[index + 1] if index + 1 < len(keys) else None
            if (
                nxt is not None
                and nxt[1] == dot.end()
                and nxt[0] in _TRANSPORTS
                and index + 1 not in header_of
                and _ASSIGN_AFTER.match(masked, nxt[2])
            ):
                transport = nxt[0]
        elif inline:
            transport = by_brace.get(inline.end() - 1)
        elif index in header_of and _HEADER_END_AFTER.match(masked, end):
            transport = by_header.get(header_of[index])
        own[name] = transport
    return {name: transport or "command" for name, transport in own.items()}


def top_level_keys(text: str) -> set[str] | None:
    """The top-level keys of a codex ``config.toml``, or ``None`` when they cannot be told.

    ``tomllib`` answers for a file it parses. For one it refuses (TOML 1.1), the
    lexed text answers: each key that starts a line outside any inline table or array
    before the first ``[header]``, and each header's first name. ``None`` when the
    text does not lex or a header names no key, so a caller can fail closed.
    """
    import tomllib

    try:
        return set(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, RecursionError):
        pass
    lexed = _key_occurrences(text)
    if lexed is None:
        return None
    masked, keys = lexed
    starts = {start: name for name, start, _end in keys}
    found: set[str] = set()
    depth = 0
    in_table = False
    i = 0
    while i < len(masked):
        ch = masked[i]
        if ch == "[" and not depth and _before(masked, i)[1]:
            j = i + (2 if masked.startswith("[[", i) else 1)
            while j < len(masked) and masked[j] in " \t":
                j += 1
            if j not in starts:
                return None
            found.add(starts[j])
            in_table = True
            line_end = masked.find("\n", i)
            i = len(masked) if line_end == -1 else line_end
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth = max(depth - 1, 0)
        elif not depth and not in_table and i in starts and _before(masked, i)[1]:
            found.add(starts[i])
        i += 1
    return found

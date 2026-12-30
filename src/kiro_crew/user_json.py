"""Parse JSON from a config file a person may have saved by hand.

MCP configs (``~/.kiro/settings/mcp.json``, Kiro Crew's own ``mcp.json``, a
project's ``.kiro/settings/mcp.json``, ``~/.mcp.json``), the agent specs that
carry ``mcpServers``, Kiro Crew's ``agent.json`` overrides, ``~/.claude.json``
and a project's Claude settings are edited by people, and Windows editors save
UTF-8 "with BOM" by default. That file is valid UTF-8 whose first character is
U+FEFF, which is not content, and ``json.loads`` refuses it ("Unexpected UTF-8
BOM"). Every reader of such a file parses through :func:`loads_user_json` so one
leading mark is dropped the same way everywhere. A reader that hands
``json.loads`` the undecoded bytes needs nothing: its encoding detection already
drops the mark.

Only reading changes. Writers keep emitting ``json.dumps`` text, so a file read
here and written back comes out as plain BOM-free UTF-8.

Importing the parser loads only the standard library.
"""

from __future__ import annotations

import codecs
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The decoded form of the UTF-8 byte-order mark.
_BOM_CHAR = "\ufeff"

#: Wide byte-order marks a Windows editor leaves on a redirected file (PowerShell
#: 5.1's ``>`` and ``Out-File`` default to UTF-16LE with a mark). Longest first: a
#: UTF-32LE mark (FF FE 00 00) begins with the UTF-16LE one, so the UTF-16 check
#: must come after it. This is the one table both the default-backend readers and
#: the kiro-cli settings read (``acp.session_mcp``) consult, so the cause they name
#: the user cannot drift apart.
_WIDE_BOMS = (
    (codecs.BOM_UTF32_LE, "UTF-32"),
    (codecs.BOM_UTF32_BE, "UTF-32"),
    (codecs.BOM_UTF16_LE, "UTF-16"),
    (codecs.BOM_UTF16_BE, "UTF-16"),
)

#: The repair reason for a file that is not UTF-8 text and not UTF-16/UTF-32
#: either (Latin-1, say). Kept here beside :func:`wide_bom_reason` for the same
#: reason as the mark table: the readers and the kiro-cli path say the same thing.
NOT_UTF8_REASON = "it is not UTF-8 text; re-save it as UTF-8"


def wide_bom_reason(raw: bytes) -> str | None:
    """The fixed repair reason when *raw* is UTF-16 or marked UTF-32 text, else ``None``.

    A Windows editor that saves a config as UTF-16/UTF-32 (PowerShell 5.1's ``>``)
    leaves a file the UTF-8 readers cannot decode, so they skip it. The bytes carry
    exactly the cause, so this returns the same actionable reason the kiro-cli path
    uses — words a user can act on — rather than letting the opaque ``'utf-8' codec
    can't decode`` message be the only signal. The reason is fixed text plus a short
    encoding family name, never any content from the file. A file opening with a
    UTF-16/UTF-32 mark is named, and so is UTF-16 saved without one
    (:func:`_unmarked_utf16`).
    """
    family = wide_encoding(raw)
    return None if family is None else f"it is saved as {family}; re-save it as UTF-8"


def wide_encoding(raw: bytes) -> str | None:
    """``"UTF-16"`` or ``"UTF-32"`` when *raw* is the text :func:`wide_bom_reason` names, else ``None``."""
    for bom, family in _WIDE_BOMS:
        if raw.startswith(bom):
            return family
    return "UTF-16" if _unmarked_utf16(raw) else None


def _unmarked_utf16(raw: bytes) -> bool:
    """Whether *raw* opens like UTF-16 text saved without a byte-order mark.

    A config document opens with ASCII characters (``{``, whitespace, ``/``), and
    UTF-16 pairs each with a NUL byte: after it little-endian (``{\\0"\\0``),
    before it big-endian (``\\0{\\0"``). A NUL as the first byte, or right after
    the first character, is not JSON or JSONC, so a file read as UTF-8 never
    opens this way and only an already unreadable file is named.
    """
    nul = [byte == 0 for byte in raw[:4]]
    return nul in ([False, True, False, True], [True, False, True, False])


def wide_text_codec(raw: bytes) -> str | None:
    """The codec to decode *raw* with when it is UTF-16/UTF-32 text, else ``None``.

    Named by its mark, or UTF-16 saved with no mark: text opens with two ASCII
    characters and UTF-16 pairs each with a NUL, after it little-endian
    (``utf-16-le``) and before it big-endian (``utf-16-be``). UTF-8 text holds no NUL
    there. Read as UTF-8, wide text keeps a NUL beside every character, and no
    credential pattern matches it.
    """
    for bom, family in _WIDE_BOMS:
        if raw.startswith(bom):
            return family.lower()
    if _unmarked_utf16(raw):
        return "utf-16-le" if raw[1] == 0 else "utf-16-be"
    return None


def strip_utf8_bom(text: str) -> str:
    """Drop ONE leading UTF-8 byte-order mark from decoded text, if present."""
    return text.removeprefix(_BOM_CHAR)


def loads_user_json(text: str, *, blank_ok: bool = False) -> Any:
    """``json.loads`` that accepts one leading UTF-8 byte-order mark.

    Everything else is plain ``json.loads``: the same exceptions, the same result.

    ``blank_ok=True`` reads an empty file (nothing after the mark, or only JSON
    whitespace) as ``{}``. The readers and writers of an MCP config ask for it: an
    empty one names no server and holds nothing a write could lose, and
    ``acp.session_mcp`` takes it the same way for a chat.
    """
    text = strip_utf8_bom(text)
    if blank_ok and not text.strip(" \t\n\r"):
        return {}
    return json.loads(text)


def strip_json_comments(text: str) -> str:
    """Drop ``//`` and ``/* */`` comments outside string literals.

    String-aware: a ``//`` inside a quoted value (a URL, say) is kept, and so are
    escaped quotes. An unterminated block comment runs to the end of the text.
    """
    output: list[str] = []
    index = 0
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            output.append(char)
            if char == "\\" and index + 1 < len(text):
                index += 1
                output.append(text[index])
            elif char == quote:
                quote = ""
            index += 1
            continue
        if char in ('"', "'"):
            quote = char
            output.append(char)
            index += 1
            continue
        if text[index : index + 2] == "//":
            index += 2
            while index < len(text) and text[index] not in "\r\n":
                index += 1
            continue
        if text[index : index + 2] == "/*":
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        output.append(char)
        index += 1
    return "".join(output)


def _drop_trailing_commas(text: str) -> str:
    """Drop a comma that only whitespace separates from a closing ``}`` or ``]``.

    Runs on comment-free text and skips string literals, so a comma inside a
    value is never touched.
    """
    output: list[str] = []
    index = 0
    in_string = False
    while index < len(text):
        char = text[index]
        if in_string:
            output.append(char)
            if char == "\\" and index + 1 < len(text):
                index += 1
                output.append(text[index])
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
        elif char == ",":
            ahead = index + 1
            while ahead < len(text) and text[ahead] in " \t\r\n":
                ahead += 1
            if ahead < len(text) and text[ahead] in "}]":
                index += 1
                continue
        output.append(char)
        index += 1
    return "".join(output)


def loads_user_jsonc(text: str, *, blank_ok: bool = False) -> Any:
    """:func:`loads_user_json` that also accepts JSONC: comments and trailing commas.

    Kiro's own tools read ``mcp.json`` as JSONC, so a person may comment out a
    server there. Strict JSON is tried first; only when it fails is the text
    parsed again with comments and trailing commas removed. If that fails too,
    the ORIGINAL strict error is raised, so its line numbers match the file.

    For READ paths only. A writer must not parse with this and write the result
    back: the plain JSON it emits would drop every comment. See
    :func:`has_json_comments`.
    """
    try:
        return loads_user_json(text, blank_ok=blank_ok)
    except json.JSONDecodeError as exc:
        try:
            return json.loads(_drop_trailing_commas(strip_json_comments(strip_utf8_bom(text))))
        except json.JSONDecodeError:
            raise exc from None


def jsonc_error_line(exc: json.JSONDecodeError) -> int | None:
    """The line a :func:`loads_user_jsonc` failure is on, or ``None`` when it is not known.

    *exc* is the strict parser's error, and that parser stops at the first comment or
    trailing comma, which is valid here. The line is right only for a text with neither.
    """
    plain = _drop_trailing_commas(strip_json_comments(exc.doc)) == exc.doc
    return exc.lineno if plain else None


def has_json_comments(text: str) -> bool:
    """Whether *text* parses only as JSONC (see :func:`loads_user_jsonc`).

    A writer that would rewrite such a file as plain JSON refuses instead.
    """
    try:
        loads_user_json(text)
        return False
    except json.JSONDecodeError:
        pass
    try:
        loads_user_jsonc(text)
    except json.JSONDecodeError:
        return False
    return True


def loads_mcp_config(text: str, *, jsonc: bool = False, blank_ok: bool = False) -> dict[str, Any]:
    """Parse an MCP config document, refusing a shape its readers cannot index.

    The root must be an object, and ``mcpServers``, when present, must be one
    too. Anything else raises ``json.JSONDecodeError``, so every reader's
    existing "cannot parse" branch handles a wrong shape exactly as it handles
    malformed JSON, instead of crashing on ``.get`` further down.

    Only for a reader whose "cannot parse" branch writes nothing. A reader that
    falls back to an empty document and writes it back parses with
    :func:`loads_user_json`, so a wrong shape fails at the mutation and the
    file survives.

    ``blank_ok=True`` reads an empty file as a document with no servers: for an
    ``mcp.json``, never for an agent spec, where empty means the rest is lost.

    ``jsonc=True`` also accepts comments and trailing commas
    (:func:`loads_user_jsonc`), as Kiro does for these files. Only a read-only
    caller asks for it: a writer that parsed a commented file would rewrite it
    as plain JSON and drop the comments.
    """
    data = (loads_user_jsonc if jsonc else loads_user_json)(text, blank_ok=blank_ok)
    if not isinstance(data, dict):
        raise json.JSONDecodeError("top-level JSON is not an object", text, 0)
    if not isinstance(data.get("mcpServers", {}), dict):
        raise json.JSONDecodeError("mcpServers is not an object", text, 0)
    return data


def load_mcp_servers(path: Path, *, settled: bool = False) -> dict[str, Any]:
    """The ``mcpServers`` map of a hand-edited MCP config, or ``{}``.

    A missing, unreadable or malformed file, a non-object root, and an
    ``mcpServers`` that is not an object all contribute no servers.
    """
    document, _ = read_user_json_object(path, settled=settled)
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict):
        logger.warning("Ignoring %s: mcpServers is not an object", path)
        return {}
    return servers


def load_user_json_object(path: Path) -> dict[str, Any]:
    """Load a hand-edited JSON object, returning ``{}`` on any error or non-dict root.

    The same contract as ``kiro_crew.agent._load_json``, with
    :func:`loads_user_jsonc` as the parser, for callers that read an MCP config.
    """
    return read_user_json_object(path)[0]


def read_user_json_object(path: Path, *, settled: bool = False) -> tuple[dict[str, Any], bool]:
    """:func:`load_user_json_object`'s object, and whether *path* was absent or read.

    The flag is False only for something at *path* that was ignored (unreadable, a
    wide encoding, malformed, a non-object root, a dangling link) or a path it could
    not stat, so a caller can tell a file that declares nothing (``{}``) from one
    that could not say.
    """
    try:
        try:
            mode = path.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return {}, not os.path.lexists(path)
        if not stat.S_ISREG(mode):
            return {}, False
        if path.name == "mcp.json":  # the helpers start without that module
            from kiro_crew.mcp_file_save import read_settled

            raw = read_settled(path, path.read_bytes)
        else:
            raw = path.read_bytes()
        # Give a wide-encoded file the same actionable diagnosis as kiro-cli.
        reason = wide_bom_reason(raw)
        if reason is not None:
            logger.warning("Ignoring %s: %s", path, reason)
            return {}, False
        data = loads_user_jsonc(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        if settled:
            from kiro_crew.mcp_file_save import HalfSaved

            if isinstance(exc, (HalfSaved, BlockingIOError)):
                raise
        logger.warning("Ignoring invalid %s: %s", path, exc)
        return {}, False
    if not isinstance(data, dict):
        logger.warning("Ignoring %s: top-level JSON is not an object", path)
        return {}, False
    return data, True


#: Deepest container nesting an installed settings document may carry. The config
#: readers walk a document recursively (``copy.deepcopy`` in the config cache, the
#: overlay deep-merge), so one nested a few hundred levels deep parses fine and then
#: raises ``RecursionError`` on every later load. Real settings documents nest under
#: ten levels; this bound leaves ample room while staying far below the depth at which
#: those recursive readers exhaust the interpreter's stack.
MAX_DOCUMENT_NESTING = 64


def exceeds_nesting(value: object, limit: int = MAX_DOCUMENT_NESTING) -> bool:
    """Whether *value* nests dicts/lists more than *limit* levels deep.

    Iterative, so measuring a hostile document cannot itself overflow the stack.
    A scalar has depth 0; ``{}`` and ``[]`` have depth 1.
    """
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            children: Any = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        depth += 1
        if depth > limit:
            return True
        stack.extend((child, depth) for child in children)
    return False


def strict_json_equal(a: object, b: object) -> bool:
    """Type-strict equality over two decoded JSON documents: ``1 != True``,
    ``1 != 1.0``.

    Python's ``==`` conflates ``bool`` with ``int`` and ``int`` with ``float``,
    so a plain compare of two decoded documents calls ``true`` and ``1`` the
    same value. A reader that parses the file itself does not, so a caller
    deciding whether two documents are ONE document (an unchanged stored value,
    two spec files claiming one name) must require identical types. Erring
    toward "different" is the safe side for every such caller: an update or a
    conflict instead of a silent skip, a refusal instead of an arbitrary pick.
    Containers are compared member by member, scalars by type then value.

    Iterative, like :func:`exceeds_nesting`: the documents come from files a
    person or a tool wrote, and a recursive walk over one nested a few hundred
    levels deep would raise ``RecursionError`` out of the caller, which is
    neither of the answers a comparison has. An explicit stack makes depth cost
    memory the document already paid for, never interpreter frames.
    """
    stack: list[tuple[object, object]] = [(a, b)]
    while stack:
        x, y = stack.pop()
        if type(x) is not type(y):
            return False
        if isinstance(x, dict):
            assert isinstance(y, dict)
            if x.keys() != y.keys():
                return False
            stack.extend((x[k], y[k]) for k in x)
        elif isinstance(x, list):
            assert isinstance(y, list)
            if len(x) != len(y):
                return False
            stack.extend(zip(x, y))
        elif x != y:
            return False
    return True


def copy_json_document(value: Any) -> Any:
    """A deep copy of a decoded JSON document the caller may mutate freely.

    ``copy.deepcopy`` recurses several frames per nesting level, so a document
    a few hundred levels deep (well inside the size caps the spec readers
    apply) raises ``RecursionError`` out of whoever hands a memoized parse to
    a caller. This walks an explicit stack instead, like :func:`exceeds_nesting`
    and :func:`strict_json_equal`. Containers (``dict``, ``list``) are rebuilt;
    scalars are shared, which is safe because every JSON scalar is immutable.
    """
    if isinstance(value, dict):
        root: Any = {}
    elif isinstance(value, list):
        root = []
    else:
        return value
    stack: list[tuple[Any, Any]] = [(value, root)]
    while stack:
        src, dst = stack.pop()
        if isinstance(src, dict):
            for key, item in src.items():
                if isinstance(item, (dict, list)):
                    child: Any = {} if isinstance(item, dict) else []
                    dst[key] = child
                    stack.append((item, child))
                else:
                    dst[key] = item
        else:
            for item in src:
                if isinstance(item, (dict, list)):
                    child = {} if isinstance(item, dict) else []
                    dst.append(child)
                    stack.append((item, child))
                else:
                    dst.append(item)
    return root


#: The longest text the repeat scan parses, in characters or bytes. Its slowest shape
#: at this size, nothing but small arrays, took about 0.1 s where it was measured.
REPEAT_SCAN_MAX = 256 * 1024
#: How many repeated names one warning lists, and how much of each; the scan stops at one more.
_REPEATS_NAMED = 10
_REPEAT_NAME_CHARS = 80


def repeated_keys(text: str | bytes) -> tuple[str, ...] | None:
    """The dotted names of the object members *text* gives more than once, in file order.

    A JSON object that names a member twice still parses: ``json.loads`` keeps the
    last copy and says nothing, so a section pasted twice into ``config.json`` loads
    as its second copy alone. This names each such member (``hooks``,
    ``agent.approval_mode``, ``agents.a.tags[0].id``) and never a value. A repeat
    inside a copy that itself lost to a later copy is not named: the member that
    holds it is.

    Reads *text* only and parses it a second time, so the document the loader
    builds is never the one inspected here. The cost is one more parse of at most
    :data:`REPEAT_SCAN_MAX` characters, and one walk of its objects when one of
    them repeats a name, which stops at eleven names. A longer text, one that does
    not parse and one nested too deep are not scanned and give ``None``.
    """
    if len(text) > REPEAT_SCAN_MAX:
        return None
    # Each object that repeats a name, kept alive so its ``id`` stays its own.
    found: list[tuple[dict, list[str]]] = []

    def _collect(pairs: list[tuple[str, object]]) -> dict:
        members = dict(pairs)
        if len(members) != len(pairs):
            seen: set[str] = set()
            names: dict[str, None] = {}
            for name, _value in pairs:
                if name in seen:
                    names[name] = None
                seen.add(name)
            found.append((members, list(names)))
        return members

    try:
        root = json.loads(text, object_pairs_hook=_collect)
    except (ValueError, RecursionError):
        return None
    if not found or not isinstance(root, (dict, list)):
        return ()
    repeats = {id(members): names for members, names in found}
    dotted: list[str] = []
    # An explicit stack, since a walk by recursion could fail on nesting the parser
    # took. Only objects and arrays with members are walked, and each entry links to
    # its parent's, so a path is built only for an object that repeats a name.
    stack: list[tuple[dict | list, tuple | None]] = [(root, None)]
    while stack and len(dotted) <= _REPEATS_NAMED:
        node, link = stack.pop()
        if id(node) in repeats:
            parts = []
            at = link
            while at is not None:
                at, part = at
                parts.append(f"[{part}]" if isinstance(part, int) else f".{part}")
            prefix = "".join(reversed(parts))
            names = repeats[id(node)][: _REPEATS_NAMED + 1 - len(dotted)]
            dotted.extend(f"{prefix}.{name}".removeprefix(".") for name in names)
        members = node.items() if isinstance(node, dict) else enumerate(node)
        inner = [(value, (link, at)) for at, value in members if type(value) in (dict, list)]
        stack.extend(reversed([entry for entry in inner if entry[0]]))
    return tuple(dotted)


def log_repeated_keys(log: logging.Logger, file_name: str, text: str | bytes) -> None:
    """Warn once on *log* that *file_name* repeats the members :func:`repeated_keys` finds.

    Only names are logged, as ``repr`` and cut to their last characters, so a name
    that holds a line break cannot start a log line of its own. A text that was not
    scanned is said so at INFO; nothing is logged for a text with no repeat. Never
    raises: the scan only reports, so a failure in it reads as not scanned and the
    load that called it goes on.
    """
    try:
        names = repeated_keys(text)
    except Exception:  # noqa: BLE001 - reporting must not fail the load
        names = None
    if names is None:
        log.info("Config: %s was not checked for repeated keys.", file_name)
    elif names:
        shown = ", ".join(repr(name[-_REPEAT_NAME_CHARS:]) for name in names[:_REPEATS_NAMED])
        log.warning(
            "Config: %s names these keys more than once: %s%s. Only the last copy of each "
            "in this file is read; the earlier copies are ignored. Remove the copies you "
            "do not want.",
            file_name,
            shown,
            " and more" if len(names) > _REPEATS_NAMED else "",
        )

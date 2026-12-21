"""Find a folder's Claude Code skills, commands and agents that declare ``hooks``.

A project skill (``.claude/skills/<name>/SKILL.md``), command
(``.claude/commands/**/*.md``) or sub-agent (``.claude/agents/**/*.md``) can set
``hooks`` in its frontmatter. Claude Code registers them when it is used and runs
them with no prompt, a
``PreToolUse`` one even before a call Crew then refuses. They load with the
``project`` setting source, so a folder that ships one is held like a
``settings.json`` that sets ``hooks``
(:mod:`kiro_crew.agent_sdk.claude_project_settings_gate`): the owner's yes for the
folder, bound to :func:`scan`'s digest, lets them load. A skill or command without
``hooks`` changes nothing, so a folder of plain skills loads as before.

Frontmatter is read without a YAML parser: a top-level key line spelled ``hooks``
(any quoting or case), a merge key ``<<``, or a top-level line this reader cannot
place as a plain ``key:`` counts as declaring hooks, so a spelling it does not know
is held rather than trusted. A top-level ``- item`` after a key is that key's list.
"""

from __future__ import annotations

import codecs
import collections
import contextlib
import contextvars
import errno
import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The consent name for a folder's hook-declaring skills and commands
#: (``project_hooks_consent.CLAUDE_SKILL_HOOKS``), shown as ``<folder>/.claude/skills``.
SKILL_HOOKS_NAME = "skills"

#: Bytes read from each file. Frontmatter sits at the top; one that does not close
#: within this is held.
_MAX_READ = 1024 * 1024
#: Skill and command files scanned per folder. Past it the folder is held with no
#: digest, so no yes covers it. shortcut: no real repository ships this many; raise
#: it if one ever does.
MAX_FILES = 10000
#: Characters of hook-declaring front matter kept per folder, in total. Past it the
#: folder is held with no digest, as past :data:`MAX_FILES`.
_MAX_KEPT = 4 * 1024 * 1024
#: Folders the command and agent walks visit per folder, in total; past it, as past
#: :data:`MAX_FILES`.
MAX_DIRS = 10000
#: The longest text one card row shows uncut
#: (``turn_spec_hooks._PROJECT_HOOK_COMMAND_CHARS``; a test keeps them equal).
ROW_CHARS = 500
#: How every key a cut scan's row names starts (:func:`cut_key`).
CUT_PREFIX = "(cannot be approved: "


def cut_key(reason: str, where: str = "") -> str:
    """The key a held row names when the scan was cut for *reason*
    (:attr:`SkillHooks.cut`), in the file *where* under ``.claude`` when one caused
    it: no yes can cover it, so no step offers one."""
    why = {
        "files": f"more than {MAX_FILES} skill, command or agent files",
        "dirs": f"more than {MAX_DIRS} folders under commands and agents",
        "kept": f"more than {_MAX_KEPT // (1024 * 1024)} MiB of front matter in files that set hooks",
        "unclosed": f"a front matter that does not end within {_MAX_READ // (1024 * 1024)} MiB",
    }.get(reason, "the files could not all be checked")
    return f"{CUT_PREFIX}{why}{f' (at .claude/{where})' if where else ''})"


#: Front matter longer than this is not parsed; it is read as :func:`declares_hooks`
#: reads one the loader refuses. shortcut: real front matter is small (the largest
#: of 877 surveyed is 1.1 KiB); raise it if a real one ever gets near.
_MAX_PARSE = 4 * 1024
#: Front matter longer than this is not shown on a card row or by the CLI status.
_MAX_SHOW = 16 * 1024
#: What one :func:`scan` may spend parsing, in characters. Once spent, the rest is
#: read as front matter the loader refuses: held when it names ``hooks``, and its
#: card row shows the whole text. Bytes only, never time: the same files must give
#: the same holds and digest on any host, or a yes would stop covering them.
_PARSE_BUDGET = 64 * 1024
#: The loader events one :func:`scan` may read, across every parse it makes.
_EVENT_BUDGET = 20_000
_BUDGET: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "claude_skill_hooks_parse_budget", default=None
)


@contextlib.contextmanager
def parse_budget() -> Iterator[None]:
    """One parse budget for everything under it (a :func:`scan` and its card rows);
    a nested call shares the outer one."""
    if _BUDGET.get() is not None:
        yield
        return
    token = _BUDGET.set([_PARSE_BUDGET, _EVENT_BUDGET])
    try:
        yield
    finally:
        _BUDGET.reset(token)


def _may_parse(size: int) -> bool:
    """Spend *size* characters of the current budget, or False when it cannot."""
    budget = _BUDGET.get()
    if budget is None:
        return True
    if budget[0] < size or budget[1] <= 0:
        return False
    budget[0] -= size
    return True


def _spend_events(count: int = 1) -> bool:
    """Spend *count* loader events of the current budget, or False past it."""
    budget = _BUDGET.get()
    if budget is None:
        return True
    budget[1] -= count
    return budget[1] >= 0


_FENCE = "---"
#: Stands in for a frontmatter that does not close within :data:`_MAX_READ`.
_UNCLOSED = "\0unclosed"
#: Stands in for a file or folder the scan could not read (a permission error):
#: held, and the yes covers it as unread, so once it reads it asks again.
_UNREAD = "\0unread"


@dataclass(frozen=True)
class SkillHooks:
    """A folder's hook-declaring skill, command and agent files."""

    #: ``(path under .claude, frontmatter text)`` for each, sorted.
    files: tuple[tuple[str, str], ...]
    #: Why the scan could not read every file whole (a :func:`cut_key` reason), or
    #: ``""``: no yes can cover a cut folder.
    cut: str = ""
    #: The file under ``.claude`` the scan was cut at, when one file caused it.
    cut_at: str = ""

    @property
    def digest(self) -> str:
        """What the owner's yes is bound to: every file's path and frontmatter."""
        if self.cut:
            return ""
        text = json.dumps([list(f) for f in self.files], separators=(",", ":"))
        return hashlib.sha256(b"skills\0" + text.encode("utf-8")).hexdigest()


def _head(path: Path) -> bytes | str | None:
    """Up to :data:`_MAX_READ` + 1 bytes of a regular file, read non-blocking; None
    when nothing a session could read is there; :data:`_UNREAD` when it cannot be read."""
    from kiro_crew.bounded_read import NotRegularFileError, bounded_read_regular_file

    try:
        return bounded_read_regular_file(str(path), _MAX_READ + 1)
    except (FileNotFoundError, NotADirectoryError, NotRegularFileError):
        return None
    except OSError as exc:
        return None if exc.errno == errno.ELOOP else _UNREAD


#: How the key a row names starts when one of its lines is too long to show.
LONG_PREFIX = "(a line too long for this row: "


def long_key(name: str) -> str:
    """The key a held row names when a line of ``.claude/<name>`` is too long for it."""
    return f"{LONG_PREFIX}.claude/{name})"


#: How the key a row names starts when its file is too long to show at all.
UNSHOWN_PREFIX = "(too long to show here: "


def unshown_key(name: str) -> str:
    """The key a held row names when ``.claude/<name>`` is too long to show anywhere."""
    return f"{UNSHOWN_PREFIX}.claude/{name})"


def rows(
    files: tuple[tuple[str, str], ...],
) -> tuple[tuple[tuple[str, str], ...], str, str]:
    """The card's ``(file, lines)`` rows for *files*, the first file with a line too
    long for a row, and the first file too long to show at all (``""`` for none).

    Each file's :func:`hook_lines` are packed, whole lines only, into rows of at most
    :data:`ROW_CHARS` (:func:`pack`). The rows are not redacted here: each surface
    that shows them redacts a file's rows whole, then packs them again
    (:func:`repack`), since a credential split across rows (a PEM key's
    body) would not be recognised in any one of them.
    """
    out: list[tuple[str, str]] = []
    too_long = unshown = ""
    for name, text in files:
        lines = hook_lines(text) or text
        if len(lines) > _MAX_SHOW:
            # Far past what any surface shows: one row says so and names the file,
            # and neither the card nor the CLI offers a yes for it from here.
            out.append((name, f"({len(lines)} characters of front matter: too long to show here)"))
            unshown = unshown or name
            continue
        packed = pack(name, lines)
        if not too_long and any(len(line) > ROW_CHARS for line in _BREAKS.split(lines)):
            too_long = name
        out.extend(packed)
    return tuple(out), too_long, unshown


def pack(name: str, text: str) -> list[tuple[str, str]]:
    """*text* as ``(name, rows)`` of at most :data:`ROW_CHARS`, whole lines only."""
    out: list[tuple[str, str]] = []
    chunk: list[str] = []
    for line in _BREAKS.split(text):
        if chunk and len("\n".join([*chunk, line])) > ROW_CHARS:
            out.append((name, "\n".join(chunk)))
            chunk = []
        chunk.append(line)
    out.append((name, "\n".join(chunk)))
    return out


def repack(hooks: Any, clean: Any) -> list[tuple[str, str]]:
    """The skills row's ``(file, text)`` *hooks* with each file's rows joined, passed
    whole through *clean* (the showing surface's own redactor) and packed again."""
    by_file: dict[str, list[str]] = {}
    for name, text in hooks:
        by_file.setdefault(name, []).append(text)
    out: list[tuple[str, str]] = []
    for name, parts in by_file.items():
        out.extend(pack(name, clean("\n".join(parts))))
    return out


def _fence_spans(text: str, strict: bool) -> tuple[int, int | None] | None:
    """``(start, end)`` offsets of the text between the front-matter fences of
    *text*, split into lines on LF / CR only (*strict*, as YAML 1.2 and Claude Code
    do) or on every Unicode line break, each fence line read loosely; None when this
    reading finds no opening fence; ``(start, None)`` when it opens and never closes."""
    opening, closing = _FENCES_STRICT if strict else _FENCES_LOOSE
    opened = opening.match(text)
    if opened is None:
        return None
    body = opened.end()
    closed = closing.search(text, body)
    return body, closed.start() if closed else None


def _fence_res(breaks: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """The opening and closing fence lines when lines end at any of *breaks*; a
    fence line may carry other blanks. Each repetition stops at a break, so the
    match is linear."""
    blank = rf"[^\S{breaks}]"
    # Blank lines first: any run of whitespace, so no two ways to split it.
    opening = re.compile(rf"\s*+---{blank}*+(?:\r\n|[{breaks}]|\Z)")
    closing = re.compile(rf"(?<=[{breaks}]){blank}*+(?:---|\.\.\.){blank}*+(?=[{breaks}]|\Z)")
    return opening, closing


_FENCES_STRICT = _fence_res("\r\n")
_FENCES_LOOSE = _fence_res("\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


def frontmatter(raw: bytes) -> str | None:
    """The frontmatter text of a skill or command file, exactly as stored, or None
    when it has none.

    Every reading of where it ends counts, and the widest is kept: lines that end at
    LF / CR only (as YAML 1.2 reads them), lines that end at every Unicode break, and
    the first ``---`` anywhere after the opening fence (as Claude Code's own match
    ends it), so no reading can leave a line of it unscanned.
    """
    return _front_matter_of(_decoded(raw[:_MAX_READ]).lstrip("\ufeff"), len(raw) > _MAX_READ)


def _front_matter_of(text: str, longer: bool) -> str | None:
    """:func:`frontmatter` of decoded *text*; *longer* says the file runs past the read."""
    opened = [s for s in (_fence_spans(text, True), _fence_spans(text, False)) if s]
    if not opened:
        # A file that opens no front matter (a long reference doc) has none.
        return None
    body = min(a for a, _b in opened)
    ends = [b for _a, b in opened if b is not None]
    first = text.find(_FENCE, body)
    if first >= 0:
        ends.append(first)  # where Claude Code's own match ends it
    if not ends:
        # It opens and never closes: the whole read, or past the read it cannot be
        # checked whole.
        return _UNCLOSED if longer else text[body:]
    return text[body : max(ends)].rstrip("\r\n")


def _decoded(head: bytes) -> str:
    """*head* as UTF-8, cut at a character boundary: a character the read cap split
    in two is dropped, not read as an error."""
    return codecs.getincrementaldecoder("utf-8")(errors="replace").decode(head, final=False)


#: Every character any reader may end a line at: a key can start after each.
_BREAKS = re.compile("\r\n|[\r\n\x0b\x0c\x85\u2028\u2029]")
#: The line breaks PyYAML counts in a mark's line number.
_LOADER_BREAKS = re.compile("\r\n|[\r\n\x85\u2028\u2029]")
#: The most node properties (``- ``, ``? ``, ``!tag``, ``&anchor``) read before a
#: key, and the longest one: each key position costs a bounded amount of work, so
#: the whole scan stays linear in the text.
_MAX_PROPS = 8
_MAX_PROP = 128
#: The longest double-quoted key looked into for an escape.
_MAX_QUOTED_KEY = 256


def _key_at(line: str, i: int) -> bool:
    """Whether a key that may be ``hooks`` starts at *line*[*i*] (a key position).

    Skips blanks and up to :data:`_MAX_PROPS` node properties, then reads the key:
    ``hooks`` in any case, bare or quoted, before a ``:`` (or after ``?`` with
    none), or a double-quoted key holding a backslash escape, which could spell it.
    Bounded work per call.
    """
    complex_key = False
    for _ in range(_MAX_PROPS):
        while line[i : i + 1] in (" ", "\t"):
            i += 1
        if line[i : i + 1] in ("-", "?") and line[i + 1 : i + 2] in (" ", "\t", "\n", ""):
            complex_key = complex_key or line[i] == "?"
            i += 1
            continue
        if line[i : i + 1] in ("!", "&"):
            end = i
            while end < len(line) and end - i < _MAX_PROP and line[end] not in " \t\n":
                end += 1
            if end - i >= _MAX_PROP:
                return True  # a property this long is no real key's: held
            i = end
            continue
        break
    if complex_key and line[i : i + 1] in ("", "\n", "#", "|", ">"):
        return True  # an explicit key whose text is on a later line or a block scalar
    quote = line[i : i + 1] if line[i : i + 1] in ("'", '"') else ""
    if quote == '"':
        eol = line.find("\n", i, i + 1 + _MAX_QUOTED_KEY)
        stop = eol if eol >= 0 else i + 1 + _MAX_QUOTED_KEY
        end = line.find('"', i + 1, stop)
        inner = line[i + 1 : end if end >= 0 else stop]
        after = line[end + 1 : end + 1 + _MAX_PROP].lstrip(" \t") if end >= 0 else ""
        if "\\" in inner and (end < 0 or after.startswith(":")):
            return True  # an escape, or an escaped line break, could spell hooks
    j = i + len(quote)
    if line[j : j + 5].lower() != "hooks":
        return False
    j += 5
    if quote:
        if line[j : j + 1] != quote:
            return False
        j += 1
    rest = line[j : j + _MAX_PROP].lstrip(" \t")
    return rest.startswith(":") or (complex_key and (rest == "" or rest[0] in "#,}]\n"))


#: A key position (a line start or right after a flow ``{`` ``[`` ``,``) holding,
#: with no node property, ``hooks`` bare or quoted before ``:``, or a double-quoted
#: key with a backslash escape (closed before ``:``, or running to the line end).
#: Each repetition is bounded and its alternatives cannot overlap, so a search is
#: linear in the text.
_FAST_KEY = re.compile(
    r"""(?:^|[{\[,])[ \t]*+(?:"""
    r"""(?:"hooks"|'hooks'|hooks|"[^"\n\\]{0,256}\\(?:[^"\n\\]|\\.){0,256}")[ \t]*:"""
    r"""|"[^"\n\\]{0,256}\\(?:[^"\n\\]|\\.){0,256}$)""",
    re.IGNORECASE | re.MULTILINE,
)
#: A key position whose key starts with a node property (``-`` ``?`` ``!`` ``&``):
#: read by :func:`_key_at`, a bounded amount each.
_PROP_KEY = re.compile(r"(?:^|[{\[,])[ \t]*+[-?!&]", re.MULTILINE)
#: More property-led key positions than this hold the file: no real front matter
#: has so many, and each costs a bounded Python read.
_MAX_PROP_KEYS = 10_000


#: A first content line that is only node properties (``&a``, ``!!map``, ``&a {``):
#: the root's keys then sit on later lines at any indent.
_PROPS_ONLY_FIRST = re.compile(
    r"\A(?:[ \t]*+(?:#[^\n]*+)?\n)*+[ \t]*+(?:[!&][^ \t\n]{0,128}+[ \t]*+)++[{\[]?[ \t]*+(?:#|\n|\Z)"
)


def names_hooks(text: str) -> bool:
    """Whether frontmatter *text* may set ``hooks``.

    A key reads ``hooks``, in any case and quoting, at a line start at any indent
    (after any line break any reader knows, blanks and ``- `` / ``? `` / tag /
    anchor properties) or right after a flow ``{`` ``[`` ``,``; or a double-quoted
    key there holds a backslash escape; or an explicit ``?`` key's text is empty,
    on a later line or a block scalar; or the first line is only node properties.
    Any of these holds the file. The word inside a value after ``key:``, prose or
    a quoted ``"React hooks: x"``, does not. This alone decides whether a file sets
    hooks. Linear in the text."""
    text = _BREAKS.sub("\n", text)
    if _FAST_KEY.search(text) or _PROPS_ONLY_FIRST.match(text):
        return True
    for n, m in enumerate(_PROP_KEY.finditer(text)):
        if n >= _MAX_PROP_KEYS or _key_at(text, m.end() - 1):
            return True
    return _parsed_names_hooks(text)


#: What a YAML reader can use to make a key read ``hooks`` from text elsewhere: an
#: explicit ``?`` key or a merge key (anchors, aliases and tags are seen as events).
_INDIRECT = re.compile(r"(?:^|[{\[,])[ \t]*+\?(?:[ \t]|$)|<<|!!merge", re.MULTILINE)
#: The most nodes the parsed view walks; past it the file is held.
_MAX_NODES = 100_000


def _parsed_names_hooks(text: str) -> bool:
    """Whether the parsed front matter may set ``hooks``; it only ever adds a hold.

    Read with the nesting-capped safe loader, at most :data:`_MAX_PARSE` long. Any
    mapping key at any depth, after alias and merge resolution, that reads
    ``hooks`` in any case holds (a key that is not a string holds when its text
    holds the word). A text that does not parse, is too long to parse, or holds an
    anchor, alias, tag, explicit ``?`` key or merge key holds when it holds the
    word anywhere."""
    import yaml  # type: ignore[import-untyped]

    from kiro_crew.yaml_safe import NestingCappedSafeLoader

    if "hooks" not in text.lower():
        # A key spelled with escapes is the key scan's; a merged or aliased key
        # still spells the word somewhere. Nothing here can find hooks without it.
        return False
    if len(text) > _MAX_PARSE or _nesting(text) > _MAX_PARSE_DEPTH or not _may_parse(len(text)):
        # PyYAML's scanner slows on deep nesting before any cap refuses it, and a
        # folder of large files adds up: past the budget it is held unparsed.
        return True
    indirect = bool(_INDIRECT.search(text))
    try:
        loader = NestingCappedSafeLoader(text)
        try:
            events = 0
            while not loader.check_event(yaml.events.StreamEndEvent):
                event = loader.get_event()
                events += 1
                if not _spend_events():
                    return True  # past the scan's event budget: held unparsed
                if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
                    # Never built: merging an alias copies its entries on some
                    # PyYAML versions, so a short text can expand without bound.
                    # It names hooks (checked above), so it is held.
                    return True
                if getattr(event, "tag", None) is not None:
                    indirect = True
        finally:
            loader.dispose()
        if not _spend_events(events):
            return True  # building reads every event again
        loader = NestingCappedSafeLoader(text)
        try:
            data = loader.get_single_data()
        finally:
            loader.dispose()
    except Exception:  # noqa: BLE001 - the repository's text picks the error
        return True  # it names hooks and does not parse: held
    return indirect or _has_hooks_key(data)


#: The deepest nesting the parsed view reads; deeper text is held when it names hooks.
_MAX_PARSE_DEPTH = 64


def _nesting(text: str) -> int:
    """An upper bound of *text*'s nesting: open flow brackets (quotes not tracked,
    so it can only read deeper) plus block indent levels. Linear."""
    flow = deepest_flow = 0
    for c in text:
        if c in "[{":
            flow += 1
            deepest_flow = max(deepest_flow, flow)
        elif c in "]}":
            flow = max(0, flow - 1)
    indents: list[int] = []
    deepest_block = 0
    for line in text.split("\n"):
        body = line.lstrip(" ")
        if not body or body.startswith("#"):
            continue
        lead = len(line) - len(body)
        while indents and indents[-1] >= lead:
            indents.pop()
        indents.append(lead)
        deepest_block = max(deepest_block, len(indents))
    return deepest_flow + deepest_block


def _has_hooks_key(data: Any) -> bool:
    """Whether any mapping in *data* has a key that reads ``hooks``. Each shared
    node (an alias) is walked once, and past :data:`_MAX_NODES` it holds."""
    stack, seen = [data], set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if len(seen) > _MAX_NODES:
            return True
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and key.lower() == "hooks":
                    return True
                if not isinstance(key, str) and "hooks" in str(key).lower():
                    return True
                stack.append(value)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return False


def _bytes_name_hooks(raw: bytes) -> bool:
    """Whether a file that is not valid UTF-8 names ``hooks`` in its front matter
    read byte for byte: it is then held whatever a decoder makes of it. The body
    after the front matter never counts."""
    head = raw[:_MAX_READ]
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        text = _front_matter_of(head.decode("latin-1").lstrip("\xef\xbb\xbf"), len(raw) > _MAX_READ)
        return text is not None and (text == _UNCLOSED or names_hooks(text))
    return False


def _clean_mapping(text: str) -> tuple[Any, bool]:
    """``(composed root node, True)`` when *text* parses as YAML with no anchor, alias
    or explicit tag, else ``(None, False)``. The loader is bounded by
    :data:`_MAX_PARSE` and the nesting cap."""
    import yaml  # type: ignore[import-untyped]

    from kiro_crew.yaml_safe import NestingCappedSafeLoader

    if len(text) > _MAX_PARSE or _nesting(text) > _MAX_PARSE_DEPTH or not _may_parse(len(text)):
        return None, False  # the card then shows the whole text
    try:
        return _parse_clean(text, yaml, NestingCappedSafeLoader)
    except Exception:  # noqa: BLE001 - the repository's text picks the error
        # Any refusal, from building the reader (a NUL or a control character) to
        # building a value (a date past the month's end), reads as text the loader
        # refuses: never a reason to stop the session.
        return None, False


def _parse_clean(text: str, yaml: Any, loader_cls: Any) -> tuple[Any, bool]:
    loader = loader_cls(text)
    events = 0
    try:
        while not loader.check_event(yaml.events.StreamEndEvent):
            event = loader.get_event()
            events += 1
            if not _spend_events():
                return None, False
            if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
                return None, False
            if getattr(event, "tag", None) is not None:
                return None, False
    finally:
        loader.dispose()
    if not _spend_events(events):
        return None, False
    loader = loader_cls(text)
    try:
        node = loader.get_single_node()
        if node is not None:
            loader.construct_document(node)  # merge keys and escapes resolve here
        return node, True
    finally:
        loader.dispose()


def _hook_key(key: Any) -> bool:
    return "hooks" in str(key).lower() or str(key) == "<<"


def hook_lines(text: str) -> str:
    """What the card shows for frontmatter *text*, or ``""`` when it sets no hooks.

    Whether it sets hooks is :func:`names_hooks` alone. The YAML loader only picks
    what the card shows: when *text* parses with no anchor, alias or explicit tag and
    a top-level key reads ``hooks`` (or is a ``<<`` merge key), those keys' lines as
    stored; otherwise the whole text.
    """
    if text == _UNCLOSED:
        return text
    if text == _UNREAD:
        return "(this file could not be read)"
    if not names_hooks(text):
        return ""
    node, clean = _clean_mapping(text)
    import yaml  # type: ignore[import-untyped]

    if not clean or not isinstance(node, yaml.MappingNode) or node.flow_style:
        return text
    # Split where the loader counts a line break (CRLF, CR, LF, NEL, U+2028/9), so
    # its line numbers index these lines.
    lines = _LOADER_BREAKS.split(text)
    spans = [
        (k.start_mark.line, v.end_mark.line if v.end_mark.column else v.end_mark.line - 1)
        for k, v in node.value
        if _hook_key(k.value if isinstance(k, yaml.ScalarNode) else k)
    ]
    if not spans:
        return text
    kept: list[str] = []
    for start, end in spans:
        kept.extend(lines[start : max(start, end) + 1])
    return "\n".join(kept)


def declares_hooks(text: str) -> bool:
    """Whether frontmatter *text* sets hooks, or may (:func:`names_hooks`)."""
    return bool(hook_lines(text))


def _sensitive(path: Path) -> bool:
    from kiro_crew.security import is_sensitive_canonical_path

    try:
        return is_sensitive_canonical_path(str(path.resolve()))
    except (OSError, RuntimeError):
        return True


def _inside(real: str, bound: str) -> bool:
    try:
        return os.path.commonpath([real, bound]) == bound
    except ValueError:  # another drive
        return False


def _candidates(claude: Path, bound: str) -> tuple[list[Path], str]:
    """The skill, command and agent files under *claude*, and why the scan was cut (or ``""``).

    The command and agent walks follow links like Claude Code does, but only into
    folders inside *bound* (the repository): shortcut: a link out of the repository
    names the owner's own files, which are not scanned; follow it too if a repository
    could ever write there.
    """
    found: list[Path] = []
    skills = claude / "skills"
    try:
        for entry in skills.iterdir():
            try:
                folder = entry.is_dir()
            except OSError:
                folder = True  # unknown: the read below marks it unread
            if folder:
                found.append(entry / "SKILL.md")
                if len(found) > MAX_FILES:
                    return [], "files"
    except OSError:
        pass
    found.sort()
    unread: list[OSError] = []
    seen: set[str] = set()
    count = len(found)

    def failed(error: OSError) -> None:
        # A folder that cannot be listed counts toward the folder bound too.
        if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            unread.append(error)
        if len(seen) + len(unread) > MAX_DIRS:
            raise _ScanCut

    try:
        walked = _walk(claude, bound, seen, failed)
        for root, names in walked:
            if len(seen) + len(unread) > MAX_DIRS:
                return found, "dirs"
            for name in sorted(names):
                if name.endswith(".md"):
                    count += 1
                    if count > MAX_FILES:
                        return found, "files"
                    found.append(Path(root, name))
    except _ScanCut:
        return found, "dirs"
    if count + len(unread) > MAX_FILES:
        return found, "files"
    # A folder the walk could not list stays a candidate: its read marks it unread.
    found.extend(
        Path(e.filename)
        for e in unread
        if e.filename and _inside(os.path.realpath(e.filename), bound)
    )
    return found, ""


class _ScanCut(Exception):
    """The command and agent walks passed :data:`MAX_DIRS`."""


def _walk(claude: Path, bound: str, seen: set[str], failed: Any) -> Any:
    """``(folder, file names)`` for each real folder under *claude*'s ``commands``
    and ``agents``, inside *bound*, each once; *failed* gets each listing error."""
    for top in ("commands", "agents"):
        for root, dirs, names in os.walk(claude / top, onerror=failed, followlinks=True):
            real = os.path.realpath(root)
            if real in seen or not _inside(real, bound):
                dirs[:] = []
                continue
            seen.add(real)
            dirs.sort()
            yield root, names


def scan(folder: Path) -> SkillHooks | None:
    """*folder*'s hook-declaring skills, commands and agents, or None when it has none.

    Blocking: call it off the loop.
    """
    with parse_budget():
        return _scan(folder)


def _scan(folder: Path) -> SkillHooks | None:
    claude = folder / ".claude"
    try:
        if not claude.is_dir():
            return None
    except OSError:
        return None
    from kiro_crew.agent_sdk.claude_project_settings_gate import _git_root

    try:
        bound = os.path.realpath(_git_root(folder) or folder)
    except (OSError, RuntimeError):
        return SkillHooks((), "dirs")
    paths, cut = _candidates(claude, bound)
    # The answer is a pure function of the files' bytes and the bounds, so the
    # hold checks of one chat start (and any later scan of the same bytes) reuse
    # one answer instead of parsing again. A file that changes between the two
    # reads below gives another key, and that answer is not kept.
    key = _inputs_key(folder, bound, cut, claude, paths, None)
    if key in _SCANS:
        _SCANS.move_to_end(key)
        return _SCANS[key]
    seen: list[tuple[str, bytes | str | None]] = []
    found = _decide(claude, paths, cut, seen)
    if _inputs_key(folder, bound, cut, claude, paths, seen) == key:
        _SCANS[key] = found
        while len(_SCANS) > _MAX_SCANS:
            _SCANS.popitem(last=False)
    return found


#: Recent scan answers by :func:`_inputs_key`.
_SCANS: collections.OrderedDict[str, SkillHooks | None] = collections.OrderedDict()
_MAX_SCANS = 64


def _inputs_key(
    folder: Path,
    bound: str,
    cut: str,
    claude: Path,
    paths: list[Path],
    seen: list[tuple[str, bytes | str | None]] | None,
) -> str:
    """A digest of everything a scan's answer depends on: the bounds, and each
    candidate's path, whether it is protected and the bytes read (*seen*, the
    reads :func:`_decide` made, or read now)."""
    h = hashlib.sha256()
    bounds = (MAX_FILES, MAX_DIRS, _MAX_KEPT, _MAX_READ, _MAX_PARSE, _MAX_SHOW)
    h.update(json.dumps([str(folder), bound, cut, bounds, _PARSE_BUDGET, _EVENT_BUDGET]).encode())
    reads = iter(seen) if seen is not None else None
    for path in paths:
        rel = path.relative_to(claude).as_posix()
        if reads is not None:
            name, raw = next(reads, ("", None))
            if name != rel:
                return ""  # the reads did not follow the candidates: never kept
        else:
            raw = None if _sensitive(path) else _head(path)
        h.update(b"\0" + rel.encode("utf-8", "surrogateescape") + b"\0")
        if isinstance(raw, bytes):
            h.update(b"b" + hashlib.sha256(raw).digest())
        else:
            h.update(b"m" + str(raw).encode())
    return h.hexdigest()


def _decide(
    claude: Path, paths: list[Path], cut: str, seen: list[tuple[str, bytes | str | None]]
) -> SkillHooks | None:
    """The scan's answer for *paths*; each read is appended to *seen*."""
    files: list[tuple[str, str]] = []
    kept = 0
    for path in paths:
        rel = path.relative_to(claude).as_posix()
        # A link to a protected file is never read; Crew's sandbox keeps it from
        # Claude Code too.
        if _sensitive(path):
            seen.append((rel, None))
            continue
        raw = _head(path)
        seen.append((rel, raw))
        text = raw if isinstance(raw, str) else frontmatter(raw) if raw is not None else None
        if text is None:
            continue
        if not declares_hooks(text) and not (isinstance(raw, bytes) and _bytes_name_hooks(raw)):
            continue
        kept += len(text)
        if text == _UNCLOSED or kept > _MAX_KEPT:
            # Not read whole, so no digest can stand for it: held, and no yes covers it.
            where = path.relative_to(claude).as_posix()
            return SkillHooks((), "unclosed" if text == _UNCLOSED else "kept", where)
        files.append((path.relative_to(claude).as_posix(), text))
    if not files and not cut:
        return None
    return SkillHooks(tuple(sorted(files)), cut)

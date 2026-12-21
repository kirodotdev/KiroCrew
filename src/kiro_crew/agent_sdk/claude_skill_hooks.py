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
import errno
import hashlib
import json
import os
import re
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
#: reads one the loader refuses.
_MAX_PARSE = 64 * 1024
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


def rows(files: tuple[tuple[str, str], ...]) -> tuple[tuple[tuple[str, str], ...], bool]:
    """The card's ``(file, lines)`` rows for *files*, and whether each fits whole.

    Each file's :func:`hook_lines` are packed, whole lines only, into rows of at most
    :data:`ROW_CHARS`, so the card cuts none of them. A single line longer than that
    cannot be shown whole: the second value is then False.
    """
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    out: list[tuple[str, str]] = []
    whole = True
    for name, text in files:
        chunk: list[str] = []
        # Redacted whole before the split: a credential split across rows (a PEM
        # key's body) would not be recognised in any one of them.
        shown = redact_exfiltration_urls_then_credentials(hook_lines(text) or text)
        for line in shown.split("\n"):
            whole = whole and len(line) <= ROW_CHARS
            if chunk and len("\n".join([*chunk, line])) > ROW_CHARS:
                out.append((name, "\n".join(chunk)))
                chunk = []
            chunk.append(line)
        out.append((name, "\n".join(chunk)))
    return tuple(out), whole


def _fence_spans(text: str, strict: bool) -> tuple[int, int | None] | None:
    """``(start, end)`` offsets of the text between the front-matter fences of
    *text*, split into lines on LF / CR only (*strict*, as YAML 1.2 and Claude Code
    do) or on every Unicode line break, each fence line read loosely; None when this
    reading finds no opening fence; ``(start, None)`` when it opens and never closes."""
    pieces = re.split(r"(\r\n|\r|\n)", text) if strict else text.splitlines(keepends=True)
    lines: list[tuple[int, str]] = []
    offset = 0
    if strict:
        for i in range(0, len(pieces), 2):
            lines.append((offset, pieces[i]))
            offset += len(pieces[i]) + (len(pieces[i + 1]) if i + 1 < len(pieces) else 0)
    else:
        for piece in pieces:
            lines.append((offset, piece.rstrip("\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")))
            offset += len(piece)
    first = 0
    while first < len(lines) and not lines[first][1].strip():
        first += 1
    if first >= len(lines) or lines[first][1].strip() != _FENCE:
        return None
    body = lines[first + 1][0] if first + 1 < len(lines) else len(text)
    for start, line in lines[first + 1 :]:
        if line.strip() in (_FENCE, "..."):
            return body, start
    return body, None


def frontmatter(raw: bytes) -> str | None:
    """The frontmatter text of a skill or command file, exactly as stored, or None
    when it has none.

    Every reading of where it ends counts, and the widest is kept: lines that end at
    LF / CR only (as YAML 1.2 reads them), lines that end at every Unicode break, and
    the first ``---`` anywhere after the opening fence (as Claude Code's own match
    ends it), so no reading can leave a line of it unscanned.
    """
    text = _decoded(raw[:_MAX_READ]).lstrip("\ufeff")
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
        return _UNCLOSED if len(raw) > _MAX_READ else text[body:]
    return text[body : max(ends)].rstrip("\r\n")


def _decoded(head: bytes) -> str:
    """*head* as UTF-8, cut at a character boundary: a character the read cap split
    in two is dropped, not read as an error."""
    return codecs.getincrementaldecoder("utf-8")(errors="replace").decode(head, final=False)


#: ``hooks`` as a key: after a line start, any Unicode line break, a flow
#: collection's ``{`` ``,`` ``[`` or whitespace, optionally quoted, before a ``:``.
#: A line-leading ``? hooks`` complex key needs no ``:`` on its own line.
_HOOKS_KEY = re.compile(
    r"""(?:^|[\r\n\u2028\u2029\x85\v\f{,\[]|\s)["']?hooks["']?\s*:"""
    r"""|(?:^|[\r\n\u2028\u2029\x85])[ \t]*\?\s*["']?hooks\b""",
    re.IGNORECASE | re.MULTILINE,
)
_HOOKS_KEY_BYTES = re.compile(
    rb"""(?:^|[\r\n\x85\x0b\x0c{,\[]|\s)["']?hooks["']?\s*:"""
    rb"""|(?:^|[\r\n\x85])[ \t]*\?\s*["']?hooks\b""",
    re.IGNORECASE | re.MULTILINE,
)
#: A double-quoted key that holds a backslash escape, which could spell ``hooks``.
_ESCAPED_KEY = re.compile(r'"(?:[^"\\]|\\.)*\\(?:[^"\\]|\\.)*"\s*:', re.DOTALL)


def _bytes_name_hooks(raw: bytes) -> bool:
    """Whether a file that is not valid UTF-8 names ``hooks`` as a key in its read
    bytes: its front matter is then held whatever a decoder makes of it."""
    head = raw[:_MAX_READ]
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return bool(_HOOKS_KEY_BYTES.search(head) or _ESCAPED_KEY.search(head.decode("latin-1")))
    return False


def names_hooks(text: str) -> bool:
    """Whether frontmatter *text* may set ``hooks``: the word appears as a key in
    any case and quoting (after a line start, any Unicode line break, a flow ``{``
    ``,`` ``[`` or whitespace, and before a ``:``), or a double-quoted key holds a
    backslash escape, which could spell it. This alone decides whether a file sets
    hooks. The word in prose, not before a ``:``, does not."""
    return bool(_HOOKS_KEY.search(text) or _ESCAPED_KEY.search(text))


def _clean_mapping(text: str) -> tuple[Any, bool]:
    """``(composed root node, True)`` when *text* parses as YAML with no anchor, alias
    or explicit tag, else ``(None, False)``. The loader is bounded by
    :data:`_MAX_PARSE` and the nesting cap."""
    import yaml  # type: ignore[import-untyped]

    from kiro_crew.yaml_safe import NestingCappedSafeLoader

    if len(text) > _MAX_PARSE:
        return None, False
    try:
        return _parse_clean(text, yaml, NestingCappedSafeLoader)
    except Exception:  # noqa: BLE001 - the repository's text picks the error
        # Any refusal, from building the reader (a NUL or a control character) to
        # building a value (a date past the month's end), reads as text the loader
        # refuses: never a reason to stop the session.
        return None, False


def _parse_clean(text: str, yaml: Any, loader_cls: Any) -> tuple[Any, bool]:
    loader = loader_cls(text)
    try:
        while not loader.check_event(yaml.events.StreamEndEvent):
            event = loader.get_event()
            if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
                return None, False
            if getattr(event, "tag", None) is not None:
                return None, False
    finally:
        loader.dispose()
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
    lines = text.split("\n")
    spans = [
        (k.start_mark.line, v.end_mark.line if v.end_mark.column else v.end_mark.line - 1)
        for k, v in node.value
        if _hook_key(k.value if isinstance(k, yaml.ScalarNode) else k)
    ]
    if not spans or "\r" in text or any(c in text for c in "\x85\u2028\u2029"):
        # The loader's line numbers count other breaks than "\n": show it all.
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
    files: list[tuple[str, str]] = []
    kept = 0
    for path in paths:
        # A link to a protected file is never read; Crew's sandbox keeps it from
        # Claude Code too.
        if _sensitive(path):
            continue
        raw = _head(path)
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

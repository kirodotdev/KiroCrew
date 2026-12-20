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

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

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
#: The key a held row names when the scan could not check every file
#: (:attr:`SkillHooks.cut`): no yes can cover it, so no step offers one.
CUT_KEY = (
    f"(more than {MAX_FILES} skill, command or agent files or {MAX_DIRS} folders, or a "
    "front matter that does not end: cannot be approved)"
)

_KEY = re.compile(r"""(?:"([^"\\]*)"|'([^']*)'|([^\s:#'"?{\[\]}!&*%|>@`,-][^#]*?))[ ]*:(?:[ ]|$)""")
_FENCE = "---"
#: Stands in for a frontmatter that does not close within :data:`_MAX_READ`.
_UNCLOSED = "\0unclosed"


@dataclass(frozen=True)
class SkillHooks:
    """A folder's hook-declaring skill, command and agent files."""

    #: ``(path under .claude, frontmatter text)`` for each, sorted.
    files: tuple[tuple[str, str], ...]
    #: The scan could not read every file whole (more than :data:`MAX_FILES`, more
    #: than :data:`_MAX_KEPT` kept, or a front matter that does not close within
    #: :data:`_MAX_READ`): no yes can cover the folder.
    cut: bool = False

    @property
    def digest(self) -> str:
        """What the owner's yes is bound to: every file's path and frontmatter."""
        if self.cut:
            return ""
        text = json.dumps([list(f) for f in self.files], separators=(",", ":"))
        return hashlib.sha256(b"skills\0" + text.encode("utf-8")).hexdigest()


def _head(path: Path) -> bytes | None:
    """Up to :data:`_MAX_READ` + 1 bytes of a regular file, read non-blocking, or None."""
    from kiro_crew.bounded_read import bounded_read_regular_file

    try:
        return bounded_read_regular_file(str(path), _MAX_READ + 1)
    except OSError:
        return None


def rows(files: tuple[tuple[str, str], ...]) -> tuple[tuple[tuple[str, str], ...], bool]:
    """The card's ``(file, lines)`` rows for *files*, and whether each fits whole.

    Each file's :func:`hook_lines` are packed, whole lines only, into rows of at most
    :data:`ROW_CHARS`, so the card cuts none of them. A single line longer than that
    cannot be shown whole: the second value is then False.
    """
    out: list[tuple[str, str]] = []
    whole = True
    for name, text in files:
        chunk: list[str] = []
        for line in hook_lines(text).split("\n"):
            whole = whole and len(line) <= ROW_CHARS
            if chunk and len("\n".join([*chunk, line])) > ROW_CHARS:
                out.append((name, "\n".join(chunk)))
                chunk = []
            chunk.append(line)
        out.append((name, "\n".join(chunk)))
    return tuple(out), whole


def frontmatter(raw: bytes) -> str | None:
    """The frontmatter text of a skill or command file, or None when it has none."""
    text = raw[:_MAX_READ].decode("utf-8", errors="replace").lstrip("\ufeff")
    lines = text.splitlines()
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or lines[start].rstrip() != _FENCE:
        return None
    for end in range(start + 1, len(lines)):
        if lines[end].rstrip() in (_FENCE, "..."):
            return "\n".join(lines[start + 1 : end])
    return _UNCLOSED if len(raw) > _MAX_READ else None


def hook_lines(text: str) -> str:
    """The lines of frontmatter *text* that set ``hooks``, or may (see module), with
    their values; ``""`` when none do. The card shows these, not the whole text."""
    if text == _UNCLOSED:
        return text
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return ""
    indent = len(lines[0]) - len(lines[0].lstrip(" "))
    kept: list[str] = []
    taking = have_key = False
    for line in lines:
        lead = len(line) - len(line.lstrip(" "))
        item = line[lead:] == "-" or line[lead:].startswith("- ")
        if lead > indent or (lead == indent and have_key and item):
            # A value's own lines, or an indentless list under the key before.
            if taking:
                kept.append(line)
            continue
        match = _KEY.match(line, lead) if lead == indent else None
        if match is None:
            taking = True
        else:
            have_key = True
            key = next(g for g in match.groups() if g is not None).strip().lower()
            taking = key in ("hooks", "<<")
        if taking:
            kept.append(line)
    return "\n".join(kept)


def declares_hooks(text: str) -> bool:
    """Whether frontmatter *text* sets a top-level ``hooks`` key, or may (see module)."""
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


def _candidates(claude: Path, bound: str) -> tuple[list[Path], bool]:
    """The skill, command and agent files under *claude*, and whether the scan was cut.

    The command and agent walks follow links like Claude Code does, but only into
    folders inside *bound* (the repository): shortcut: a link out of the repository
    names the owner's own files, which are not scanned; follow it too if a repository
    could ever write there.
    """
    found: list[Path] = []
    skills = claude / "skills"
    try:
        for entry in skills.iterdir():
            if entry.is_dir():
                found.append(entry / "SKILL.md")
                if len(found) > MAX_FILES:
                    return [], True
    except OSError:
        pass
    found.sort()
    seen: set[str] = set()
    count = len(found)
    for top in ("commands", "agents"):
        # Each real folder is read once.
        for root, dirs, names in os.walk(claude / top, followlinks=True):
            real = os.path.realpath(root)
            if real in seen or not _inside(real, bound):
                dirs[:] = []
                continue
            seen.add(real)
            if len(seen) > MAX_DIRS:
                return found, True
            dirs.sort()
            for name in sorted(names):
                if name.endswith(".md"):
                    count += 1
                    if count > MAX_FILES:
                        return found, True
                    found.append(Path(root, name))
    return found, False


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
        return SkillHooks((), True)
    paths, cut = _candidates(claude, bound)
    files: list[tuple[str, str]] = []
    kept = 0
    for path in paths:
        # A link to a protected file is never read; Crew's sandbox keeps it from
        # Claude Code too.
        if _sensitive(path):
            continue
        raw = _head(path)
        text = frontmatter(raw) if raw is not None else None
        if text is None or not declares_hooks(text):
            continue
        kept += len(text)
        if text == _UNCLOSED or kept > _MAX_KEPT:
            # Not read whole, so no digest can stand for it: held, and no yes covers it.
            return SkillHooks((), True)
        files.append((path.relative_to(claude).as_posix(), text))
    if not files and not cut:
        return None
    return SkillHooks(tuple(sorted(files)), cut)

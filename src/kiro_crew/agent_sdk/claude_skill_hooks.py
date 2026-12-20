"""Find a folder's Claude Code skills and commands that declare their own ``hooks``.

A project skill (``.claude/skills/<name>/SKILL.md``) or command
(``.claude/commands/**/*.md``) can set ``hooks`` in its frontmatter. Claude Code
registers them when the skill or command is used and runs them with no prompt, a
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
import stat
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

_KEY = re.compile(r"""(?:"([^"\\]*)"|'([^']*)'|([^\s:#'"?{\[\]}!&*%|>@`,-][^#]*?))[ ]*:(?:[ ]|$)""")
_FENCE = "---"
#: Stands in for a frontmatter that does not close within :data:`_MAX_READ`.
_UNCLOSED = "\0unclosed"


@dataclass(frozen=True)
class SkillHooks:
    """A folder's hook-declaring skill and command files."""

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
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        while total <= _MAX_READ and (chunk := os.read(fd, _MAX_READ + 1 - total)):
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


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


def _candidates(claude: Path) -> tuple[list[Path], bool]:
    """The skill and command files under *claude*, and whether the scan was cut."""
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
    # Followed like Claude Code follows them; each real folder is read once.
    for root, dirs, names in os.walk(claude / "commands", followlinks=True):
        real = os.path.realpath(root)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        dirs.sort()
        for name in sorted(names):
            if name.endswith(".md"):
                count += 1
                if count > MAX_FILES:
                    return found, True
                found.append(Path(root, name))
    return found, False


def scan(folder: Path) -> SkillHooks | None:
    """*folder*'s hook-declaring skills and commands, or None when it has none.

    Blocking: call it off the loop.
    """
    claude = folder / ".claude"
    try:
        if not claude.is_dir():
            return None
    except OSError:
        return None
    paths, cut = _candidates(claude)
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

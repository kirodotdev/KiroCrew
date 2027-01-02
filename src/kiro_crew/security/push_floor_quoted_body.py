"""The git-publish floor's second reading of a line with a double-quoted ``$( )``.

Bash runs a double-quoted ``$( )`` body as a new command line, so it ends at its own
``)``; the shared payload walk runs it to the end of the line and fuses the next
command into it, so a literal feature push after it reads as unverifiable. Only
``deny_gate.is_denied`` imports this module, and only when its first reading of such
a line carries the ungated tag, so it stays off the servers' start-up path.
"""

from __future__ import annotations

import re
from types import ModuleType

from .deny_audit_rows import unread
from .shell_commands import _double_quoted_substitution_spans

# Outside its double-quoted ``$( )`` bodies, a line the floor re-reads holds none of
# these: an expansion, substitution, other quote, escape, glob, brace, comment,
# redirect, pipe, or a character PowerShell or cmd reads as syntax (``@``, ``%``, ``^``, ``,``).
_NOT_PLAIN = frozenset("$`\\'{}()<>|!~*?[]#@%^,")
# What a body may hold: with only these, and no ``case`` (whose arms hold a bare
# ``)``), the end of the body is certain.
_PLAIN_BODY_RE = re.compile(r"[A-Za-z0-9 _.,:/+%=-]*")


def _plain_line_split(text: str) -> "list[str] | None":
    """*text* with each double-quoted ``$( )`` body (:func:`_double_quoted_substitution_spans`)
    cut out, then each body, which bash runs as a command line of its own. None unless every
    body is proven and holds only ``_PLAIN_BODY_RE`` and no ``case``, the rest is printable
    ASCII with nothing in ``_NOT_PLAIN``, and each body sits after the leading ``echo`` or
    ``git commit`` of its own command (:func:`_bodies_sit_in_messages`): the floor re-reads
    only such a line, and any other line keeps the answer the shared walk gives."""
    spans = _double_quoted_substitution_spans(text)
    bodies = [text[at + 2 : end - 1] for at, end, _proven in spans]
    if not spans or not all(p for *_, p in spans):
        return None
    if not all(_PLAIN_BODY_RE.fullmatch(b) and "case" not in b.lower() for b in bodies):
        return None
    starts, ends = [0] + [end for _at, end, _p in spans], [at for at, _e, _p in spans] + [len(text)]
    marked = "\0".join(text[s:e] for s, e in zip(starts, ends))
    if not all(" " <= c <= "~" and c not in _NOT_PLAIN for c in marked.replace("\0", "")):
        return None
    return [marked.replace("\0", ""), *bodies] if _bodies_sit_in_messages(marked) else None


def _bodies_sit_in_messages(marked: str) -> bool:
    """True when each ``\\0`` in *marked* (a cut body) sits in a command, split at ``;`` and
    ``&`` outside double quotes, whose words before it start with a bare ``echo`` or
    ``git commit``. A body in a push argument, a program word or any other command would
    change what that command runs, so cutting it out would hide it."""
    segments: "list[str]" = []
    current: "list[str]" = []
    quoted = False
    for c in marked + ";":
        quoted ^= c == '"'
        if c in ";&" and not quoted:
            segments.append("".join(current))
            current = []
        else:
            current.append(c)
    for segment in segments:
        if "\0" in segment:
            words = segment[: segment.index("\0")].split()
            if words[:1] != ["echo"] and words[:2] != ["git", "commit"]:
                return False
            if len(words) < 2 + (words[0] == "git"):  # glued to the program word
                return False
    return not quoted  # an unbalanced quote leaves the last command unread


def _reread_floor_tags(
    lower: str,
    floor_tags: "frozenset[str]",
    posix_shell: bool,
    posix_shell_only: bool,
    argv: ModuleType,
    ungated: str,
) -> "frozenset[str]":
    """*floor_tags* with the *ungated* tag decided again by reading the rest of *lower* and
    each body apart through *argv* (the caller's ``argv_floor``), when
    :func:`_plain_line_split` splits it; every gated tag is kept. Any other line, or any
    error, keeps *floor_tags* (the gate never raises)."""
    try:
        split = _plain_line_split(lower)
        if split is None:
            return floor_tags
        fresh = [source for part in split for source in argv._shell_payload_sources(part)]
        return (floor_tags - {ungated}).union(
            *(
                argv._git_publish_floor_tags(source, posix_shell, posix_shell_only)
                for source in fresh
                if argv._is_git_publish(source)
            )
        )
    except Exception as exc:  # keep the refusal read before
        return unread(exc, floor_tags)

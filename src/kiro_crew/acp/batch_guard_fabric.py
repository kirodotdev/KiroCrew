"""Runtime Fabric on, the batch write guard reads a call once, not once per frame.

The engine says one call several times over: its ``tool_call``, its permission request and
each ``tool_call_update`` carry the whole command and arguments. The batch member of a call
keeps what it was last read from (``_Member.reading``), and a later frame that says the same
is not read: reading it again would change nothing. The reading is the member's own, so it
goes when the member does, with its batch.

The tables, the window and every rule stay in ``batch_guard`` and ``batch_guard_tokens``,
which ask here only while the switch is on.
"""

from __future__ import annotations

import re
from typing import Any

from kiro_crew.acp import batch_guard as guard
from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key


def _said(window: guard.BatchWindow, event: Any, edit: bool) -> tuple[tuple[Any, ...], str, str]:
    """All that the reading of *event* depends on, then its command and argument text.

    The two texts are in it by their bounded keys, so a member holds no long text; *edit*
    (the text is a file write's) and whether tokens are collected now decide how the
    arguments are read. A call that is no shell command is classified here, by look-ups."""
    shell = guard._is_shell_call(event)
    command = guard._command_of(event) if shell else ""
    text = guard._input_text(event)
    named = None if shell else (guard.classify(event), guard.is_creator(event))
    said = (named, liveness_key(command), liveness_key(text), edit, window._feeding)
    return said, command, text


def _classed(said: tuple[Any, ...], command: str) -> tuple[str, bool]:
    """``(classify, is_creator)`` of the event behind *said*."""
    if said[0] is not None:
        return said[0]
    klass = guard.classify_command(command)
    return klass, klass == guard.WRITE and guard._shell_creates(command)


def _keep(window: guard.BatchWindow, call_id: str, said: tuple[Any, ...], klass: str) -> None:
    member = window._members.get(liveness_key(call_id))
    if member is not None:
        member.reading = (said, klass)


def dispatched(window: guard.BatchWindow, call_id: str, event: Any) -> None:
    """Record a ``tool_call`` frame, as ``batch_guard.note_dispatched`` does."""
    edit = guard.is_file_edit(event)
    said, command, text = _said(window, event, edit)
    klass, creator = _classed(said, command)
    paths = guard._edit_paths(event) if edit else frozenset()
    window.dispatched(call_id, klass, command, text=text, creator=creator, edit=edit, paths=paths)
    _keep(window, call_id, said, klass)


def refresh(window: guard.BatchWindow, call_id: str, event: Any) -> str:
    """Update a held member from a later frame of its call, unless the frame says what the
    member was last read from. Returns the class of *event* itself, which the member may not
    have taken (a frame that names no tool has none)."""
    member = window._members.get(liveness_key(call_id))
    said, command, text = _said(window, event, member is not None and member.edit)
    if member is not None and member.reading is not None and member.reading[0] == said:
        return member.reading[1]
    klass, creator = _classed(said, command)
    window.refresh(call_id, klass, command, text=text, creator=creator)
    _keep(window, call_id, said, klass)
    return klass


#: What every token holds: seven hex characters in a row (a sha, an item or artifact id, a
#: long number), or a digit right behind a joiner (``#45``, ``pull/45``, ``chat-1-2``).
_TOKEN_MARK = re.compile(r"[0-9a-fA-F]{7}|[-/#][0-9]").search


def token_text(text: str) -> str:
    """*text* without the words that can hold no token, for ``batch_guard_tokens._pieces``
    to split: most of an output is plain words, and only what is left is read character by
    character. No token is letters alone, so such a word is not searched either."""
    return " ".join([w for w in text.split() if not w.isalpha() and _TOKEN_MARK(w)])

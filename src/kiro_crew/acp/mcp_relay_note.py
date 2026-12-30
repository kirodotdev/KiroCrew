"""How a chat learns that Crew's relay answered in place of an MCP server.

The harness is told of a server with no tools, which is no failure to it, and says nothing.
So the relay (:mod:`kiro_crew.acp.mcp_relay_run`) leaves its reason in the harness process's
private scratch directory before it answers, and the session's start reads it
(:func:`record_stand_ins`): each such server is a failed one on the session's MCP report, and
the chat gets the row that names a server Kiro Crew started it without.

The launch names the directory in :data:`NOTES_ENV`, and the file's name follows from the
server's name and the session alone (:func:`note_name`). The relay is told that name in its
options and the reader works it out again, so nothing a server's entry sets moves either.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_MCP_FAILURE_ENDS_START,
    ACP_BACKENDS_MCP_FAILURE_ENDS_TURN,
    ACP_BACKENDS_MCP_SILENCE_HOLDS_START,
)

if TYPE_CHECKING:
    from kiro_crew.acp.mcp_session_report import McpSessionReport

logger = logging.getLogger(__name__)

#: Names the directory, in the environment of a harness whose servers may be stood in for
#: (:func:`kiro_crew.acp.launch.launch`).
NOTES_ENV = "KIROCREW_MCP_RELAY_NOTES"
#: The harnesses a relay may stand in for a server of: their launch names the directory
#: and their session's start reads it.
STAND_IN_BACKENDS = (
    ACP_BACKENDS_MCP_FAILURE_ENDS_START
    | ACP_BACKENDS_MCP_FAILURE_ENDS_TURN
    | ACP_BACKENDS_MCP_SILENCE_HOLDS_START
)
_NOTE_CAP = 4096


def note_name(server: str, session: str = "") -> str:
    """The file a relay in front of *server* leaves its note in.

    *session* keeps apart the sessions that share one harness process, and so its directory.
    """
    digest = hashlib.sha256(f"{session}\0{server}".encode()).hexdigest()[:24]
    return f"kirocrew_mcp_down_{digest}.json"


def note_path(env: dict[str, str], options: Mapping[str, Any]) -> Path | None:
    """Where a relay with this environment and *options* leaves its note, or ``None``.

    :data:`NOTES_ENV` leaves *env*, which the server gets.
    """
    folder, name = env.pop(NOTES_ENV, ""), options.get("note")
    return Path(folder) / name if folder and isinstance(name, str) else None


def leave_note(path: Path | None, reason: str) -> None:
    """Say in *path* why its server was given up on. A note that cannot be left is not."""
    if path is None:
        return
    # Here, not at the top: a relay whose server answers never needs it.
    from kiro_crew.atomic_write import replace_with_retry

    with suppress(OSError):
        fd, tmp = tempfile.mkstemp(prefix="kirocrew_mcp_", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(reason, handle)
        replace_with_retry(tmp, path)


def clear_note(path: Path | None) -> None:
    """Remove what an earlier start of the same server left in *path*."""
    if path is not None:
        with suppress(OSError):
            path.unlink()


def take_json(path: Path, cap: int) -> Any:
    """The JSON in *path*, which is removed; ``None`` when it cannot be read. Blocking.

    Claimed by a rename first, so a file written while this runs is left for the next read.
    Other agents of the session tree can write to its scratch directory: a FIFO there must
    not hang the session start, so the open never blocks and only a file is read.
    """
    from kiro_crew.atomic_write import replace_with_retry

    claimed = path.with_name(f"{path.name}.read")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        replace_with_retry(path, claimed)
    except OSError:
        return None
    try:
        fd = os.open(claimed, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            raw = os.read(fd, cap)
        finally:
            os.close(fd)
        return json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        with suppress(OSError):
            claimed.unlink()


def take_notes(
    folder: str | Path | None, elements: Iterable[Any], session: str = ""
) -> dict[str, str]:
    """``{server: reason}`` for each of *elements* whose relay left a note. Blocking.

    Only :func:`note_name`'s files are looked for: this runs in the gateway and removes what
    it reads, so no path may come from an element, whose ``env`` is the user's or a store's.
    A process that shares the directory may have written the note, so its text is cleaned.
    """
    # Here, not at the top: every relay process imports this module, and none reads a note.
    from kiro_crew.acp.mcp_session_report import sanitize_sink_text

    found: dict[str, str] = {}
    for element in elements if folder else ():
        name = element.get("name") if isinstance(element, dict) else None
        if not isinstance(name, str):
            continue
        reason = take_json(Path(str(folder)) / note_name(name, session), _NOTE_CAP)
        if isinstance(reason, str):
            found[name] = sanitize_sink_text(reason, _NOTE_CAP)
    return found


async def record_stand_ins(
    report: McpSessionReport,
    folder: Path | None,
    elements: Iterable[Any],
    session: str = "",
    *,
    late: bool = False,
) -> None:
    """Record on *report* each server of *elements* a relay stood in for at the start.

    *elements* are the session's MCP array, *session* what its relays were told it by
    (``relay_elements``) and *folder* its harness process's scratch directory. Runs once the
    session exists, and *late* when the first turn starts to answer: Copilot opens the session
    at once and holds that turn until its servers are there.
    """
    notes = await asyncio.to_thread(take_notes, folder, elements, session)
    for name, reason in notes.items():
        logger.warning("MCP server %r has no tools in this session: it %s", name, reason)
    if late:
        report.record_pruned_late(notes)
        return
    for name, reason in notes.items():
        report.record_pruned(name, reason)

"""A Claude turn that ended while background agents' tool calls were still running.

claude-agent-acp answers ``session/prompt`` with ``-32603`` and
``data.errorKind: "incomplete_tool_call"`` when a turn reaches ``end_turn`` while
tool calls it counts as the turn's own have no result. A background or Workflow
agent's call that reaches the adapter's ``canUseTool`` before the agent's task is
registered is sent on the root session with no ``parentToolUseId`` and counted as
one of them, although its result goes to the agent's own transcript and never to
the turn. The error then names calls the turn never made, after its answer was
delivered whole; read as a plain error, it would show a finished turn as failed and
interrupted.

Claude Code keeps each subagent's transcript under the session's own directory,
``<config dir>/projects/<project>/<sid>/subagents/``. ``_prompt_loop`` asks
:func:`settle_background_only` about every prompt error on the claude backend: it
reads the ids out of the adapter's sentence and answers an ``end_turn`` completion
when every one of them is a ``tool_use`` in one of those transcripts. An id found
nowhere there, the parent's own unfinished call included, keeps the error. The read
is off the event loop, streams each transcript whole, newest first, stops once every
id is found, and stops at ``_MAX_SCAN_BYTES`` read in all.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import os
import re
import stat
import string
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Iterable, Iterator

from kiro_crew.acp.types import STOP_REASON_END_TURN, JsonRpcMessage
from kiro_crew.agent_sdk.claude_transcripts import claude_session_dir

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

__all__ = [
    "background_agent_tool_calls",
    "incomplete_tool_call_ids",
    "newest_transcripts",
    "open_transcript",
    "settle_background_only",
]

logger = logging.getLogger(__name__)

_JSONRPC_INTERNAL_ERROR = -32603
#: The ``data.errorKind`` the adapter builds for this error.
_INCOMPLETE_TOOL_CALL_KIND = "incomplete_tool_call"
#: The adapter's sentence, read whole: the optional prefix
#: ``RequestError.internalError`` adds, then the lead-in, then the ids it names,
#: each ``toolu_`` plus ASCII letters, digits and underscores, joined by ``", "``.
_INTERNAL_ERROR_PREFIX = "Internal error: "
_INCOMPLETE_TOOL_CALL_LEAD = "Claude ended the turn without returning results for tool calls: "
_TOOL_USE_ID_PREFIX = "toolu_"
_TOOL_USE_ID_CHARS = frozenset(string.ascii_letters + string.digits + "_")
_ID_SEPARATOR = ", "
#: How many ``.jsonl`` files of a session's subagents are read, the newest first, and
#: how many directory entries, files and directories alike, the listing looks at.
_MAX_LISTED = 1024
_MAX_WALKED = 16 * _MAX_LISTED
#: The most bytes read across a session's transcripts for one error. A long-running
#: agent's call can sit anywhere in its file, so each file is read from its start; an
#: id not found within this keeps the error. An error naming a call of the turn's own
#: is never settled, so it reads up to this much before it is raised.
_MAX_SCAN_BYTES = 256 << 20
#: The longest row read whole. A longer one is passed over, its bytes still counted.
_MAX_ROW_BYTES = 16 << 20
#: Rows worth parsing name a ``tool_use`` block and one of the ids.
_TOOL_USE_MARK = b'"tool_use"'
_TOOL_USE_ID_RE = re.compile(rb"toolu_[A-Za-z0-9_]+")
#: How many ids the settled turn's log line names.
_LOGGED_IDS = 8


def incomplete_tool_call_ids(error: object) -> tuple[str, ...]:
    """The tool call ids an ``incomplete_tool_call`` prompt error names, or ``()``.

    Structural, as the adapter builds it: code ``-32603`` and a ``data`` mapping whose
    ``errorKind`` is the kind. The sentence alone, or a ``data`` string, never
    matches. The ids are read from the adapter's own sentence, matched whole.
    """
    if not isinstance(error, dict) or error.get("code") != _JSONRPC_INTERNAL_ERROR:
        return ()
    data = error.get("data")
    if not isinstance(data, dict) or data.get("errorKind") != _INCOMPLETE_TOOL_CALL_KIND:
        return ()
    message = error.get("message")
    if not isinstance(message, str):
        return ()
    sentence = message.strip().removeprefix(_INTERNAL_ERROR_PREFIX)
    if not sentence.startswith(_INCOMPLETE_TOOL_CALL_LEAD):
        return ()
    listed = sentence[len(_INCOMPLETE_TOOL_CALL_LEAD) :].split(_ID_SEPARATOR)
    if not all(_is_tool_use_id(call_id) for call_id in listed):
        return ()
    return tuple(dict.fromkeys(listed))


def _is_tool_use_id(value: str) -> bool:
    """Whether *value* is ``toolu_`` followed by one or more ``_TOOL_USE_ID_CHARS``."""
    if not value.startswith(_TOOL_USE_ID_PREFIX):
        return False
    rest = value[len(_TOOL_USE_ID_PREFIX) :]
    return bool(rest) and _TOOL_USE_ID_CHARS.issuperset(rest)


def _is_real_dir(path: Path) -> bool:
    """Whether *path* is a directory and not a symlink to one."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def newest_transcripts(
    session_dir: Path, *, workflow_agents: bool = False
) -> list[tuple[float, str, int]]:
    """The ``_MAX_LISTED`` newest regular ``.jsonl`` files under ``<session_dir>/subagents``,
    each as its mtime, path and size, newest first.

    With *workflow_agents*, only the transcripts of Workflow agents count,
    ``subagents/workflows/<run>/agent-<id>.jsonl``. The walk then starts at ``workflows``
    and goes no deeper than a run, so an ordinary subagent's file uses up neither bound.

    No symlink is followed: nothing is listed when the session directory, or one from it
    down to where the walk starts, is a link, and a linked entry below is passed over. The
    walk stops after the directory that takes it past ``_MAX_WALKED`` entries.
    """
    directory = session_dir / "subagents"
    if not (_is_real_dir(session_dir) and _is_real_dir(directory)):
        return []
    if workflow_agents:
        directory = directory / "workflows"
        if not _is_real_dir(directory):
            return []
    top = str(directory)
    listed: list[tuple[float, str, int]] = []
    walked = 0
    for dirpath, dirnames, filenames in os.walk(top):
        walked += len(dirnames) + len(filenames)
        if workflow_agents and dirpath != top:
            dirnames.clear()
        for name in filenames:
            if not name.endswith(".jsonl"):
                continue
            if workflow_agents and (dirpath == top or not name.startswith("agent-")):
                continue
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                listed.append((info.st_mtime, path, info.st_size))
        if walked >= _MAX_WALKED:
            break
    return heapq.nlargest(_MAX_LISTED, listed)


def open_transcript(path: str) -> BinaryIO | None:
    """*path* open for reading, or ``None`` when it cannot be or is no regular file.

    Opened non-blocking and without following a symlink, so nothing at the path can
    hold the read.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        handle = os.fdopen(os.open(path, flags), "rb")
    except OSError:
        return None
    try:
        if stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return handle
    except OSError:
        pass
    handle.close()
    return None


def _whole_rows(handle: BinaryIO, budget: int) -> Iterator[bytes]:
    """Each newline-ended row of *handle* of at most ``_MAX_ROW_BYTES``, until *budget*
    bytes are read.

    A longer row is passed over to its end. A row the end of the file or the budget
    cuts, the one still being written among them, is never yielded.
    """
    used = 0
    long_row = False
    while used < budget:
        line = handle.readline(min(_MAX_ROW_BYTES + 1, budget - used))
        used += len(line)
        if not line.endswith(b"\n"):
            if len(line) <= _MAX_ROW_BYTES:
                return
            long_row = True
        elif long_row:
            long_row = False
        else:
            yield line


def _scan_transcript(path: str, wanted: dict[bytes, str], found: set[str], budget: int) -> int:
    """Add to *found* the ids of *wanted* that rows of *path* hold as ``tool_use``.

    Reads the file from its start and stops once every id is found or *budget* bytes
    are read; returns the bytes read. A file :func:`open_transcript` does not open
    reads nothing. *wanted* maps each id's bytes to the id.
    """
    handle = open_transcript(path)
    if handle is None:
        return 0
    with handle:
        try:
            for row in _whole_rows(handle, budget):
                if _TOOL_USE_MARK not in row:
                    continue
                hits = {wanted[m] for m in _TOOL_USE_ID_RE.findall(row) if m in wanted}
                if hits <= found:
                    continue
                try:
                    parsed = json.loads(row)
                except (ValueError, RecursionError):
                    continue
                found.update(hits.intersection(_tool_use_ids(parsed)))
                if len(found) == len(wanted):
                    break
        except OSError:
            pass
        try:
            return handle.tell()
        except OSError:
            # How much was read is not known: count the budget spent.
            return budget


def _tool_use_ids(row: Any) -> Iterable[str]:
    """The ``tool_use`` ids of one transcript row's message content."""
    message = row.get("message") if isinstance(row, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return ()
    return [
        block["id"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "tool_use"
        and isinstance(block.get("id"), str)
    ]


def background_agent_tool_calls(session_id: str, cwd: str, ids: Iterable[str]) -> frozenset[str]:
    """The ids among *ids* that a subagent's transcript of the session holds as its ``tool_use``.

    Blocking file reads: call it off the event loop. A session directory that cannot
    be spelled, or no subagent transcript, finds nothing.
    """
    wanted = {call.encode(): call for call in ids}
    session_dir = claude_session_dir(session_id, cwd)
    if not wanted or session_dir is None:
        return frozenset()
    found: set[str] = set()
    budget = _MAX_SCAN_BYTES
    for _mtime, path, _size in newest_transcripts(session_dir):
        budget -= _scan_transcript(path, wanted, found, budget)
        if len(found) == len(wanted) or budget <= 0:
            break
    return frozenset(found)


async def settle_background_only(client: AcpClient, msg: JsonRpcMessage) -> JsonRpcMessage | None:
    """An ``end_turn`` answer for an error that names only background agents' calls, or ``None``.

    ``None`` keeps the error: it is not ``incomplete_tool_call``, or any id it names
    is not found in a subagent's transcript of this session.
    """
    ids = incomplete_tool_call_ids(msg.error)
    if not ids:
        return None
    session_id = client._session_id or ""
    cwd = str(getattr(client, "_work_dir", "") or "")
    found = await asyncio.to_thread(background_agent_tool_calls, session_id, cwd, ids)
    if len(found) != len(ids):
        return None
    logger.info(
        "claude session %s ended its turn with %d background agent tool call(s) still "
        "running (%s%s); the turn is complete",
        session_id,
        len(ids),
        ", ".join(ids[:_LOGGED_IDS]),
        ", ..." if len(ids) > _LOGGED_IDS else "",
    )
    return JsonRpcMessage(id=msg.id, result={"stopReason": STOP_REASON_END_TURN})

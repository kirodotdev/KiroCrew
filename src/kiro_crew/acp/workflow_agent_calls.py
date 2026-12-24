"""The results of a Workflow agent's tool calls, read from the agent's own transcript.

Claude Code asks permission for a Workflow agent's tool call through the adapter's
``canUseTool``, and claude-agent-acp then sends the call on the root session, naming no
parent (``ensureToolCallEmitted``: a workflow agent "has no ``parentToolUseId``"). Its
result never comes: "a workflow agent's tool_result never streams on the root query"
(0.115.0 ``v1/acp-agent.js``). Left there, the call's row runs until the turn ends, a
steer held behind an open call waits as long, and the stale-turn gate stays off.

Claude Code does write the result, to the agent's transcript,
``<config dir>/projects/<project>/<sid>/subagents/workflows/<run>/agent-<id>.jsonl``.
While a session has a Workflow run and a call with no result, :func:`next_frame`, which
both turn loops read their frames through, looks there every :data:`POLL_SECS` and hands
each result it finds to the loop as the ``tool_call_update`` the adapter does not send.
The loop then treats it as any other result: it closes the row, the open call and its
timers, fires the hooks and writes the audit row.

The prompt's answer ends the turn, so a result already written is delivered before it:
:func:`next_frame` puts the answer back at the front of the reader's input, looks once
more, and reads it again after what that look found.

A result can be written before its call's frame is read. It is not lost to the read
position: where its row is goes into a bounded index, which the next look after the
call opens reads it from.

The result's frame is stamped as a child's (``_meta.claudeCode.parentToolUseId``, a
value that names no Agent call), so a session directive in the result is refused and the
batch guard does not count the call as the parent's.

Only the calls a turn showed are looked for, by exact id, so a call of the parent's own
is never settled here: its result is in the parent's transcript, which is not read.

The same look learns which calls are an agent's, from the ``tool_use`` rows it passes.
:mod:`kiro_crew.acp.workflow_steer` decides with it whether a person's message can go to
Claude now, and :func:`next_frame` acts on that: it releases a held steer, and ends an
agent-started turn a message waits for.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew.acp import workflow_steer
from kiro_crew.acp.claude_background_calls import (
    newest_transcripts,
    open_transcript,
    tool_use_ids,
)
from kiro_crew.acp.native_child_stamp import parent_tool_use
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    TERMINAL_TOOL_STATUSES,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.acp.workflow_steer import MAX_CALL_ID_BYTES
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_RAW_SDK_TASKS
from kiro_crew.agent_sdk.claude_transcripts import claude_session_dir

logger = logging.getLogger("kiro_crew.acp.client")

#: How often the transcripts are looked at while a call has no result.
POLL_SECS = 1.0
#: Calls watched per session. Past it the oldest is dropped, and its row says so.
MAX_OPEN_CALLS = 1024
#: Results indexed per session whose call has not opened, the oldest written dropped
#: first. Most are of calls no turn shows, so an entry is a place in a file and holds no
#: text. A dropped one is counted (:class:`_LeftOut`), and its call's row stays open.
MAX_UNMATCHED = 4096
#: The most read in one look, over all transcripts, the newest first. The next look reads
#: on where it stopped. One row longer than this is passed over and counted.
MAX_LOOK_BYTES = 16 << 20
#: The newest Workflow transcripts one look considers, and keeps a read position for. The
#: listed ones beyond are counted.
MAX_FILES = 256
#: What a frame made here is stamped with, before the agent's id.
AGENT_STAMP = "workflow-agent:"
_RESULT_MARK = b'"tool_result"'
_USE_MARK = b'"tool_use"'
_RESULT_ID_RE = re.compile(rb'"tool_use_id"\s*:\s*"([^"\\]{1,%d})"' % MAX_CALL_ID_BYTES)
#: Every how many calls, results or files left out the log says so again, after the first.
_OVERFLOW_LOG_EVERY = 100


class _RowAt(NamedTuple):
    """Where one transcript row is."""

    path: str
    start: int
    length: int
    #: When its transcript was last written, as listed for the look that read it.
    written: float


class _LeftOut(NamedTuple):
    """What the bounds on the transcripts left out."""

    #: Results dropped at :data:`MAX_UNMATCHED`.
    results: int = 0
    #: Transcripts beyond the :data:`MAX_FILES` newest; per session, the most in one look.
    files: int = 0
    #: Reads of :data:`MAX_LOOK_BYTES` that held no whole row.
    rows: int = 0


@dataclass
class _Seen:
    """What one look learns beside the results."""

    #: The ids of the calls made in the rows it read.
    uses: set[str] = field(default_factory=set)
    left_out: _LeftOut = _LeftOut()


@dataclass
class WorkflowAgentCalls:
    """A session's calls with no result yet, and how far each transcript was read.

    An id kept here is at most :data:`MAX_CALL_ID_BYTES`. A path is one the listing could
    stat, so the system's own path limit bounds it.
    """

    #: The calls with no result yet, oldest first.
    open: OrderedDict[str, None] = field(default_factory=OrderedDict)
    #: How far each of the :data:`MAX_FILES` newest transcripts was read.
    offsets: dict[str, int] = field(default_factory=dict)
    #: Tool call id -> the row of a result read while no such call was open.
    unmatched: dict[str, _RowAt] = field(default_factory=dict)
    #: Frames made here and not handed to the loop yet. No frame is read and no look made
    #: while one waits, so these are one look's results, whose text comes from at most
    #: :data:`MAX_LOOK_BYTES` of rows, or the one frame an untracked call makes.
    ready: deque[JsonRpcMessage] = field(default_factory=deque)
    next_poll: float = 0.0
    #: The response put back while the look before it ran; it is not looked for twice. It
    #: is the reader's own frame, let go at the next read.
    answer: JsonRpcMessage | None = None
    #: Calls not tracked: dropped at :data:`MAX_OPEN_CALLS`, or refused for a long id.
    overflowed: int = 0
    #: What this session's looks left out.
    left_out: _LeftOut = _LeftOut()
    #: Whose calls these are, and the message that waits on them.
    steer: workflow_steer.WorkflowSteer = field(default_factory=workflow_steer.WorkflowSteer)


@dataclass(frozen=True)
class _Result:
    tool_call_id: str
    agent: str
    failed: bool
    text: str


def _untracked(calls: WorkflowAgentCalls, session_id: str, call_id: str, why: str) -> None:
    """Count and log a call whose result is not looked for, and tell its row *why*."""
    calls.overflowed += 1
    if calls.overflowed % _OVERFLOW_LOG_EVERY == 1:
        logger.warning(
            "session %s: %d tool call(s) with no result no longer tracked "
            "(over %d open, or an id over %d bytes)",
            session_id,
            calls.overflowed,
            MAX_OPEN_CALLS,
            MAX_CALL_ID_BYTES,
        )
    calls.ready.append(_untracked_frame(session_id, call_id, why))


def _note_left_out(calls: WorkflowAgentCalls, session_id: str, look: _LeftOut) -> None:
    """Count what one *look* left out. The log says it at the first and then every
    :data:`_OVERFLOW_LOG_EVERY`, at most once per look."""
    before = calls.left_out
    now = _LeftOut(
        before.results + look.results, max(before.files, look.files), before.rows + look.rows
    )
    calls.left_out = now
    if any(
        new > old and (not old or new // _OVERFLOW_LOG_EVERY > old // _OVERFLOW_LOG_EVERY)
        for old, new in zip(before, now, strict=True)
    ):
        logger.warning(
            "session %s: Workflow agents' results may be missed: %d result(s) over the %d kept, "
            "%d transcript(s) beyond the %d newest, %d read(s) of a row over %d bytes",
            session_id,
            now.results,
            MAX_UNMATCHED,
            now.files,
            MAX_FILES,
            now.rows,
            MAX_LOOK_BYTES,
        )


def note_frame(calls: WorkflowAgentCalls, session_id: str, msg: JsonRpcMessage) -> None:
    """Record the call *msg* opens on the root session, or forget the one it ends.

    A call stamped with an Agent call, or named on another session, is a subagent's, whose
    results the adapter sends.
    A call opened past the bound drops the oldest, and one whose id is too long is not
    recorded; the row of either is told.
    """
    if msg.method != METHOD_SESSION_UPDATE or not isinstance(msg.params, dict):
        return
    update = msg.params.get("update")
    if not isinstance(update, dict):
        return
    kind, call_id = update.get("sessionUpdate"), update.get("toolCallId")
    if kind not in (UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE):
        return
    if not isinstance(call_id, str) or not call_id:
        return
    status = update.get("status")
    ended = isinstance(status, str) and status in TERMINAL_TOOL_STATUSES
    if ended or parent_tool_use(update) or msg.params.get("sessionId") != session_id:
        calls.open.pop(call_id, None)
    elif kind == UPDATE_TOOL_CALL:
        if len(call_id.encode("utf-8", "surrogatepass")) > MAX_CALL_ID_BYTES:
            _untracked(calls, session_id, call_id, "its id is too long")
            return
        calls.open.setdefault(call_id, None)
        if len(calls.open) > MAX_OPEN_CALLS:
            dropped, _ = calls.open.popitem(last=False)
            _untracked(calls, session_id, dropped, "too many calls are open")


def _result_text(content: Any) -> str:
    """The text of a ``tool_result`` block's content; other blocks (an image) add none."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


def _row_results(row: bytes, wanted: Collection[str], agent: str) -> list[_Result]:
    """The results of *wanted* calls one transcript row holds."""
    try:
        parsed = json.loads(row)
    except (ValueError, RecursionError):
        return []
    message = parsed.get("message") if isinstance(parsed, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    found = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_result":
            continue
        call_id = block.get("tool_use_id")
        if isinstance(call_id, str) and call_id in wanted:
            failed = block.get("is_error") is True
            found.append(_Result(call_id, agent, failed, _result_text(block.get("content"))))
    return found


def _row_uses(row: bytes) -> Collection[str]:
    """The ids of the calls one transcript row makes."""
    try:
        return list(tool_use_ids(json.loads(row)))
    except (ValueError, RecursionError):
        return []


def _agent_id(path: str) -> str:
    return os.path.basename(path)[len("agent-") : -len(".jsonl")]


def _read_at(at: _RowAt) -> bytes:
    """The bytes at *at*, or none when the file does not open."""
    handle = open_transcript(at.path)
    if handle is None:
        return b""
    with handle:
        handle.seek(at.start)
        return handle.read(at.length)


def _newest(rows: dict[str, _RowAt]) -> dict[str, _RowAt]:
    """The :data:`MAX_UNMATCHED` of *rows* written last. An old transcript can be read
    after a newer one, so the order they were read in does not tell."""
    if len(rows) <= MAX_UNMATCHED:
        return rows
    return dict(sorted(rows.items(), key=lambda item: item[1].written)[-MAX_UNMATCHED:])


def find_results(
    session_dir: Path,
    wanted: Collection[str],
    offsets: dict[str, int],
    known: dict[str, _RowAt] | None = None,
    seen: _Seen | None = None,
) -> tuple[list[_Result], dict[str, int], dict[str, _RowAt]]:
    """The results the session's Workflow transcripts hold for *wanted* calls, how far
    each transcript is read now, and where the results of other calls are.

    *known* is where an earlier look saw the results of some *wanted* calls; one not read
    this time is returned with those of the other calls, to be tried again. The positions
    returned replace *offsets*: they cover the :data:`MAX_FILES` newest transcripts, those
    not read this time included, so one that grows again is read on from where it was
    left. Only whole rows are read, at most :data:`MAX_LOOK_BYTES` in all and the newest
    transcript first, so old ones keep no new result waiting. The rest is left for the
    next look, as is a row still being written. *seen* takes the ids of the calls made in
    the rows read now, and what the bounds left out. Blocking file reads: call it off the
    event loop.
    """
    seen = seen or _Seen()
    dropped = long_rows = 0
    results: list[_Result] = []
    read_to: dict[str, int] = {}
    unmatched: dict[str, _RowAt] = {}
    room = MAX_LOOK_BYTES
    listed = newest_transcripts(session_dir, workflow_agents=True)
    paths = {path for _mtime, path, _size in listed}
    for call_id, at in (known or {}).items():
        if at.path not in paths:
            continue
        if at.length > room:
            unmatched[call_id] = at
            continue
        room -= at.length
        try:
            results.extend(_row_results(_read_at(at), {call_id}, _agent_id(at.path)))
        except OSError:
            unmatched[call_id] = at
    for mtime, path, size in listed[:MAX_FILES]:
        start = offsets.get(path, 0)
        if size < start:
            start = 0
        read_to[path] = start
        length = min(size - start, room)
        if not length:
            continue
        try:
            data = _read_at(_RowAt(path, start, length, mtime))
        except OSError:
            continue
        room -= len(data)
        end = data.rfind(b"\n") + 1
        if not end and len(data) == MAX_LOOK_BYTES:
            # One row longer than a look: what is left of it parses as no row.
            read_to[path] = start + len(data)
            long_rows += 1
            continue
        read_to[path] = start + end
        for row in data[:end].split(b"\n"):
            at = _RowAt(path, start, len(row), mtime)
            start += len(row) + 1
            if _USE_MARK in row:
                seen.uses.update(_row_uses(row))
            if _RESULT_MARK not in row:
                continue
            ids = {found.decode("utf-8", "replace") for found in _RESULT_ID_RE.findall(row)}
            if not ids.isdisjoint(wanted):
                results.extend(_row_results(row, wanted, _agent_id(path)))
            for call_id in ids.difference(wanted):
                unmatched[call_id] = at
        found_rows = len(unmatched)
        unmatched = _newest(unmatched)
        dropped += found_rows - len(unmatched)
    seen.left_out = _LeftOut(dropped, max(0, len(listed) - MAX_FILES), long_rows)
    return results, read_to, unmatched


def _frame(session_id: str, result: _Result) -> JsonRpcMessage:
    update: dict[str, Any] = {
        "sessionUpdate": UPDATE_TOOL_CALL_UPDATE,
        "toolCallId": result.tool_call_id,
        "status": "failed" if result.failed else "completed",
        "_meta": {"claudeCode": {"parentToolUseId": f"{AGENT_STAMP}{result.agent}"}},
    }
    if result.text:
        update["content"] = [{"type": "content", "content": {"type": "text", "text": result.text}}]
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": session_id, "update": update}
    )


def _untracked_frame(session_id: str, call_id: str, why: str) -> JsonRpcMessage:
    """What the row of a call whose result is not looked for is told.

    Its outcome is unknown, so the status ends nothing. It is not stamped as a child's:
    the call can be the parent's own, whose result still comes.
    """
    text = f"Kiro Crew no longer tracks this call's result: {why}. The call may have finished."
    update = {
        "sessionUpdate": UPDATE_TOOL_CALL_UPDATE,
        "toolCallId": call_id,
        "status": "in_progress",
        "content": [{"type": "content", "content": {"type": "text", "text": text}}],
    }
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": session_id, "update": update}
    )


def _work_dir(reader: Any) -> str:
    """The session's working directory: the client's own, or on the shared runtime the
    one its harness state holds."""
    own = getattr(reader, "_work_dir", None)
    if own is None:
        states = getattr(getattr(reader, "_runtime", None), "_session_harness_states", None) or {}
        own = getattr(states.get(reader._session_id), "_work_dir", None)
    return str(own or "")


def _find_in_session(
    session_id: str,
    cwd: str,
    wanted: Collection[str],
    offsets: dict[str, int],
    known: dict[str, _RowAt],
    seen: _Seen,
) -> tuple[list[_Result], dict[str, int], dict[str, _RowAt]]:
    """:func:`find_results` for a session. Resolving *cwd* blocks too, so it runs here."""
    session_dir = claude_session_dir(session_id, cwd)
    if session_dir is None:
        return [], offsets, {}
    return find_results(session_dir, wanted, offsets, known, seen)


async def _look(reader: Any, calls: WorkflowAgentCalls) -> None:
    """Queue the results written since the last look, and learn which calls are an
    agent's; one that fails does neither."""
    session_id = str(reader._session_id or "")
    known = {call: calls.unmatched[call] for call in calls.open if call in calls.unmatched}
    seen = _Seen()
    try:
        results, calls.offsets, unmatched = await asyncio.to_thread(
            _find_in_session,
            session_id,
            _work_dir(reader),
            {*calls.steer.unproven, *calls.open},
            dict(calls.offsets),
            known,
            seen,
        )
        proven = [*seen.uses, *(result.tool_call_id for result in results)]
        workflow_steer.prove(calls.steer, proven, calls.open)
        # A known row was read once: one that held no result takes no room of a later look.
        kept = {call: at for call, at in calls.unmatched.items() if call not in known}
        merged = {**kept, **unmatched}
        calls.unmatched = _newest(merged)
        dropped = len(merged) - len(calls.unmatched)
        look = seen.left_out._replace(results=seen.left_out.results + dropped)
        _note_left_out(calls, session_id, look)
        for result in results:
            if result.tool_call_id in calls.open:
                del calls.open[result.tool_call_id]
                calls.unmatched.pop(result.tool_call_id, None)
                calls.ready.append(_frame(session_id, result))
    except Exception:
        logger.debug("reading Workflow agents' results failed", exc_info=True)
    calls.next_poll = time.monotonic() + POLL_SECS


def _ran_workflow(reader: Any) -> bool:
    return any(record.workflow is not None for record in reader._raw_sdk.tasks.values())


def _works_for_message(reader: Any) -> bool:
    """Whether a waiting message may end the agent-started turn *reader* reads.

    A turn that saw a background Agent: only while an Agent or a Workflow still runs. Once
    the last one ended, Claude is about to answer their results, and says nothing until it
    does. Any other such turn: in a session that ran a Workflow.
    """
    if workflow_steer.running_children(reader):
        return True
    if not reader._native_child_turn:
        return _ran_workflow(reader)
    return any(
        record.workflow is not None and not record.ended
        for record in reader._raw_sdk.tasks.values()
    )


async def _close_stopped(reader: Any, calls: WorkflowAgentCalls) -> None:
    """Queue the end of each call a stopped agent left with no result.

    A result can be written after the last look, so one more look comes first.
    """
    if not workflow_steer.unanswered(reader, calls.steer, list(calls.open)):
        return
    await _look(reader, calls)
    for call_id in workflow_steer.unanswered(reader, calls.steer, list(calls.open)):
        calls.open.pop(call_id, None)
        result = _Result(call_id, "", True, "Stopped before it returned a result.")
        calls.ready.append(_frame(str(reader._session_id or ""), result))


def _put_back(reader: Any, msg: JsonRpcMessage) -> None:
    """Make *msg*, just read, the next frame *reader* reads: the client's buffer or the
    handle's queue has the room it was taken from."""
    buffer = getattr(reader, "_buffer", None)
    if buffer is not None:
        buffer.appendleft(msg)
        return
    queue = reader._queue
    behind = [queue.get_nowait() for _ in range(queue.qsize())]
    for item in (msg, *behind):
        # Not the queue's own ``put_nowait``: ``AgentTurnQueue`` tells its handle about
        # each frame put there, and the handle was told about these.
        asyncio.Queue.put_nowait(queue, item)


async def next_frame(
    reader: Any,
    read: Callable[[float], Awaitable[JsonRpcMessage | None]],
    timeout: float,
    *,
    none_is_silence: bool,
    agent_turn_id: int | None = None,
) -> JsonRpcMessage | None:
    """The next frame of *reader*'s turn: one *read* returns, or a found result.

    *reader* is an ``AcpClient`` or an ``AcpSessionHandle``. ``read(seconds)`` is its own
    read, and ends a silent wait its own way: None with *none_is_silence* (the client),
    else ``asyncio.TimeoutError`` (the handle, whose None says the process died). This
    passes it on once *timeout* is over. While a call waits for its result the wait is
    cut into :data:`POLL_SECS` slices with a look at the transcripts between them; with
    none waiting, *read* gets *timeout* itself, so the loop's idle windows are its own.
    A response read while a call waits is returned after one more look and its results.

    *agent_turn_id* is the id a turn the agent started ends under; None in any other
    turn. In a session that ran a Workflow, or that saw or runs a background Agent, such a
    turn's wait is always cut into slices, and once a person's message waits and only
    agents work in it, or a Stop ended them (``workflow_steer.may_end``), its end is
    returned as soon as nothing more arrives.
    """
    deadline = time.monotonic() + timeout
    remaining = timeout
    while True:
        calls: WorkflowAgentCalls | None = None
        if reader.backend in ACP_BACKENDS_RAW_SDK_TASKS:
            calls = reader._raw_sdk.agent_calls
        agent_turn = False
        watching = calls is not None and bool(calls.open) and _ran_workflow(reader)
        answer = None
        if calls is not None:
            if agent_turn_id is not None and (
                _ran_workflow(reader)
                or reader._native_child_turn
                or workflow_steer.running_children(reader)
            ):
                agent_turn = True
                watching = watching or bool(calls.steer.unproven)
            due = calls.answer is None and time.monotonic() >= calls.next_poll
            if watching and due and not calls.ready:
                await _look(reader, calls)
                remaining = max(0.0, deadline - time.monotonic())
                watching = bool(calls.open)
            workflow_steer.release(reader)
            if agent_turn:
                await workflow_steer.stop_late_children(reader)
                await _close_stopped(reader, calls)
            if calls.ready:
                return calls.ready.popleft()
            answer, calls.answer = calls.answer, None
        ending = (
            agent_turn
            and calls is not None
            and bool(reader._cancelled or _works_for_message(reader))
            and workflow_steer.may_end(reader, calls.steer)
        )
        sliced = (watching or agent_turn) and remaining > POLL_SECS
        wait = POLL_SECS if sliced else remaining
        if ending:
            wait = min(wait, workflow_steer.QUIET_SECS)
        elif (
            agent_turn
            and calls is not None
            and (calls.steer.stopping or calls.steer.stopping_children)
        ):
            sliced = sliced or wait > workflow_steer.STOP_POLL_SECS
            wait = min(wait, workflow_steer.STOP_POLL_SECS)
        started = time.monotonic()
        try:
            msg = await read(wait)
        except asyncio.TimeoutError:
            if ending and calls is not None and workflow_steer.may_end(reader, calls.steer):
                return workflow_steer.end_frame(reader, calls.steer, agent_turn_id or 0)
            if not sliced:
                raise
            remaining = max(0.0, deadline - time.monotonic())
            continue
        if msg is None:
            # Before its time is up, the client's None is its own answer (a blank line,
            # the end of the stream), which the loop acts on.
            silent = none_is_silence and time.monotonic() - started >= wait * 0.9
            if silent and ending and calls is not None:
                if workflow_steer.may_end(reader, calls.steer):
                    return workflow_steer.end_frame(reader, calls.steer, agent_turn_id or 0)
            if silent and sliced:
                remaining = max(0.0, deadline - time.monotonic())
                continue
            return None
        if calls is not None:
            if watching and msg.method is None and msg is not answer:
                # Put back before the look, so a turn cancelled in it loses nothing.
                _put_back(reader, msg)
                calls.answer = msg
                await _look(reader, calls)
                continue
            note_frame(calls, str(reader._session_id or ""), msg)
            if agent_turn_id is not None:
                workflow_steer.note_agent_turn_frame(
                    calls.steer, str(reader._session_id or ""), msg, calls.open
                )
        return msg

"""What each finished call on a run's Subagents card ran with, returned and took.

A Crew-spawned run's card lists one row per call from its ``subagent_tool`` frames
(:mod:`kiro_crew.subagent_manager.card_tool_titles` renames them). When a call reaches
its terminal ``EVENT_TOOL_RESULT`` (``tool_final``, or a status in
``TERMINAL_TOOL_STATUSES``: the test the run's PostToolUse hooks use), the run sends
one ``subagent_tool_result`` frame, ``{tool_call_id, input?, output?, status,
duration_ms}``, and the card attaches it to the row the id names. ``_run_inner_impl``
in ``run_turn`` hands one :class:`CardCalls` every call and permission request, every
``EVENT_TOOL_CALL_UPDATE``, every settled request and every result; it passes them to
the run's :class:`CardToolTitles` and :class:`CardToolResults`, and tells the run
whether a result ends its call.
A native KAS child's finished call (``acp.kas_child_finished``) is not an
``EVENT_TOOL_RESULT``, so it sends nothing. A call still open when the run ends, however
it ends, gets the same row from :func:`close_open_calls`, with status
:data:`TOOL_STATUS_UNKNOWN` and the time it ran until then. A new prompt marks the calls
the last one left unfinished stale (:meth:`CardCalls.new_prompt`): a stale call's own late
result still finishes its row, the first ``tool_call`` or request of the run's own naming
its id starts a call afresh, and the ending closes no stale call. A native child's request
on its own session (``sub_session_id``) lends nothing to the run's rows; one on the run's
own session (``native_child_call``) refines the live record its id names and its approval
restarts that clock, as the run's own request does, and makes no record when the card holds
none (a KAS child's call, which ends by an activity event).

The input is the call's latest non-empty one: claude sends ``rawInput: {}`` on the call
and the real input in a ``tool_call_update``. The duration runs from when the call
starts running, as the main chat's tool clock does: its ``tool_call`` for an
auto-allowed call, its approval for a gated one. ``status`` is the result's terminal
status verbatim, ``completed`` when only ``tool_final`` says it ended. Title and input
are redacted whole, then cut to :data:`INPUT_CHARS`, the result to :data:`OUTPUT_CHARS`,
and a cut field ends in ``…``; the id is redacted as the ``subagent_tool`` frames redact
it, so the card finds its row. An empty field is left out.

The frame reaches the run's subscribed dashboard clients only, never a channel
(``slack/gateway_runtime/subagent_wiring.py``); above its threshold the scale coalescer
holds it, never merged, behind the run's buffered call frame (``subagent_scale.py``). The
same row, with the call's title (``tool``) and ACP kind (``tool_kind``, which the card
derives its collapsed label from), is kept in ``SubagentInfo.tool_calls``
(the newest :data:`KEPT_CALLS`) and, while the run's memory mode is ``persistent`` at
that write, appended as one JSON line to :data:`TOOL_CALLS_FILE` in the run's folder,
off the event loop (the rows of a run's ending in one write, after the last is sent; a
run's writes run one at a time, in the order they started, :func:`_start_record`); a
write that brings the count to :data:`KEPT_CALLS` or past it rewrites the file to the
kept rows instead (counted on the run, so across turns), so a held run's file stays under
twice the rows it is read for. The file goes with the folder. ``GET /api/spawn/{id}`` returns the
kept rows of a run the manager holds, else :func:`read_tool_calls`, as ``tool_calls``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.agent_sdk.capabilities import capabilities_of
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    TERMINAL_TOOL_STATUSES,
)
from kiro_crew.hook_output import bounded_hook_output, join_dropped_output
from kiro_crew.security import redact_and_truncate
from kiro_crew.subagent_manager.card_tool_titles import (
    MAX_CALL_ID_CHARS,
    MAX_LISTED_CALLS,
    CardToolTitles,
)
from kiro_crew.subagent_persistence import _agent_dir, _replace_in_run_folder

logger = logging.getLogger(__name__)

#: Characters of a call's input, and of its result, a row keeps.
INPUT_CHARS = 2_000
OUTPUT_CHARS = 4_000

#: Characters of a call's ACP kind a row keeps. The harness states it; every ACP kind
#: is far shorter, so a longer one is not kept rather than cut.
KIND_CHARS = 32

#: The status of a call still open when its run ended: nothing said how it went. The crew
#: log's constant of this name, not imported: this module loads at gateway boot, which
#: does not load the crew log's storage. Not in ``TERMINAL_TOOL_STATUSES``, which lists
#: what a harness reports.
TOOL_STATUS_UNKNOWN = "unknown"

#: Finished calls a run keeps and reads back: the card's own ``SUBAGENT_TOOL_CALLS_CAP``.
KEPT_CALLS = 50

#: The run folder's record of finished calls, one JSON object per line.
TOOL_CALLS_FILE = "tool_calls.jsonl"

#: Bytes of the record's tail :func:`read_tool_calls` reads: :data:`KEPT_CALLS` rows at
#: their caps, each character at its widest spelling in a JSON line (a 6-byte escape).
MAX_READ_BYTES = KEPT_CALLS * 64 * 1024


def _cut(text: str, cap: int) -> str:
    """*text* redacted whole, then cut to *cap* characters, the last ``…`` when it was cut."""
    kept = redact_and_truncate(text, cap + 1)
    return kept if len(kept) <= cap else kept[: cap - 1] + "…"


@dataclass
class _Call:
    started: float
    #: Whether an earlier prompt left the call open. Its own late result still finishes
    #: its row; the ending closes no such call, and the next ``tool_call`` or request of the
    #: run's own naming its id starts a call afresh.
    stale: bool = False
    title: str = ""
    kind: str = ""
    input: str = ""
    output: str = ""


class CardCalls:
    """What one run's card shows of its calls: each row's title, and each finished call."""

    def __init__(self, client: Any) -> None:
        self._titles, self._results = CardToolTitles(client), CardToolResults(client)

    def note_call(self, event: Any) -> None:
        """A ``tool_call`` or permission request frame: its row's title and its clock.

        A folder round (``AcpEvent.folder_round``) leaves its call's row as it is.
        """
        if getattr(event, "folder_round", False) is True:
            return
        self._titles.note_call(event)
        self._results.note_call(event)

    def new_prompt(self) -> None:
        """A new prompt starts with no call in flight: the last prompt's unfinished calls
        wait for their own late result only."""
        self._results.new_prompt()

    async def refine(self, manager: Any, info: Any, event: Any) -> None:
        """An ``EVENT_TOOL_CALL_UPDATE``: the title that renames the row, and its input."""
        await self._titles.refine(manager, info, event)
        self._results.note_update(event)

    def settled(self, event: Any, approved: bool) -> None:
        """A settled permission request: an approved call's clock starts again."""
        self._results.settled(event, approved)

    def hook_output(self, event: Any) -> str:
        """The output *event*'s PostToolUse hooks get, read before :meth:`finish` lets the
        call go: a result dropped as oversize keeps what its call printed before it."""
        if getattr(event, "tool_output_dropped", False):
            return self._results.output_of(event)
        return event.tool_output or ""

    @staticmethod
    def post_tool_response(event: Any, text: str) -> dict[str, object]:
        """*text* as *event*'s PostToolUse ``tool_response``: a dropped result's notice whole."""
        dropped = bool(getattr(event, "tool_output_dropped", False))
        return bounded_hook_output(text, dropped, (event.tool_output or "") if dropped else "")

    async def finish(self, manager: Any, info: Any, event: Any) -> bool:
        """Whether *event* ends its call; an ending result sends, keeps and records its row.

        A call ends on ``tool_final``, or a status in ``TERMINAL_TOOL_STATUSES``: the run's
        PostToolUse hooks fire on the same test.
        """
        terminal = bool(getattr(event, "tool_final", False)) or (
            getattr(event, "tool_status", None) in TERMINAL_TOOL_STATUSES
        )
        await self._results.finish(manager, info, event, terminal)
        return terminal

    async def close_open(self, manager: Any, info: Any) -> None:
        """The run ended: send, keep and record the row of each call still open."""
        await self._results.close_open(manager, info)


class CardToolResults:
    """One run's calls in flight, and the row each sends and keeps when it finishes."""

    def __init__(self, client: Any) -> None:
        self._refines = capabilities_of(client).refines_tool_call_titles
        self._calls: dict[str, _Call] = {}

    def note_call(self, event: Any) -> None:
        """Remember a call a ``tool_call`` or permission request names, its clock started."""
        call_id = event.tool_call_id or ""
        # A native child on its own session lends nothing to the run's own rows, also
        # under the id of a call of the run's own.
        if (
            not call_id
            or len(call_id) > MAX_CALL_ID_CHARS
            or bool(getattr(event, "sub_session_id", ""))
        ):
            return
        call = self._calls.get(call_id)
        held = call is not None and not call.stale
        # A child on the run's own session (``native_child_call``) asks under the id of a
        # call the card holds (claude announces the child's call first) and is that call's
        # request, or under one no ``tool_call`` named here (KAS), which ends by no
        # ``EVENT_TOOL_RESULT``: that one gets no record.
        if not held and getattr(event, "native_child_call", False):
            return
        # A ``tool_call`` frame starts its call afresh, and so does the first frame for an
        # id an earlier prompt left open: the id comes round again with nothing of that
        # call's, and a call a harness announces twice runs from its second announcement.
        if call is None or call.stale or event.kind == EVENT_TOOL_CALL:
            call = self._calls[call_id] = _Call(started=time.monotonic())
            if len(self._calls) > MAX_LISTED_CALLS:
                del self._calls[next(iter(self._calls))]
        self._take(call, event, title=True)

    def new_prompt(self) -> None:
        """Mark the calls the last prompt left unfinished: a reused id starts with nothing
        of theirs, whichever of the run's frames names it first (``note_call``), while a
        result that comes late for one (a stalled call a nudge followed, a KAS job's card
        closing) still finishes its row. The ending closes none of them (``close_open``)."""
        for call in self._calls.values():
            call.stale = True

    def note_update(self, event: Any) -> None:
        """Take the input a ``tool_call_update`` carries, and its title where the card does."""
        call = self._calls.get(event.tool_call_id or "")
        if call is not None:
            self._take(call, event, title=self._refines)

    def settled(self, event: Any, approved: bool) -> None:
        """Restart a gated call's clock at its approval: it runs from there."""
        call = self._calls.get(event.tool_call_id or "")
        if (
            approved
            and call is not None
            # A same-session child's request left an earlier prompt's call as it was.
            and not call.stale
            and not bool(getattr(event, "sub_session_id", ""))
        ):
            call.started = time.monotonic()

    async def finish(self, manager: Any, info: Any, event: Any, terminal: bool) -> None:
        """Send, keep and record the row of a call its terminal result ends.

        A progress result's output is held for a terminal one that carries none.
        """
        call = self._calls.get(event.tool_call_id or "")
        if call is None or event.kind != EVENT_TOOL_RESULT:
            return
        if event.tool_output:
            call.output = self.output_of(event)
        if not terminal:
            return
        del self._calls[event.tool_call_id]
        status = event.tool_status
        if status not in TERMINAL_TOOL_STATUSES:
            status = "completed"
        await self._emit(manager, info, event.tool_call_id, call, status, event=event)

    async def close_open(self, manager: Any, info: Any) -> None:
        """Emit each call the run still tracks as in flight, as :data:`TOOL_STATUS_UNKNOWN`.

        Both records decide: this one also holds calls an earlier prompt left open, and the
        run's holds calls the card never noted (a native child's). Never raises:
        a cancel or failure during one row costs neither the next row nor the run's report.
        A cancel of the run is requested again after the rows' write, for the rest of its ending.
        The rows share one write, after the last is sent, behind the run's earlier writes
        (:func:`_start_record`), so it never runs beside another. It has one bound from the
        ending's start (``cancel_all()`` gathers run tasks with no timeout): past it the
        ending stops waiting, and the write, queued all the same, lands after the run's
        earlier writes.
        """
        from kiro_crew import subagent as ns

        cancelled = False
        write_by = time.monotonic() + ns._STATE_DRAIN_TIMEOUT
        rows: list[dict[str, Any]] = []
        for call_id in list(info._active_tool_calls):
            call = self._calls.pop(call_id, None)
            if call is None or call.stale:
                continue
            try:
                await self._emit(manager, info, call_id, call, TOOL_STATUS_UNKNOWN, rows)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                logger.debug("Could not send an open tool call of %s", info.id, exc_info=True)
        try:
            await self._record_open(info, rows, write_by)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            logger.debug("Could not record the open tool calls of %s", info.id, exc_info=True)
        task = asyncio.current_task()
        if cancelled and task and task.cancelling():
            # Not raised: the caller's ``finally`` still owes the report and the slot.
            manager._cancel_task_intentionally(task, info, reason="held back by an open call")

    @staticmethod
    async def _record_open(info: Any, rows: list[dict[str, Any]], write_by: float) -> None:
        """Record *rows*, an ending's kept rows, in one write waited for until *write_by* only.

        A count that reaches or passes :data:`KEPT_CALLS` rewrites the record to the kept
        rows. The write is queued whatever the clock says; *write_by* bounds only how long
        this waits for it, and a write still behind an earlier one then lands after it.
        """
        if not rows or info.memory_mode != "persistent":
            return
        count = info.tool_call_appends + len(rows)
        replace = count >= KEPT_CALLS
        kept = info.tool_calls if replace else rows
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
        info.tool_call_appends = 0 if replace else count
        # ``asyncio.wait`` never cancels its member: a write that started finishes.
        writer = _start_record(info, text, replace)
        await asyncio.wait({writer}, timeout=max(0.0, write_by - time.monotonic()))
        if writer.done():
            writer.result()

    async def _emit(
        self,
        manager: Any,
        info: Any,
        call_id: str,
        call: _Call,
        status: str,
        batch: list[dict[str, Any]] | None = None,
        event: Any = None,
    ) -> None:
        """Send, keep and record the row of *call*, which ended with *status*.

        With *batch*, the run's ending, the kept row joins it before it is sent and is not
        written here: the ending writes its rows once (:meth:`_record_open`).
        *event* is the result that ended the call, None when the run's ending did.
        """
        # circular import: kiro_crew.subagent imports subagent_manager while it
        # initialises; by the time a run streams it is loaded.
        from kiro_crew import subagent as ns

        row: dict[str, Any] = {"tool_call_id": ns._redact(call_id)}
        if call.input:
            row["input"] = call.input
        output = _cut(call.output, OUTPUT_CHARS)
        if getattr(event, "tool_output_dropped", False):  # redacted whole, then cut for it
            output = join_dropped_output(output, event.tool_output or "", OUTPUT_CHARS)
        if output:
            row["output"] = output
        row["status"] = status
        row["duration_ms"] = max(0, int((time.monotonic() - call.started) * 1000))
        kept = {**row, "tool": call.title} if call.title else dict(row)
        if call.kind:
            kept["tool_kind"] = call.kind
        info.tool_calls.append(kept)
        del info.tool_calls[:-KEPT_CALLS]
        if batch is not None:
            batch.append(kept)
        await manager._fire_event("subagent_tool_result", info, row)
        if batch is None and info.memory_mode == "persistent":
            # Counted on the run, not this turn, so the bound holds across turns.
            info.tool_call_appends = (info.tool_call_appends + 1) % KEPT_CALLS
            rows = info.tool_calls if info.tool_call_appends == 0 else [kept]
            text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
            # Shielded: a cancel of the run raises here at once, and the write still lands.
            await asyncio.shield(_start_record(info, text, info.tool_call_appends == 0))

    def output_of(self, event: Any) -> str:
        """The output *event* leaves on its call: a result dropped as oversize keeps what
        the call already printed and adds its notice after it."""
        call = self._calls.get(event.tool_call_id or "")
        output = event.tool_output or ""
        # A native child's call can reuse a call id of the run's own: it lends nothing.
        if (
            call is None
            or not getattr(event, "tool_output_dropped", False)
            or bool(getattr(event, "sub_session_id", ""))
        ):
            return output
        return join_dropped_output(call.output, output)

    @staticmethod
    def _take(call: _Call, event: Any, *, title: bool) -> None:
        if event.tool_input:
            call.input = _cut(event.tool_input, INPUT_CHARS)
        if title and event.title:
            call.title = _cut(event.title, INPUT_CHARS)
        if event.tool_kind and len(event.tool_kind) <= KIND_CHARS:
            call.kind = event.tool_kind


async def close_open_calls(manager: Any, info: Any) -> None:
    """Close the calls *info*'s run left open; called once, from the run's ending."""
    # Dropped here: a finished run stays held, and its open calls keep whole results.
    card, info._card_calls = info._card_calls, None
    # A run handed to its recovery has not ended: it starts again.
    if card is not None and not info._recovering:
        await card.close_open(manager, info)


def _start_record(info: Any, text: str, replace: bool) -> asyncio.Task[None]:
    """Start a write of *text* to *info*'s record, behind the run's previous write.

    The run's writes are one chain: each starts when the one before it has ended, so
    they reach the record in the order they were started, whatever became of the caller
    that waited for one. A write that fails holds back none after it.
    """
    previous = info._tool_calls_write

    async def _write() -> None:
        if previous is not None and not previous.done():
            await asyncio.wait({previous})
        await asyncio.to_thread(_record, info.id, text, replace)

    writer = info._tool_calls_write = asyncio.ensure_future(_write())
    # Read here: a failure nobody waited for is not logged as never retrieved.
    writer.add_done_callback(lambda done: done.cancelled() or done.exception())
    return writer


def _record(agent_id: str, text: str, replace: bool) -> None:
    """Append *text* to the run's record, or *replace* the record with it.

    The folder is never created here: a run folder that was removed stays removed.
    """
    try:
        path = _agent_dir(agent_id) / TOOL_CALLS_FILE
        if replace:
            _replace_in_run_folder(path, text, newline="")
        else:
            with path.open("a", encoding="utf-8", newline="") as f:
                f.write(text)
    except (OSError, ValueError):
        logger.debug("Could not record a finished tool call of %s", agent_id, exc_info=True)


def read_tool_calls(run_dir: Path) -> list[dict[str, Any]]:
    """The newest :data:`KEPT_CALLS` rows of the record in *run_dir*, oldest first.

    A line that is not a JSON object is skipped; a run with no readable record has none.
    """
    try:
        with (run_dir / TOOL_CALLS_FILE).open("rb") as f:
            start = max(0, f.seek(0, os.SEEK_END) - MAX_READ_BYTES)
            f.seek(start)
            lines = f.read().split(b"\n")
    except OSError:
        return []
    # A read that starts inside the file starts inside a line.
    rows: list[dict[str, Any]] = []
    for raw in reversed(lines[1:] if start else lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
            if len(rows) == KEPT_CALLS:
                break
    rows.reverse()
    return rows

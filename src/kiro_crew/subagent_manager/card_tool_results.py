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
``EVENT_TOOL_RESULT``, so it sends nothing.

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
off the event loop; every :data:`KEPT_CALLS`-th write rewrites the file to the kept rows
instead (counted on the run, so across turns), so a held run's file stays under twice
the rows it is read for. The file goes with the folder. ``GET /api/spawn/{id}`` returns the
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
from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_TOOL_RESULT, TERMINAL_TOOL_STATUSES
from kiro_crew.edition_locks import runtime_fabric_on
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


class CardToolResults:
    """One run's calls in flight, and the row each sends and keeps when it finishes."""

    def __init__(self, client: Any) -> None:
        self._refines = capabilities_of(client).refines_tool_call_titles
        self._calls: dict[str, _Call] = {}

    def note_call(self, event: Any) -> None:
        """Remember a call a ``tool_call`` or permission request names, its clock started."""
        call_id = event.tool_call_id or ""
        if not call_id or len(call_id) > MAX_CALL_ID_CHARS:
            return
        call = self._calls.get(call_id)
        if call is None:
            call = self._calls[call_id] = _Call(started=time.monotonic())
            if len(self._calls) > MAX_LISTED_CALLS:
                del self._calls[next(iter(self._calls))]
        self._take(call, event, title=True)

    def note_update(self, event: Any) -> None:
        """Take the input a ``tool_call_update`` carries, and its title where the card does."""
        call = self._calls.get(event.tool_call_id or "")
        if call is not None:
            self._take(call, event, title=self._refines)

    def settled(self, event: Any, approved: bool) -> None:
        """Restart a gated call's clock at its approval: it runs from there."""
        call = self._calls.get(event.tool_call_id or "")
        if approved and call is not None:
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
        # circular import: kiro_crew.subagent imports subagent_manager while it
        # initialises; by the time a run streams it is loaded.
        from kiro_crew import subagent as ns

        row: dict[str, Any] = {"tool_call_id": ns._redact(event.tool_call_id)}
        if call.input:
            row["input"] = call.input
        output = _cut(call.output, OUTPUT_CHARS)
        if getattr(event, "tool_output_dropped", False):  # redacted whole, then cut for it
            output = join_dropped_output(output, event.tool_output or "", OUTPUT_CHARS)
        if output:
            row["output"] = output
        status = event.tool_status
        row["status"] = status if status in TERMINAL_TOOL_STATUSES else "completed"
        row["duration_ms"] = max(0, int((time.monotonic() - call.started) * 1000))
        kept = {**row, "tool": call.title} if call.title else dict(row)
        if call.kind:
            kept["tool_kind"] = call.kind
        info.tool_calls.append(kept)
        del info.tool_calls[:-KEPT_CALLS]
        await manager._fire_event("subagent_tool_result", info, row)
        if info.memory_mode == "persistent":
            # Counted on the run, not this turn, so the bound holds across turns.
            info.tool_call_appends = (info.tool_call_appends + 1) % KEPT_CALLS
            rows = info.tool_calls if info.tool_call_appends == 0 else [kept]
            text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
            if runtime_fabric_on():
                from kiro_crew.hook_audit_fabric import ahead_of_hooks  # noqa: PLC0415 -- on only

                # The call's hooks come next, with them the audit line of a command.
                write = asyncio.to_thread(_record, info.id, text, info.tool_call_appends == 0)
                return await ahead_of_hooks(write)
            await asyncio.to_thread(_record, info.id, text, info.tool_call_appends == 0)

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

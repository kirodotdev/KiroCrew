"""Hear a dispatched worker's work-tool call that the harness never delivered.

A model that calls a work tool by a name its harness does not offer (a bare
``work_report``) gets the harness's own could-not-resolve answer -- on KAS
``Tool "work_report" is not available.`` -- and the call never reaches the server,
so the worker's report is lost and its conductor sees only silence. Each turn
consumer -- the dashboard turn and the messaging ``TurnDriver`` -- holds one
:class:`UndeliveredCallWatch` per turn, built with the session key that consumer
already authenticated and the provider serving the turn. When the watch sees that
unresolved call end with the harness's answer, it records it on the worker's item
through the store (:mod:`kiro_crew.work_ledger_undelivered`) and pulls the
conductor's work-ledger watch forward.

What it trusts, and why that is enough:

* Only a harness whose answer was captured live (KAS, pi, OpenCode, Claude), by the
  provider's own label (positive identity, harness-parity H5); the answers are in
  :mod:`kiro_crew.agent_sdk.unresolved_tool_answers`.
* Only a ``tool_call`` frame with no server and no tool identity, kind ``other``:
  how those harnesses frame a call they could not resolve, with the name the model
  called as its wire title. A shell call is kind ``execute``, a resolved MCP call
  names its server. Claude's ``tool_call`` frame names no server even for a
  resolved MCP call, so on Claude the answer below is what tells the two apart.
* Only a result with that harness's status whose output IS its could-not-resolve
  answer, naming the same worker tool as the frame. OpenCode's answer goes on to
  list every tool the session has, so for OpenCode the output's head must be it.
* The record is keyed by the turn's own session key and lands only on an open item
  that session is bound to, so a session can at most flag its own item.

A worker that a person stopped or closed is the other one that reports nothing, and its
conductor is told the same way (:func:`tell_person_ended`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew import crew_pause, worker_ended
from kiro_crew.agent_sdk.kas_tool_names import kas_mcp_tool_id
from kiro_crew.agent_sdk.unresolved_tool_answers import (
    UnresolvedToolAnswer,
    unresolved_tool_answer,
)
from kiro_crew.session_ledger_layout import ledger_key

logger = logging.getLogger(__name__)

__all__ = [
    "WORK_SERVER",
    "UndeliveredCallWatch",
    "person_stops",
    "person_stops_idle",
    "record_undelivered_call",
    "tell_person_ended",
    "undelivered_work_tool",
    "worker_turn_not_started",
]

#: The MCP server the worker tools live on.
WORK_SERVER = "kirocrew-work"

#: Mirrors :data:`kiro_crew.work_ledger_undelivered.WORKER_TOOLS` (pinned equal by a
#: test) so judging a frame does not load the store.
_WORKER_TOOLS: frozenset[str] = frozenset({"work_brief", "work_report"})

#: The tool kind KAS, pi, OpenCode and Claude give a call they could not resolve.
_UNRESOLVED_KIND = "other"

#: The longest output read: a whole answer, or the head of OpenCode's. Every
#: answer's fixed text plus a :data:`_MAX_TITLE_LEN` name fits.
_MAX_ANSWER_LEN = 1024

#: Unresolved worker-tool frames one watch remembers per turn. A turn makes far
#: fewer calls than this. Each entry is a bounded call id mapped to one of the
#: :data:`_WORKER_TOOLS` constants, so this cap bounds the map's bytes too.
_MAX_WATCHED_CALLS = 256

#: Longest ``tool_call_id`` the watch keeps. KAS ids are short; a longer one is
#: not a frame this watch judges.
_MAX_CALL_ID_LEN = 128

#: Longest wire title read as a worker-tool name. Every spelling
#: :data:`_QUALIFIED` accepts is far shorter.
_MAX_TITLE_LEN = 256

#: How a worker tool may be spelled in the name the harness echoes: bare, or one of
#: the qualified forms a model might have tried (pi's gate extension spells MCP
#: tools ``mcp__<server with _>__<tool>``). Matched against the whole name, so a
#: tool on another server that merely ends in ``work_report`` is not a worker tool.
_QUALIFIED = re.compile(
    r"^(?:@kirocrew-work/|mcp__kirocrew-work__|mcp__kirocrew_work__|kirocrew-work::|"
    r"kirocrew-work_|" + re.escape(kas_mcp_tool_id(WORK_SERVER, "")) + r")?(?P<tool>[a-z_]+)$"
)


def _worker_tool(name: str | None) -> str | None:
    named = _QUALIFIED.match((name or "").strip().lower())
    if named and named.group("tool") in _WORKER_TOOLS:
        return named.group("tool")
    return None


def undelivered_work_tool(
    *,
    answer: UnresolvedToolAnswer,
    wire_title: str | None,
    kind: str | None,
    status: str | None,
    output: str | None,
) -> str | None:
    """The worker tool an unresolved call named, or ``None``.

    *answer* is how the serving harness answers a call it could not resolve.
    *wire_title* and *kind* come from the call's own ``tool_call`` frame (one that
    named no server and no tool); *status* and *output* from its result. All must
    agree: the call ended with the answer's status, its output IS the answer (or, for
    an answer that is only a head, starts with it), and that answer and the frame name
    the same worker tool. A shell command printing the same sentence is an
    ``execute`` frame, and a call the server refused (a ``done`` with no evidence)
    reached the ledger and came back with its own answer.
    """
    if status != answer.status or kind != _UNRESOLVED_KIND or not output:
        return None
    if answer.whole and len(output) > _MAX_ANSWER_LEN:
        return None
    text = output[:_MAX_ANSWER_LEN].strip()
    if text.startswith('"'):
        # ``rawOutput`` can arrive as a JSON string rather than bare text.
        try:
            decoded = json.loads(text)
        except ValueError:
            return None
        text = decoded.strip() if isinstance(decoded, str) else ""
    match = answer.pattern.fullmatch(text) if answer.whole else answer.pattern.match(text)
    if match is None:
        return None
    called = _worker_tool(match.group("name"))
    return called if called is not None and called == _worker_tool(wire_title) else None


async def record_undelivered_call(worker_session_key: str, tool: str) -> dict[str, Any] | None:
    """Record the call on the worker's item off the event loop, then pull the
    conductor forward.

    The push is the conductor's ordinary work-ledger pull-forward
    (:func:`kiro_crew.conductor_wake.wake_for_undelivered_report`): batched, budgeted,
    and read when its tick runs, so a worker that retries with the right name before
    that tick clears the record and the tick finds nothing to wake for.
    """
    from kiro_crew import conductor_wake, work_ledger

    # The failure's place in the order is taken here, on the event loop, in the same
    # step that judged the result frame: a clear that runs while the note is off the
    # loop then orders after it. The note settles it. A cancelled turn settles it
    # only when the note never started: one already running settles itself, and
    # settling it early would leave a clear in the meantime with nothing to fence.
    seen = work_ledger.undelivered_seen(worker_session_key)
    gate = threading.Lock()
    claimed: list[str] = []

    def _note() -> dict[str, Any] | None:
        with gate:
            if claimed:
                return None
            claimed.append("note")
        return work_ledger.note_undelivered(worker_session_key, tool, seen=seen)

    try:
        noted = await asyncio.to_thread(_note)
    except BaseException:
        with gate:
            abandoned = not claimed
            if abandoned:
                claimed.append("abandoned")
        if abandoned:
            work_ledger.settle_undelivered(worker_session_key, seen)
        raise
    if noted is not None:
        from kiro_crew.tracing import work as trace_work

        try:
            # A span under the item, which the conductor's next patrol turn links to.
            await trace_work.report_undelivered(noted)
        finally:
            # The wake is owed even when the trace is cancelled: the record committed.
            conductor_wake.wake_for_undelivered_report(
                noted["conductor_slot_key"], noted["item_id"]
            )
    return noted


#: The tellings in flight: the loop keeps only a weak reference to a task.
_telling: "set[asyncio.Task[None]]" = set()


async def person_stops(slot: Any, stop: "Awaitable[dict[str, Any]]") -> dict[str, Any]:
    """Await *stop*, a person's Stop of *slot*'s turn, and tell its conductor if it took.

    Noted before *stop* runs, so a turn that starts while it waits ends the note. A turn
    that Pause all stopped counts too: this Stop is why Resume all does not continue it.
    """
    turn = getattr(slot, "task", None)
    paused = not slot.running and crew_pause.owes(slot.key)
    ended = worker_ended.note(slot.key, worker_ended.STOPPED) if slot.running or paused else None
    if ended is None:
        return await stop
    took = False
    kept: asyncio.Event | None = None
    try:
        answer = await stop
        took = answer.get("ok") is True and not answer.get("compacting")
        took = took and (paused or answer.get("info") != "no active turn")
    finally:
        if took:
            kept = tell_person_ended(slot.key, ended, turn, chat=lambda _conductor: slot)
        else:
            worker_ended.forget(slot.key, ended)
    if kept is not None:
        await kept.wait()  # A restart right after the answer still knows of the Stop.
    return answer


def person_stops_idle(slot: Any) -> asyncio.Event | None:
    """:func:`person_stops` where a Stop of an idle *slot* has no turn to stop.

    What it returns is to be awaited before the Stop answers, as in
    :func:`tell_person_ended`; ``None`` when Pause all owes *slot* no turn.
    """
    if slot.running or not crew_pause.owes(slot.key):
        return None
    ended = worker_ended.note(slot.key, worker_ended.STOPPED)
    return tell_person_ended(slot.key, ended, chat=lambda _conductor: slot)


def tell_person_ended(
    worker_key: str,
    ended: worker_ended.Ended,
    turn: "asyncio.Task[Any] | None" = None,
    *,
    chat: Callable[[str], Any],
) -> asyncio.Event:
    """Tell *worker_key*'s conductor that a person stopped or closed it. Returns at once,
    with an event set once *ended* is stored: the caller awaits it before it answers. When
    the disk refused it, a notice says so first in *chat*, given the conductor's key.

    Such a worker sends no report either. *turn* is the stopped turn: the watch passes
    over a worker still running, so it is pulled forward when that turn has ended.
    """
    kept = asyncio.Event()
    task = asyncio.create_task(_tell_person_ended(worker_key, ended, turn, kept, chat))
    _telling.add(task)
    task.add_done_callback(_telling.discard)
    return kept


async def _tell_person_ended(
    worker_key: str,
    ended: worker_ended.Ended,
    turn: "asyncio.Task[Any] | None",
    kept: asyncio.Event,
    chat: Callable[[str], Any],
) -> None:
    from kiro_crew import conductor_wake
    from kiro_crew.dashboard import crew_work
    from kiro_crew.dashboard import gateway_notice as gn

    try:
        try:
            bound = await asyncio.to_thread(_open_binding, worker_key)
            if bound is None:
                worker_ended.forget(worker_key, ended)
                return
            ended.item_id = bound[1]
            if not await asyncio.to_thread(worker_ended.save) and (told := chat(bound[0])):
                told.append(
                    "notice",
                    gn.GATEWAY_WORKER_STOP_UNSAVED_TEXT,
                    "msg msg-info",
                    meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_WORKER_STOP_UNSAVED),
                )
        finally:
            kept.set()
        if turn is not None and not turn.done():
            await asyncio.wait({turn})
        if worker_ended.current(worker_key) is not ended:
            return  # It runs again.
        crew_work.worker_loop_moved(worker_key)
        conductor_wake.wake_for_undelivered_report(*bound)
    except Exception:  # noqa: BLE001 - the Stop or close itself is done
        logger.debug("a person's stop was not told to the conductor", exc_info=True)


def _open_binding(worker_key: str) -> tuple[str, str] | None:
    """``(conductor, item id)`` of the open item *worker_key* works on. BLOCKING."""
    from kiro_crew import work_ledger

    key = ledger_key(worker_key)
    binding = work_ledger.read_binding(key)
    item = work_ledger.read_work_item(*binding) if binding is not None else None
    if item is None or item.is_terminal or item.worker_session_key != key:
        return None
    return binding


async def worker_turn_not_started(
    worker_session_key: str,
    turn_task: "asyncio.Task[Any] | None",
    earlier: worker_ended.Ended | None,
) -> None:
    """Tell *worker_session_key*'s conductor its turn ended before the agent got the prompt.

    Such a worker can say nothing itself, and its silence would read as work in progress
    until the stall window ends. Any other session records nothing. The push waits for
    *turn_task*, because the tick it pulls forward passes over a worker still running.

    *earlier* is the person's Stop or close noted before this start failed: the start is
    the newer event and ends that note. The caller reads it as it checks for a Stop,
    before this runs, so a Stop pressed since then keeps its note.
    """
    from kiro_crew import conductor_wake, work_ledger

    noted = await asyncio.to_thread(
        work_ledger.note_undelivered, worker_session_key, work_ledger.NOT_STARTED
    )
    if noted is None:
        return
    if earlier is not None:
        worker_ended.forget(worker_session_key, earlier)
    if turn_task is not None:
        await asyncio.wait({turn_task})
    conductor_wake.wake_for_undelivered_report(noted["conductor_slot_key"], noted["item_id"])


def _answer_of(provider: object) -> UnresolvedToolAnswer | None:
    """How *provider*'s harness answers an unresolved call, by its own provider
    label; ``None`` for a harness whose answer is not known."""
    from kiro_crew.agent_sdk import context_provider_of

    served = context_provider_of(provider)
    if served is None:
        return None
    try:
        return unresolved_tool_answer(served.context_provider_type)
    except Exception:  # noqa: BLE001 - an unreadable label is no known harness
        return None


class UndeliveredCallWatch:
    """One turn's watch for a worker-tool call the harness never delivered.

    Built per turn by the consumer that streams it. On a harness whose
    could-not-resolve answer is not known it records nothing.
    """

    def __init__(self, session_key: str, provider: object) -> None:
        self._session_key = session_key or ""
        self._answer = _answer_of(provider) if self._session_key else None
        self._active = self._answer is not None
        # call id -> the worker tool its frame named (a :data:`_WORKER_TOOLS` constant).
        self._frames: dict[str, str] = {}

    def on_call(self, event: Any) -> None:
        """Remember an unresolved ``tool_call`` frame that named a worker tool.

        Keeps only what :meth:`_judge` needs: the call id and the worker tool, never
        the backend's own strings, so the map stays bounded in bytes as well as count.
        """
        if not self._active:
            return
        call_id = str(getattr(event, "tool_call_id", "") or "")
        server = str(getattr(event, "mcp_server_name", "") or "")
        tool = str(getattr(event, "tool_name", "") or "")
        if not call_id or len(call_id) > _MAX_CALL_ID_LEN or server or tool:
            return
        if getattr(event, "tool_kind", "") != _UNRESOLVED_KIND:
            return
        title = getattr(event, "wire_title", "") or ""
        if not isinstance(title, str) or len(title) > _MAX_TITLE_LEN:
            return
        named = _worker_tool(title)
        if named is None:
            return
        if len(self._frames) >= _MAX_WATCHED_CALLS and call_id not in self._frames:
            return
        self._frames[call_id] = named

    async def on_result(self, event: Any) -> dict[str, Any] | None:
        """Judge a result frame against its call; record it when undelivered.

        Never raises (cancellation aside): this runs inside a worker's turn.
        """
        if not self._active:
            return None
        try:
            return await self._judge(event)
        except Exception:  # noqa: BLE001 - bookkeeping must not cost the turn
            logger.warning("undelivered-call watch failed on a result frame", exc_info=True)
            return None

    async def _judge(self, event: Any) -> dict[str, Any] | None:
        call_id = getattr(event, "tool_call_id", "") or ""
        status = getattr(event, "tool_status", "") or ""
        named = self._frames.get(call_id)
        if named is None or status in ("", "pending", "in_progress") or self._answer is None:
            return None
        del self._frames[call_id]
        tool = undelivered_work_tool(
            answer=self._answer,
            wire_title=named,
            kind=_UNRESOLVED_KIND,
            status=status,
            output=getattr(event, "tool_output", "") or "",
        )
        if tool is None:
            return None
        return await record_undelivered_call(self._session_key, tool)

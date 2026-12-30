"""What the gateway tells a pull request watch on MCP events (``events.pr_watch``).

Two things only the gateway knows: when the turn a watch's wake started begins and
ends, with its tokens, and how to tell the owner that a watch stopped. The first comes
from the dashboard's turn observer (``chat_turn.turn_marker.register_turn_observer``):
a turn opened by a row that took the wake's inbox delivery is the wake's turn. The
second is the monitor loop's own stop notice (``nudge_wiring._notify_nudge_expired``),
given the watch's ``MonitorState`` as a structured monitor's.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.events.mcp_source import ID_PREFIX

if TYPE_CHECKING:
    from kiro_crew.events.mcp_source import McpSource

#: Hex digits of a row id after its prefix (``mcp_source.row_id_of``).
ID_DIGITS = 12

logger = logging.getLogger(__name__)


def _inbox_of(slot: Any) -> str:
    from kiro_crew.scheduling.chat_wakes import conversation_of

    chat = conversation_of(slot)
    return chat.inbox if chat is not None else ""


def _delivered(row: "dict[str, Any] | None") -> tuple[str, ...]:
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    meta = row.get("meta") if isinstance(row, dict) else None
    found = meta.get(DELIVERY_ID_META_KEY) if isinstance(meta, dict) else None
    if isinstance(found, str):
        return (found,)
    if isinstance(found, list):
        return tuple(str(item) for item in found)
    return ()


#: Slot keys whose running watch wake turn had a tool approval go unanswered (told by
#: the two places that tell a monitor loop, ``chat_turn.permission_prompt`` and
#: ``chat_turn.approval_defer``), until a person answers it or that turn ends. In
#: memory: a restart mid-turn ends the turn before it can report, and its watch stops at
#: the completion deadline.
_STALLED: set[str] = set()


def approval_stalled(slot_key: str) -> None:
    """An approval in *slot_key* went unanswered: its wake turn ends as an approval stall.
    A slot running no watch wake keeps nothing."""
    if any(key == slot_key for key, _ in _RUNNING):
        _STALLED.add(slot_key)


def approval_answered(slot_key: str) -> None:
    """A person answered the held approval in *slot_key*: no stall, as the monitor loop
    reads its released hold (``release_approval_hold_for``)."""
    _STALLED.discard(slot_key)


def _totals(slot: Any) -> tuple["int | None", "int | None"]:
    """The chat's billed input and output token totals, or None for one not reported."""
    from kiro_crew.monitoring.completion import _authoritative_token_counts

    return _authoritative_token_counts(getattr(slot, "_billed_usage", None))


#: The source this process's watch turns report to: the one being started or started
#: (:func:`bind`), until it is closed (:func:`unbind`). One observer pair serves it.
_SOURCE: "list[McpSource]" = []
#: ``(slot key, slot object id)`` -> the turn running there that took MCP events: a
#: :func:`_turn` record. Keyed by the slot object too, so a chat closed and opened again
#: under the same key while its old turn is still cancelling keeps both records, and the
#: old turn's end still reaches its row. Its end moves it to :data:`_KEPT`.
_RUNNING: dict[tuple[str, int], dict[str, Any]] = {}
#: Turns that ended with a fact not yet stored on their row. :func:`flush` stores them:
#: when a source is bound, when a turn starts or ends, and on a bounded retry after a
#: failed write. In memory: a gateway restart drops them, and the watch stops at its
#: completion deadline, as a monitor loop's does.
_KEPT: list[dict[str, Any]] = []
#: Seconds before each retry of a failed write; after the last, the next flush trigger.
RETRY_SECS = (5.0, 30.0, 120.0)
_PREFIX = "evt_" + ID_PREFIX


def _wakes_of(delivered: tuple[str, ...]) -> list[tuple[str, str]]:
    """The ``(row id, occurrence)`` of every MCP event among *delivered*: a turn may take
    a watch's wake together with other rows' events."""
    found = []
    for item in delivered:
        if item.startswith(_PREFIX):
            row_id = item[len("evt_") : len("evt_") + len(ID_PREFIX) + ID_DIGITS]
            occurrence = item[len("evt_") + len(row_id) + 1 :]
            if occurrence:
                found.append((row_id, occurrence))
    return found


def _turn(wakes: list[tuple[str, str]], chat: str, billed: Any, slot: Any = None) -> dict[str, Any]:
    """One turn's facts: the wakes it may have taken (one once its row confirmed it),
    whether that row recorded its start, its end once it ended, and a claim flag; and the
    slot and turn generation it runs as, so :func:`holds` can tell it still runs."""
    return {
        "wakes": wakes,
        "chat": chat,
        "billed": billed,
        "slot": slot,
        "generation": getattr(slot, "_turn_in_flight_generation", None),
        "started": False,
        "end": None,
        "stored": False,
        "busy": False,
        "idle": asyncio.Event(),
    }


async def _settle(turn: dict[str, Any]) -> None:
    """Store what *turn* knows and its row does not: its start, then its end. One caller
    at a time holds the claim; a fact told meanwhile is stored before it lets go. A
    closed source raises (``SourceClosed``), so the turn is kept, never dropped."""
    if turn["busy"]:
        return
    turn["busy"] = True
    turn["idle"].clear()
    try:
        while _SOURCE and turn["wakes"] and not turn["stored"]:
            source = _SOURCE[0]
            if not turn["started"]:
                for row_id, occurrence in turn["wakes"]:
                    if await source.watch_turn(
                        row_id, occurrence, turn["chat"], billed=turn["billed"]
                    ):
                        turn["wakes"], turn["started"] = [(row_id, occurrence)], True
                        break
                else:
                    turn["wakes"] = []  # No watch's wake in flight: nothing to settle.
                continue
            if turn["end"] is None:
                return
            row_id, occurrence = turn["wakes"][0]
            await source.watch_turn(row_id, occurrence, turn["chat"], ended=turn["end"])
            turn["stored"] = True
    finally:
        turn["busy"] = False
        turn["idle"].set()


async def flush(attempt: int = 0, *, wait: bool = False) -> None:
    """Store every kept turn fact through the bound source. A failed write is tried
    again after :data:`RETRY_SECS`, so an idle chat does not wait for its next turn.
    With *wait*, a turn another caller is storing (through an older source) is waited
    for and then stored here."""
    failed = False
    for turn in [*_RUNNING.values(), *_KEPT]:
        try:
            if wait and turn["busy"]:
                await turn["idle"].wait()
            await _settle(turn)
        except Exception:
            failed = True
            logger.warning("events: a watch's turn fact is not recorded yet", exc_info=True)
    for key, turn in list(_RUNNING.items()):
        if not turn["wakes"]:
            del _RUNNING[key]
    _KEPT[:] = [turn for turn in _KEPT if turn["wakes"] and not turn["stored"]]
    if failed and attempt < len(RETRY_SECS):
        asyncio.get_running_loop().call_later(RETRY_SECS[attempt], _flush_soon, attempt + 1)


def _flush_soon(attempt: int = 0) -> None:
    asyncio.ensure_future(flush(attempt)).add_done_callback(_logged)


async def admitted(slot: Any, row: "dict[str, Any] | None") -> None:
    """A turn starts: when it took a watch's wake, that watch is told, by its row. With
    no source bound, the turn is kept and told to the next one."""
    key = str(getattr(slot, "key", ""))
    _STALLED.discard(key)
    wakes = _wakes_of(_delivered(row))
    chat = _inbox_of(slot) if wakes else ""
    if chat:
        # The chat's billed totals before this turn: its end charges the difference.
        # An accumulator nothing has billed into yet (a restored slot's) starts at zero.
        billed: tuple["int | None", "int | None"] = (
            (0, 0) if getattr(slot, "_billed_usage", None) is None else _totals(slot)
        )
        _RUNNING[(key, id(slot))] = _turn(wakes, chat, billed, slot)
    await flush()


def retired(slot: Any) -> None:
    """A turn ended: only the wake it took is settled, kept until its row stored it."""
    from kiro_crew.monitoring.completion import disposition_for_stop_reason
    from kiro_crew.monitoring.models import MonitorActionDisposition

    key = str(getattr(slot, "key", ""))
    turn = _RUNNING.pop((key, id(slot)), None)
    stalled = key in _STALLED
    _STALLED.discard(key)
    if turn is None:
        return
    disposition = disposition_for_stop_reason(str(getattr(slot, "_last_stop_reason", "")))
    if stalled:
        # An approval of this turn went unanswered, as a monitor loop's hold reads it.
        disposition = MonitorActionDisposition.APPROVAL_STALL
    turn["end"] = (disposition, *_totals(slot))
    _KEPT.append(turn)
    _flush_soon()


def holds(row_id: str, occurrence: str) -> bool:
    """Whether the turn that took watch row *row_id*'s wake *occurrence* may still report:
    it runs in its slot as the turn it started as, or it ended and its end waits to be
    stored. ``False`` once no such turn is known here, so the row stops waiting for it.

    A running record whose slot has moved on to another turn, or has none, is a turn whose
    end will never be told: the slot's in-flight generation is the turn marker's own
    (``chat_turn.turn_marker``), retired only by that turn.
    """
    wake = (row_id, occurrence)
    for turn in _KEPT:
        if wake in turn["wakes"] and not turn["stored"]:
            return True
    for turn in _RUNNING.values():
        if wake not in turn["wakes"]:
            continue
        slot = turn.get("slot")
        generation = turn.get("generation")
        if slot is None or not generation:
            return True  # No marker to read: trust the record, as before.
        if getattr(slot, "_turn_in_flight_generation", None) == generation:
            return True
    return False


async def bind(source: "McpSource") -> None:
    """Report watch turns to *source* from now on, and store through it what turns told
    while none was bound: awaited before it starts, so its watches poll again (and judge
    a completion deadline) only after that."""
    from kiro_crew.dashboard.chat_runner import register_turn_observer

    _SOURCE[:] = [source]
    register_turn_observer(admitted, retired)
    await flush(wait=True)


def unbind(source: "McpSource") -> None:
    """*source* closed or failed to start: its watch turns report nowhere until the next
    source is bound. The turns are kept: that source reads the same rows."""
    if _SOURCE and _SOURCE[0] is source:
        _SOURCE.clear()


def _logged(task: "asyncio.Future[None]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("events: a watch's turn fact was not recorded", exc_info=task.exception())


def stop_notice(orch: Any) -> Any:
    """The callback that tells a stopped watch's owner, in the monitor loop's words."""
    from kiro_crew.autonudge_service.model import NudgeLoop

    async def told(row: dict[str, Any], monitor: Any) -> None:
        from kiro_crew.events import pr_watch_gated

        notify = getattr(orch, "_notify_nudge_expired", None)
        slot_key = str((row.get("state") or {}).get("slot") or "")
        if notify is None or monitor is None or not slot_key:
            return
        loop = NudgeLoop(id=row["id"], slot_key=slot_key, message="", monitor=monitor)
        gated = (row.get("state") or {}).get("loop")
        if (
            (row.get("state") or {}).get("policy") == "gated"
            and isinstance(gated, dict)
            and str(monitor.stopped_reason or "") in pr_watch_gated.LOOP_STOP_REASONS
        ):
            # A gated row is told as the gated loop it runs for: its own stop reason and
            # bounds, not a typed monitor's review-readiness words. A stop the provider
            # caused (access lost, the subscription ended) keeps the monitor's words,
            # which name the remedy.
            loop.gate = True
            loop.message = str(gated.get("message") or "")
            loop.stopped_reason = str(monitor.stopped_reason or "")
            for name in ("cycle_count", "max_cycles", "max_runtime_secs", "created_ts"):
                if isinstance(gated.get(name), (int, float)):
                    setattr(loop, name, type(getattr(loop, name))(gated[name]))
        loop.active = False
        notify(loop)

    return told


def watch_notice(orch: Any) -> Any:
    """The callback that writes a gated watch's notice line to its chat, as a judge
    notice of a loop is written (``nudge_wiring._emit_judge_notice``): one ``notice`` row,
    scrubbed, costing no turn."""

    async def told(row: dict[str, Any], line: str) -> None:
        from kiro_crew.dashboard.state import append_and_surface
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        state = getattr(orch, "dashboard_state", None)
        slot_key = str((row.get("state") or {}).get("slot") or "")
        if state is None or not slot_key:
            return
        slot = state.get_slot(slot_key)
        if slot is None:
            return
        text, _ = redact_exfiltration_urls(line)
        text, _ = redact_credentials(text)
        await asyncio.to_thread(append_and_surface, state, slot, "notice", text, "msg msg-info")

    return told


async def wake_body(message: str, slot_key: str) -> str:
    """A gated watch's wake body, from the loop's own composer: the session-ledger
    snapshot when the chat has one, then the message (``compose_nudge_body``)."""
    from kiro_crew.dashboard.handlers.autonudge import compose_nudge_body

    return await compose_nudge_body(message, None, slot_key)

"""An app's discard settles the delivery of the sub-agent reports it drops (``subagent.md``,
"Dashboard Stop and subagent UI"): a report queued for a tab, or held there by a person's
Stop, owes its run's ``delivered`` tombstone until a turn consumes it or a discard settles
it; a restart before then announces the run again. ``ChatSlotSDK.discard_queued``, which
``stop_turn`` and ``archive`` call first, drops both lists and settles their debt."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND, TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.slot_queue_repository import _delivery_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.subagent_parts.run_output import SubagentDelivery

APP = "mail-bot"
REPORTS = {agent: f"[Subagent completion event] {agent} finished" for agent in ("a1", "a2")}


def _setup() -> tuple[Any, _ChatSlot]:
    """A state that records each settlement; an app slot with a queued and a Stop-held report."""
    slot = _ChatSlot(f"{APP}-1")
    slot._app = APP
    for agent_id, text in REPORTS.items():
        meta = {SUBAGENT_COMPLETION_META_KEY: {"kind": "single", "agentId": agent_id}}
        meta[TEXT_INJECTED_META_KEY] = True
        slot.queue_append(text, kind=SUBAGENT_COMPLETION_KIND, meta=meta)
        slot.note_pending_subagent_delivery(text, [SubagentDelivery(agent_id, 1.0, 0.1)])
    slot._held_reports.append(slot._queue.pop())
    settled: list[list[str]] = []

    def _settle(owed: list[SubagentDelivery]) -> Any:
        settled.append([delivery.agent_id for delivery in owed])
        return asyncio.sleep(0)  # the tombstone write, run as a tracked task

    state = SimpleNamespace(
        subagents=SimpleNamespace(settle_queued_delivery=_settle),
        sessions=SimpleNamespace(stop_turn=AsyncMock()),
        _background_tasks=set(),
        _slots={slot.key: slot},
        settled=settled,
    )
    state.get_slot = state._slots.get
    return state, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["discard_queued", "stop_turn", "archive"])
async def test_an_apps_discard_settles_the_reports_it_drops(monkeypatch, how):
    async def _close(state: Any, slot: Any, name: str) -> None:
        state._slots.pop(name, None)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _close)
    monkeypatch.setattr("kiro_crew.session_lifecycle.compaction_in_flight", lambda s, k: False)
    state, slot = _setup()
    sdk = ChatSlotSDK(APP, http_app={"state": state})
    if how == "discard_queued":
        sdk.discard_queued(slot)
    else:
        slot._turn_admission_reserved = True
        slot.task = asyncio.create_task(asyncio.Event().wait())
        assert await getattr(sdk, how)(state, slot) is True
    await asyncio.gather(*list(state._background_tasks))

    assert slot._queue == [] and slot._held_reports == []
    assert state.settled == [["a1", "a2"]]
    assert slot._subagent_delivery_pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["", SYNTHETIC_RECOVERY_KIND], ids=["message", "its-recovery"])
async def test_a_plain_queued_message_is_dropped_and_settles_nothing(kind):
    """Not even with an owed report's words, queued as they are or as a failed turn's recovery."""
    state, slot = _setup()
    slot._queue.clear()
    slot._held_reports.clear()
    slot.queue_append(REPORTS["a1"], kind=kind)

    ChatSlotSDK(APP, http_app={"state": state}).discard_queued(slot)

    assert slot._queue == [] and state._background_tasks == set() and state.settled == []
    assert set(slot._subagent_delivery_pending) == {_delivery_key(t) for t in REPORTS.values()}


@pytest.mark.parametrize("with_state", [False, True], ids=["no-state", "state"])
def test_a_discard_outside_a_loop_drops_the_reports_and_leaves_their_debt(with_state):
    """No loop to write the tombstones on: nothing raises, and the debt stays, so the next
    start announces each run once rather than losing it."""
    state, slot = _setup()

    ChatSlotSDK(APP, http_app={"state": state} if with_state else None).discard_queued(slot)

    assert slot._queue == [] and slot._held_reports == [] and state.settled == []
    assert set(slot._subagent_delivery_pending) == {_delivery_key(t) for t in REPORTS.values()}

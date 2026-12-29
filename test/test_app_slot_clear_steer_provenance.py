"""An app's queue clear forgets each pending steer's per-text records.

``steer_into_running_turn`` keeps a steer's provenance (automation origin, user
origin, admission, attachments, ...) in maps keyed by the text alone, held until
the turn consumes or requeues it. ``ChatSlotSDK.discard_queued`` drops the steer
itself, so it must drop those records too: one left behind is read as the
provenance of the next steer with the same text, and a person's words then go to
the agent marked as Crew's own automation.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn

APP = "slot-probe"
KEY = f"{APP}-job-1"
WAKE = "[work-ledger wake] item=it_1 status=question"
NUDGE = {"cycle": 4, "loop_id": "loop-1"}
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0

_PER_TEXT_MAPS = (
    "_steer_delivery_ids",
    "_steer_send_ids",
    "_steer_user_origin",
    "_steer_channel_origin",
    "_steer_owner_origin",
    "_steer_admissions",
    "_steer_attachment_meta",
    "_steer_decision_strips",
    "_steer_automation",
)


def _app_slot(tmp_path, monkeypatch, steer: AsyncMock):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot(KEY, app=APP)
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = True
    client.steer = steer
    slot._acp_client = client
    return state, slot


def _records_for(slot, text: str) -> list[str]:
    held = [name for name in _PER_TEXT_MAPS if text in getattr(slot, name)]
    held += [
        name
        for name in ("_steer_act_now", "_steer_possibly_delivered")
        if text in getattr(slot, name)
    ]
    return held


@pytest.mark.asyncio
async def test_a_persons_steer_after_an_app_clear_keeps_its_user_provenance(tmp_path, monkeypatch):
    state, slot = _app_slot(tmp_path, monkeypatch, AsyncMock(return_value=True))

    first = await steer_into_running_turn(
        state, slot, WAKE, user_origin=False, admission={}, nudge_meta=NUDGE
    )
    assert first == STEER_STEERED
    assert WAKE in slot._pending_steers and WAKE in slot._steer_automation

    ChatSlotSDK(APP).discard_queued(slot)

    assert slot._pending_steers == []
    assert _records_for(slot, WAKE) == []
    second = await steer_into_running_turn(state, slot, WAKE, user_origin=True, admission={})
    assert second == STEER_STEERED
    assert [call.args for call in slot._acp_client.steer.await_args_list] == [(WAKE,), (WAKE,)]
    assert [call.kwargs for call in slot._acp_client.steer.await_args_list] == [
        {"origin": STEER_ORIGIN_AUTOMATION},
        {},
    ]
    assert slot._steer_user_origin[WAKE] is True and WAKE not in slot._steer_automation


@pytest.mark.asyncio
async def test_a_retract_after_the_clear_finds_nothing_left_to_forget(tmp_path, monkeypatch):
    from kiro_crew.dashboard.steer_retract import forget_pending_steer

    state, slot = _app_slot(tmp_path, monkeypatch, AsyncMock(return_value=True))
    await steer_into_running_turn(
        state, slot, WAKE, user_origin=False, admission={}, nudge_meta=NUDGE
    )
    ChatSlotSDK(APP).discard_queued(slot)

    forget_pending_steer(slot, WAKE)

    assert slot._pending_steers == [] and _records_for(slot, WAKE) == []


@pytest.mark.asyncio
async def test_a_steer_whose_rpc_is_awaiting_settles_its_own_records(tmp_path, monkeypatch):
    """The clear leaves an in-flight steer's records; the call drops them when it resumes."""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _steer(message, **kwargs):
        entered.set()
        await release.wait()
        return True

    state, slot = _app_slot(tmp_path, monkeypatch, AsyncMock(side_effect=_steer))
    call = asyncio.create_task(
        steer_into_running_turn(
            state, slot, WAKE, user_origin=False, admission={}, nudge_meta=NUDGE
        )
    )
    await asyncio.wait_for(entered.wait(), _BOUND)

    ChatSlotSDK(APP).discard_queued(slot)

    assert slot._pending_steers == []
    assert WAKE in slot._steer_delivery_ids, "the awaiting call reads it to tell consumed from lost"
    release.set()
    await asyncio.wait_for(call, _BOUND)
    assert _records_for(slot, WAKE) == []

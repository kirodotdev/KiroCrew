"""A sub-agent roster that names no session is drawn on no chat of a shared process.

kiro-cli's ``subagent/list_update`` carries no ``sessionId``, so a process several
chats share fans it out to all of them (``runtime_global``). Its rows hold the
owner's sub-agent names and tasks; drawn on every co-tenant they would show one
chat's work in another. A lone chat, and a parent sharing a process only with its
own ``spawn_run`` sub-agents, read the roster as before.
With the Runtime Fabric off every chat reads it as main does.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.chat_runner as cr
from kiro_crew.acp.types import EVENT_SUBAGENT_LIST, AcpEvent

_ROW = {
    "sessionId": "child-of-a",
    "initialQuery": "PRIVATE-TASK-OF-A",
    "status": {"type": "working"},
}


def _turn(*, shared: bool) -> Any:
    slot = MagicMock()
    slot.key = "chat-b"
    slot._native_subagent_tracker = {}
    slot._native_subagent_output = {}
    state = MagicMock()
    state._native_cards = {}
    return SimpleNamespace(
        state=state,
        slot=slot,
        client=SimpleNamespace(_shared_runtime=shared),
        _engine_children=False,
        _engine_dispatch_tasks={},
        _native_tracker=slot._native_subagent_tracker,
        _native_tc_card={},
        _native_child_tc=set(),
        _native_card_output=slot._native_subagent_output,
        _native_card_output_len={},
        _turn_native_activity=False,
    )


def _drawn(turn: Any) -> bool:
    sent = [call.args for call in turn.state.broadcast_ws.call_args_list]
    return bool(turn._native_tracker) or any("PRIVATE-TASK-OF-A" in repr(a) for a in sent)


@pytest.mark.asyncio
async def test_a_fanned_out_roster_on_a_shared_chat_process_draws_nothing(runtime_fabric_on):
    turn = _turn(shared=True)
    await cr._on_subagent_list(
        turn, AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[dict(_ROW)], runtime_global=True)
    )
    assert not _drawn(turn)
    assert turn._engine_dispatch_tasks == {}
    assert turn._turn_native_activity is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shared", "fanned_out"),
    [(True, False), (False, True), (False, False)],
    ids=["shared-own-roster", "subagent-sharing-only", "lone-chat"],
)
async def test_a_roster_this_chat_can_own_is_still_drawn(shared, fanned_out):
    turn = _turn(shared=shared)
    await cr._on_subagent_list(
        turn,
        AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[dict(_ROW)], runtime_global=fanned_out),
    )
    assert _drawn(turn)


@pytest.mark.asyncio
async def test_with_the_fabric_off_a_fanned_out_roster_is_drawn_as_on_main(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    turn = _turn(shared=True)
    await cr._on_subagent_list(
        turn, AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[dict(_ROW)], runtime_global=True)
    )
    assert _drawn(turn)

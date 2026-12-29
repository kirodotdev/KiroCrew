"""``kirocrew.approval_mode.turns``: one count per admitted dashboard chat turn.

Three layers, each a named test:

1. the mode picked for a turn is read in the tool gate's order
   (``chat_runner._turn_approval_mode``): one test per mode, the gate's order, a
   Dashboard card's turn, and a read that fails;
2. a real ``_run_chat`` turn in each mode adds exactly one point carrying that mode
   and nothing else, and a turn refused at the dispatch gates adds none;
3. the closed list itself, an unknown value and telemetry off are in
   ``test/metrics/test_feature_usage.py``, beside the other feature counters.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_ready_kiro_prerequisite

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.providers.base import LLMEvent
from kiro_crew.session_allocation import SessionClosingError

MODES = ("normal", "trust_reads", "approve_for_me", "trust", "yolo")


class _Rec:
    """A recorder that keeps counter points and ignores every other instrument."""

    enabled = True

    def __init__(self) -> None:
        self.counters: list[dict] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "value": value, "attrs": dict(attrs or {})})

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.fixture
def rec():
    r = _Rec()
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=r):
        yield r


def _mode_points(rec: _Rec) -> list[dict]:
    return [c for c in rec.counters if c["name"] == fu.APPROVAL_MODE_TURNS]


def _arm(mode: str, state, slot) -> "list":
    """Put *slot* in *mode* the way the picker does; returns the patches to enter."""
    state.is_yolo_active = MagicMock(return_value=mode == "yolo")
    state.yolo_reaches = MagicMock(return_value=True)
    slot._trust = mode == "trust"
    slot._trust_reads = mode == "trust_reads"
    if mode == "approve_for_me":
        approve_for_me_keys(state).add(effective_session_key(slot))
    return [patch("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", return_value=True)]


# -- 1. the mode a turn runs under --------------------------------------------


def _turn(mode: str, **over) -> SimpleNamespace:
    state, slot = MagicMock(), SimpleNamespace(
        key="chat-mode-1", _trust=False, _trust_scope="", _trust_reads=False
    )
    turn = SimpleNamespace(
        state=state,
        slot=slot,
        session_key="chat-mode-1",
        _card_origin=False,
        _directive_channel_origin=False,
    )
    turn.patches = _arm(mode, state, slot)
    for name, value in over.items():
        setattr(turn, name, value)
    return turn


def _read(turn: SimpleNamespace) -> str:
    with turn.patches[0]:
        return chat_runner._turn_approval_mode(turn)


@pytest.mark.parametrize("mode", MODES)
def test_a_turn_reads_the_mode_its_chat_is_in(mode):
    assert _read(_turn(mode)) == mode


def test_approve_for_me_observation_does_not_resolve_governance_profiles():
    turn = _turn("approve_for_me")
    with patch(
        "kiro_crew.platform.governance_profiles.resolve_active_scope",
        side_effect=AssertionError("mode observation must not read profile files"),
    ) as resolve:
        assert _read(turn) == "approve_for_me"
    resolve.assert_not_called()


def test_approve_for_me_pick_without_engine_support_is_normal():
    turn = _turn("approve_for_me")
    with turn.patches[0] as supported:
        supported.return_value = False
        assert chat_runner._turn_approval_mode(turn) == "normal"


def test_a_live_scoped_grant_is_trust_and_the_read_never_checks_the_grant():
    """``is_scope_active`` retires a lapsed grant: only the permission branch may call it."""
    from kiro_crew.safety_override import safety_override

    turn = _turn("normal")
    turn.slot._trust_scope = "crew:worker-1"
    override = type(safety_override())
    with (
        patch("kiro_crew.dashboard.slot_projection.yolo_policy_permits", return_value=True),
        patch("kiro_crew.dashboard.approval_posture.remote_scope_denied", return_value=False),
        patch.object(override, "scope_remaining_secs", return_value=60.0) as remaining,
        patch.object(override, "is_scope_active") as is_scope_active,
    ):
        assert _read(turn) == "trust"
        remaining.return_value = 0.0
        assert _read(turn) == "normal"
    is_scope_active.assert_not_called()


def test_the_mode_follows_the_tool_gates_order():
    """YOLO outranks Trust, Trust outranks Reads, as on the permission branch."""
    turn = _turn("yolo")
    turn.slot._trust = True
    turn.slot._trust_reads = True
    assert _read(turn) == "yolo"
    turn.state.is_yolo_active.return_value = False
    assert _read(turn) == "trust"
    turn.slot._trust = False
    assert _read(turn) == "trust_reads"


def test_a_yolo_grant_that_does_not_reach_the_chat_is_not_its_mode():
    turn = _turn("yolo", _directive_channel_origin=True)
    turn.state.yolo_reaches.return_value = False
    assert _read(turn) == "normal"
    turn.state.yolo_reaches.assert_called_once_with(turn.slot, channel_origin=True)


@pytest.mark.parametrize("mode", MODES)
def test_a_dashboard_cards_turn_is_normal_in_every_mode(mode):
    """A card's turn takes no grant, so no grant is its mode."""
    assert _read(_turn(mode, _card_origin=True)) == "normal"


def test_a_mode_that_cannot_be_read_is_other_and_never_raises():
    turn = _turn("normal")
    turn.state.is_yolo_active.side_effect = RuntimeError("boom")
    assert _read(turn) == "other"


# -- 2. a real turn -----------------------------------------------------------


def _runner(tmp_path):
    """``(state, client)`` wired for a scripted ``_run_chat`` turn."""
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_slack_link = MagicMock(return_value=(None, None))
    sessions.get_mirror_link = MagicMock(return_value=None)
    sessions.get_provider = MagicMock(return_value=None)
    sessions.resumable_sid = MagicMock(return_value=None)
    sessions.check_context_usage = MagicMock()
    sessions.reset = AsyncMock()
    sessions.remove = AsyncMock()
    sessions.record_failure = AsyncMock()
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.refresh_slot_source_status = MagicMock()
    state.broadcast_context_usage = MagicMock()
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.last_prompt_stats = None
    client._client = client
    client.exit_code = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))

    async def _reply():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client.stream = MagicMock(side_effect=lambda *_a, **_k: _reply())
    return state, client


async def _one_turn(state, slot, patches) -> None:
    with patch.object(chat_runner, "sel") as sel, patches[0]:
        sel.return_value = MagicMock()
        await chat_runner._run_chat(state, slot, "hello")
    # Drain what the turn left running; the assertions read the recorder, not this.
    task = slot.task
    if task is None or not hasattr(task, "cancel"):
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


def _chat(key: str) -> _ChatSlot:
    slot = _ChatSlot(key)
    slot._titled = True
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_an_admitted_turn_is_counted_once_under_its_mode(tmp_path, rec, mode):
    state, client = _runner(tmp_path)
    slot = _chat(f"chat-mode-{mode}")

    await _one_turn(state, slot, _arm(mode, state, slot))

    assert client.stream.call_count == 1, "the turn must have reached the model"
    # One point, and the mode is its only attribute: no text, key or id rides along.
    assert _mode_points(rec) == [
        {"name": "kirocrew.approval_mode.turns", "value": 1, "attrs": {"mode": mode}}
    ]


@pytest.mark.asyncio
async def test_a_turn_refused_at_the_dispatch_gates_is_not_counted(tmp_path, rec):
    state, client = _runner(tmp_path)
    slot = _chat("chat-mode-refused")
    state.sessions.begin_turn = MagicMock(side_effect=SessionClosingError("closing"))

    await _one_turn(state, slot, _arm("trust_reads", state, slot))

    assert client.stream.call_count == 0, "the turn must have been refused"
    assert _mode_points(rec) == []

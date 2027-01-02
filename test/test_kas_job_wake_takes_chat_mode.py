"""A turn KAS starts when a background job ends takes the chat's Trust and YOLO.

As any other turn of the chat does: an owner's chat, a conductor's worker, a Bot's
thread and a Bot's worker alike. The one wake that takes neither is one a teammate
may be behind: a chat someone other than the owner wrote in while the Shared Crew
preview is on (``dashboard.background_tasks.wake_takes_no_grant``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
)

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_runner import AGENT_STARTED_ACTOR
from kiro_crew.hooks import ToolHookResult
from kiro_crew.testing.wait import async_wait_until, finished


@pytest.fixture(autouse=True)
def _jobs_session(_floor_monkeypatch):
    """Agent-started turns on, and every provider a KAS session that started with jobs."""
    _floor_monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)
    _floor_monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-1", bt.BACKEND_KAS))
    _floor_monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)


def _preview(monkeypatch, on: bool) -> None:
    import kiro_crew.shared_crew.preview as shared

    monkeypatch.setattr(shared, "preview_enabled", lambda: on)


def _owner_chat(_monkeypatch):
    # Restored after a restart: who wrote before it is unknown, so the chat is marked.
    slot = _make_slot("chat-1")
    slot._others_wrote = slot._wake_foreign_wrote = True
    return slot


def _conductor_worker(_monkeypatch):
    # A worker a restored conductor dispatched: the conductor's send marked it.
    slot = _make_slot("chat-2")
    slot._others_wrote = slot._wake_foreign_wrote = True
    return slot


def _bot_thread(_monkeypatch):
    return _make_slot("member-alice")


def _bot_worker(monkeypatch):
    from kiro_crew import members

    monkeypatch.setattr(members, "is_crewmate_worker_session", lambda key: "chat-3" in str(key))
    slot = _make_slot("chat-3")
    return slot


_CHATS = [_owner_chat, _conductor_worker, _bot_thread, _bot_worker]


async def _wake_turn(state, client, slot) -> None:
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _gen([_permission_event(title="git push"), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(
            _run_chat(
                state,
                slot,
                "",
                _agent_started=True,
                _turn_actor=AGENT_STARTED_ACTOR,
                _synthetic_payload=True,
            ),
            timeout=60,
        )
        if slot.task:
            await slot.task


def _gen(events):
    async def _g():
        for event in events:
            yield event

    return _g()


def _setup(tmp_path, monkeypatch, make, *, yolo: bool, trust: bool):
    state, client = _make_state(tmp_path, context_builder=_context_builder(ToolHookResult.allow()))
    client._client = client
    client.agent_turn_pending = MagicMock(return_value=True)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.last_prompt_stats = None
    slot = make(monkeypatch)
    slot._trust = trust
    state._slots = {slot.key: slot}
    state.is_yolo_active = lambda: yolo
    state.yolo_reaches = lambda *_a, **_k: yolo
    return state, client, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("make", _CHATS, ids=lambda m: m.__name__.strip("_"))
@pytest.mark.parametrize("yolo,trust", [(True, False), (False, True)], ids=["yolo", "trust"])
async def test_a_job_wake_takes_the_chats_yolo_and_trust(tmp_path, monkeypatch, make, yolo, trust):
    _preview(monkeypatch, False)
    state, client, slot = _setup(tmp_path, monkeypatch, make, yolo=yolo, trust=trust)

    await _wake_turn(state, client, slot)

    client.approve_tool.assert_called_once()
    client.reject_tool.assert_not_called()
    assert not [m for m in slot.messages if m.get("role") == "permission"]


def _teammate_under_preview(monkeypatch, slot) -> None:
    _preview(monkeypatch, True)


def _card_turn_ran(monkeypatch, slot) -> None:
    _preview(monkeypatch, False)
    slot._wake_card_wrote = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "withhold", [_teammate_under_preview, _card_turn_ran], ids=["teammate", "card"]
)
async def test_a_wake_that_withholds_grants_still_asks_under_yolo(tmp_path, monkeypatch, withhold):
    # Under the Shared Crew preview, a chat someone else wrote in; or a chat where a
    # card's or an untrusted sender's turn ran: its wake takes no YOLO or Trust and the
    # person is asked on the card.
    state, client, slot = _setup(tmp_path, monkeypatch, _owner_chat, yolo=True, trust=True)
    withhold(monkeypatch, slot)

    async def _answer() -> None:
        def _waiting() -> bool:
            fut = slot._approval_futures.get("req-1")
            return fut is not None and not fut.done()

        await async_wait_until(_waiting, describe=lambda: "card req-1 waits")
        slot._approval_futures["req-1"].set_result("rejected")

    answerer = asyncio.get_running_loop().create_task(_answer())
    await _wake_turn(state, client, slot)
    await finished(answerer, "the card being answered")

    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert [m for m in slot.messages if m.get("role") == "permission"]


def test_only_a_card_ran_or_a_teammate_under_the_preview_withholds_a_wakes_grants(monkeypatch):
    wake, typed = SimpleNamespace(_kas_wake=True), SimpleNamespace(_kas_wake=False)
    clean = SimpleNamespace(key="chat-1", linked_session_key="", _wake_foreign_wrote=False)
    marked = SimpleNamespace(key="chat-1", linked_session_key="", _wake_foreign_wrote=True)
    carded = SimpleNamespace(key="chat-1", linked_session_key="", _wake_card_wrote=True)
    bot = SimpleNamespace(key="member-alice", linked_session_key="", mode="member")
    _preview(monkeypatch, False)
    for slot in (clean, marked, bot):
        assert dash_bt.wake_takes_no_grant(wake, slot) is False
    assert dash_bt.wake_takes_no_grant(wake, carded) is True
    _preview(monkeypatch, True)
    assert dash_bt.wake_takes_no_grant(wake, clean) is False
    assert dash_bt.wake_takes_no_grant(wake, bot) is False
    assert dash_bt.wake_takes_no_grant(wake, marked) is True
    assert dash_bt.wake_takes_no_grant(typed, marked) is False


def _running_wake(**attrs) -> SimpleNamespace:
    base = {
        "key": "chat-1",
        "linked_session_key": "",
        "mode": "",
        "running": True,
        "_turn_job_wake": True,
        "_trust": True,
        "_trust_scope": "",
        "_app": None,
    }
    return SimpleNamespace(**{**base, **attrs})


@pytest.mark.parametrize("card_ran,expected", [(False, True), (True, False)])
def test_the_browser_script_card_and_sub_agents_follow_the_wakes_grant(
    monkeypatch, card_ran, expected
):
    from kiro_crew.dashboard.approval_posture import trust_reaches_subagents
    from kiro_crew.dashboard.handlers import browser_card_ask

    _preview(monkeypatch, False)
    slot = _running_wake(_wake_card_wrote=card_ran)
    state = SimpleNamespace(_slots={"chat-1": slot}, is_yolo_active=lambda: False)
    for op in ("js", "cdp", "http_get"):
        assert browser_card_ask.trusts_all_tools(state, "dashboard:chat-1", op) is expected
    assert trust_reaches_subagents(slot) is expected


@pytest.mark.asyncio
async def test_a_card_turn_marks_the_chat_for_its_later_wakes(tmp_path, monkeypatch):
    state, client, slot = _setup(tmp_path, monkeypatch, _bot_thread, yolo=False, trust=False)
    client.agent_turn_pending = MagicMock(return_value=False)
    client.stream_events = MagicMock(side_effect=lambda *a, **kw: _gen([_complete_event()]))
    assert slot._wake_card_wrote is False
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run_chat(state, slot, "from a card", _card_origin=True), timeout=60)
        if slot.task:
            await slot.task
    assert slot._wake_card_wrote is True


@pytest.mark.asyncio
@pytest.mark.parametrize("job_left", [False, True])
async def test_an_ordinary_turn_ends_the_mark_once_no_job_is_left(tmp_path, monkeypatch, job_left):
    """A card pressed once must not leave every later job's wake asking."""
    state, client, slot = _setup(tmp_path, monkeypatch, _bot_thread, yolo=False, trust=True)
    client.agent_turn_pending = MagicMock(return_value=False)
    client.stream_events = MagicMock(side_effect=lambda *a, **kw: _gen([_complete_event()]))
    state.sessions.get_provider = MagicMock(return_value=client)
    monkeypatch.setattr(bt.STORE, "running", lambda _sid: ["job"] if job_left else [])
    monkeypatch.setattr(bt.STORE, "wake_may_follow", lambda _sid: False)
    for opener in ({"_card_origin": True}, {}):
        with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
            await asyncio.wait_for(_run_chat(state, slot, "hello", **opener), timeout=60)
            if slot.task:
                await slot.task
        assert slot._wake_card_wrote is (bool(opener) or job_left)
    client.agent_turn_pending = MagicMock(return_value=True)
    await _wake_turn(state, client, slot)
    assert client.approve_tool.called is not job_left


class _GatewayYolo:
    is_cli_launch = False

    @staticmethod
    def has_grant() -> bool:
        return True


def test_every_reader_of_the_slot_withholds_a_withheld_wakes_grants(monkeypatch):
    # The turn's admission (what sub-agents inherit), a workflow step's mode and the
    # channel host read the slot: a wake that takes no grant lends none through it.
    from kiro_crew.dashboard.chat_turn.tool_approval import _slot_is_trusted
    from kiro_crew.dashboard.state_parts import dashboard_services

    _preview(monkeypatch, False)
    monkeypatch.setattr("kiro_crew.dashboard.state.safety_override", lambda: _GatewayYolo())
    withheld = _running_wake(_wake_card_wrote=True)
    assert _slot_is_trusted(withheld) is False
    assert _slot_is_trusted(withheld, granted=True) is True
    assert dashboard_services.yolo_reaches(SimpleNamespace(), withheld) is False
    taking = _running_wake(_wake_card_wrote=False)
    assert _slot_is_trusted(taking) is True
    assert dashboard_services.yolo_reaches(SimpleNamespace(), taking) is True


def test_a_typed_turn_that_reads_a_waiting_wake_marks_its_slot(monkeypatch):
    monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-1", bt.BACKEND_KAS))
    slot = SimpleNamespace(key="member-alice", linked_session_key="", mode="member")
    slot._turn_job_wake = False
    turn = SimpleNamespace(_kas_wake=False)
    client = SimpleNamespace(agent_turn_pending=lambda: True)
    dash_bt.note_typed_turn(turn, slot, client)
    assert turn._kas_wake is True and slot._turn_job_wake is True


def test_a_browser_request_keeps_the_withheld_grant_it_arrived_with(monkeypatch):
    from kiro_crew.dashboard.handlers import browser_card_ask

    _preview(monkeypatch, False)
    slot = _running_wake(_wake_card_wrote=True)
    state = SimpleNamespace(_slots={"chat-1": slot}, is_yolo_active=lambda: False)
    request: dict = {}
    browser_card_ask.note_arrival(state, "dashboard:chat-1", request)
    # A typed turn opened while the request waited: the slot alone now lends Trust.
    slot._turn_job_wake = False
    assert browser_card_ask.trusts_all_tools(state, "dashboard:chat-1", "js") is True
    assert browser_card_ask.trusts_all_tools(state, "dashboard:chat-1", "js", request) is False

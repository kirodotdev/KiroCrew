"""A teammate's senders through the real sub-agent routes and a real manager.

``api_spawn``, ``api_spawn_steer`` (a steer and a follow-up) and ``api_spawn_continue``
run as in production, with the admission gate, the queue and the record a started run
gets. Only the run's body is replaced (it finishes at once) and the turn the internal
caller presents is named (``deny_override.asking_turn_*``). A plain owner spawn is here
because a check that landed in the wrong route once made every spawn raise.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import pytest_asyncio
from teammate_caller import enable_teammates
from test_spawn_sub_agents_spawning_attempt import _real_manager, _stop_manager
from test_subagent_queued_visibility import _Req

from kiro_crew.dashboard import answering_mode, deny_override
from kiro_crew.shared_crew import ssm_invites

#: Spawned runs start whatever the host has free: the admission gate reads a pinned host.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

KEY = "dashboard:chat-1"
WHO = ("ssm:a11ce0000001",)


@pytest.fixture(autouse=True)
def _admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {"a11ce0000001": {"secret_sha256": "x"}})


@pytest.fixture
def turn(monkeypatch):
    """The issuing turn the routes read: whether it follows, and who it rests on."""
    asked = {"follows": True, "senders": ()}
    monkeypatch.setattr(deny_override, "asking_turn_follows", lambda _r, _s: asked["follows"])
    monkeypatch.setattr(deny_override, "asking_turn_senders", lambda _r, _s: asked["senders"])
    monkeypatch.setattr(deny_override, "asking_senders", lambda _r, _s: asked["senders"])
    monkeypatch.setattr(deny_override, "steer_keeps_following", lambda _r, _s: True)
    monkeypatch.setattr(
        deny_override, "asked_work_follows", lambda _r, _s, *, run_follows: run_follows
    )
    return asked


@pytest_asyncio.fixture
async def world(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.handlers import messaging

    async def _persistent(*_a: Any) -> str:
        return "persistent"

    monkeypatch.setattr(messaging, "_spawn_request_memory_mode", _persistent)
    mgr = await _real_manager(monkeypatch)
    mgr._spawn_stagger_secs = 0.0
    state = _make_state(tmp_path)
    state.subagents = mgr
    state.sessions = mgr._sessions
    # The chat whose turn asks is open, as it is while its turn runs.
    state.get_or_create_slot(KEY.partition(":")[2])
    # A chat with no saved execution record hands its child the default template.
    monkeypatch.setattr(mgr._sessions, "get_agent_selection", lambda *_a, **_k: ("template", ""))
    try:
        yield state
    finally:
        await _stop_manager(mgr)


def _request(state, agent_id: str = "", **body) -> _Req:
    req = _Req(state, agent_id, body={"parent_session": KEY, **body})
    from kiro_crew.dashboard.handlers._shared_member_scope import _MEMBER_SCOPE_KEY, MemberScope

    req["internal_auth"] = True
    req[_MEMBER_SCOPE_KEY] = MemberScope(KEY, True, "")
    req.headers["X-Session-Key"] = KEY
    return req


async def _spawn(state) -> Any:
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.testing.wait import async_wait_until

    resp = await messaging.api_spawn(_request(state, task="work"))
    assert resp.status == 200, resp.text
    run_id = json.loads(resp.text)["id"]
    await async_wait_until(
        lambda: state.subagents.get(run_id) is not None, describe=lambda: "the run's record"
    )
    return state.subagents.get(run_id)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("senders", [(), WHO], ids=["owner", "teammate"])
async def test_a_spawn_names_whose_turn_asked_for_it(world, turn, senders) -> None:
    turn["senders"] = senders
    run = await _spawn(world)
    assert run._deny_follows_chat_mode is True
    assert run._spawn_senders == senders
    assert answering_mode.run_follows(run) is True


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_continuation_names_the_conversations_earlier_senders(world, turn) -> None:
    from kiro_crew.dashboard.handlers import messaging

    turn["senders"] = WHO
    first = await _spawn(world)
    turn["senders"] = ()  # the owner's turn continues it
    resp = await messaging.api_spawn_continue(_request(world, first.id, task="and then"))
    assert resp.status == 200, resp.text
    later = world.subagents.get(json.loads(resp.text)["id"])
    assert later._spawn_senders == WHO, "it runs the teammate's words again"
    ssm_invites._cache.clear()  # type: ignore[union-attr]
    assert answering_mode.run_follows(later) is False


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_steer_of_a_finished_run_is_refused_and_names_nobody(world, turn) -> None:
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    run = await _spawn(world)
    turn["senders"] = WHO
    resp = await api_spawn_steer(_request(world, run.id, message="go on", mode="interrupt"))
    assert resp.status == 409, resp.text
    assert run._spawn_senders == (), "a refused steer adds nobody"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_follow_up_through_the_route_names_its_asker(world, turn) -> None:
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    run = await _spawn(world)
    run.done = False  # still running: the follow-up waits for it
    turn["senders"] = WHO
    resp = await api_spawn_steer(_request(world, run.id, message="then this", mode="follow_up"))
    assert resp.status == 200, resp.text
    (queued,) = run.pending_followups
    assert queued.senders == WHO and queued.follows_chat_mode is True

"""What a runner chat's own gateway takes, and what this computer says of its row.

The claims: a hand-over that names no conversation, or one no gateway could keep, is
refused before anything changes; a chat is found again rather than made twice, with
the name, folder, agent and approval mode it was handed; and a lease whose server
cannot be asked is not taken for one that ended.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.connected_servers import hosted_sessions, pool_client, store
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard import approval_inheritance, chat_handlers, runner_crew_rows
from kiro_crew.dashboard.handlers import runner_host
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.safety_override import safety_override

ADOPT = "/api/runner-host/adopt"
JSON = {"Content-Type": "application/json"}
ASK = {"session": "s-1234567890abcdef", "connect": "unix:/x", "key": "k"}


class _Gateway:
    """A lease's gateway with a real chat table; ``tokens`` is what each chat proves."""

    def __init__(self, state: DashboardState) -> None:
        self.state = state
        self.http: Any = None
        self.tokens: list[tuple[str, str]] = []

    async def adopt(self, **body: Any) -> tuple[int, Any]:
        async with self.http.post(ADOPT, json={**ASK, **body}) as answer:
            return answer.status, await answer.json()


@pytest_asyncio.fixture
async def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Gateway]:
    made = _Gateway(_make_state(tmp_path))
    monkeypatch.setattr(runner_host, "_GIVEN", {})
    monkeypatch.setattr(runner_host, "_TOKENS", {})
    monkeypatch.setattr(hosted_sessions, "HOSTED", {})
    monkeypatch.setattr(
        "kiro_crew.session_token_sig.publish_session_token",
        lambda token, key: made.tokens.append((token, key)),
    )

    @web.middleware
    async def internal(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app["state"] = made.state
    app.router.add_post(ADOPT, runner_host.api_runner_host_adopt)
    app.router.add_get("/api/runner-host/activity", runner_host.api_runner_host_activity)
    made.http = TestClient(TestServer(app))
    await made.http.start_server()
    try:
        yield made
    finally:
        await made.http.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wrong",
    [
        {"session": ""},
        {"connect": None},
        {"key": ""},
        {"title": 5},
        {"mode": "yolo"},
        {"yolo": "300"},
        {"yolo": True},
        {"yolo": -2},
        {"env": {"A": 1}},
        {"env": ["A"]},
        {"rules": "all"},
        {"rules": {"agent": "a"}},
        {"rules": {"agent": "a", "agents": ["a"]}},
    ],
)
async def test_a_hand_over_it_cannot_keep_is_refused_whole(
    gateway: _Gateway, wrong: dict[str, Any]
) -> None:
    status, body = await gateway.adopt(**wrong)
    assert status == 400 and body["code"]
    assert hosted_sessions.HOSTED == {} and gateway.tokens == []
    assert not [key for key in gateway.state._slots if key.startswith(runner_host.SLOT_PREFIX)]
    async with gateway.http.post(ADOPT, data=b"{", headers=JSON) as answer:
        assert answer.status == 400


@pytest.mark.asyncio
async def test_the_same_conversation_is_the_same_chat_with_what_it_is_called_now(
    gateway: _Gateway, tmp_path: Path
) -> None:
    status, first = await gateway.adopt(title="Plan", workdir=str(tmp_path), agent="no-such-agent")
    assert status == 200, first
    slot = gateway.state.get_slot(first["slot"])
    assert (slot.title, slot.project) == ("Plan", str(tmp_path))
    # An agent only the person's computer has runs as this gateway's default one.
    assert slot.agent != "no-such-agent"
    status, again = await gateway.adopt(title="Ship it", workdir=str(tmp_path / "gone"))
    assert status == 200 and again == first
    assert (slot.title, slot.project) == ("Ship it", str(tmp_path))
    # A harness restarted with the servers it had still proves the same chat.
    assert gateway.tokens == [(first["token"], first["session_key"])] * 2
    async with gateway.http.get("/api/runner-host/activity") as answer:
        assert await answer.json() == {"busy": False}


@pytest.mark.asyncio
async def test_a_kiro_chats_rules_are_followed_as_they_were_said_last(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    followed: list[Any] = []
    monkeypatch.setattr(runner_host, "follow_rules", followed.append)
    rules = {"agent": "a", "agents": [{"id": "a"}]}
    _status, body = await gateway.adopt(rules=rules)
    engine = hosted_sessions.HostedEngine(hosted_sessions.HOSTED[body["session_key"]])
    await gateway.adopt(rules=rules)
    assert engine.joins and engine.rules == rules and followed == []
    await gateway.adopt(rules=None)
    assert engine.rules is None and len(followed) == 1


@pytest.mark.asyncio
async def test_a_mode_the_policy_forbids_does_not_stop_the_chat(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def forbidden(_state: Any, *, mode: str, **_kw: Any) -> web.Response:
        asked.append(mode)
        return web.json_response({"error": "not here"}, status=403)

    monkeypatch.setattr(chat_handlers, "apply_approval_mode", forbidden)
    status, body = await gateway.adopt(mode="trust")
    slot = gateway.state.get_slot(body["slot"])
    assert status == 200 and asked == ["trust"]
    assert approval_inheritance.held_posture(slot) == "normal"
    # The mode it has already is not asked for again.
    assert (await gateway.adopt())[0] == 200 and asked == ["trust"]


@pytest.mark.asyncio
async def test_a_row_says_only_what_the_chat_itself_holds(tmp_path: Path) -> None:
    state = _make_state(tmp_path)
    rows = runner_crew_rows.RunnerCrewRows(state)
    assert rows.about("dashboard:nobody") is None
    assert await rows.keeps("dashboard:nobody", "srv", "l-1") is False
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slot = state.get_or_create_slot("chat-1", agent="kirocrew")
    about = rows.about(effective_session_key(slot))
    assert about is not None and (about["agent"], about["mode"]) == ("kirocrew", "normal")
    assert about["yolo"] == 0


@pytest.mark.asyncio
async def test_a_row_says_how_long_the_yolo_that_reaches_the_chat_has(tmp_path: Path) -> None:
    from kiro_crew.dashboard.chat_utils import effective_session_key

    state = _make_state(tmp_path)
    rows = runner_crew_rows.RunnerCrewRows(state)
    slot = state.get_or_create_slot("chat-1", agent="kirocrew")

    def said() -> tuple[str, int]:
        about = rows.about(effective_session_key(slot))
        assert about is not None
        return about["mode"], about["yolo"]

    slot._trust = True
    safety_override().activate("dashboard", 600)
    mode, left = said()
    # What the chat holds beneath it stays, for when it ends.
    assert mode == "trust" and 590 <= left <= 600
    safety_override().activate_declared()
    assert said() == ("trust", -1)
    safety_override().deactivate("dashboard")
    assert said() == ("trust", 0)


@pytest.mark.asyncio
async def test_a_chats_yolo_covers_its_lease_and_ends_when_the_computers_does(
    gateway: _Gateway,
) -> None:
    grant = safety_override()
    _status, body = await gateway.adopt(yolo=600)
    state = gateway.state
    slot = state.get_slot(body["slot"])
    opened = state.get_or_create_slot("chat-2", agent="kirocrew")
    assert state.is_yolo_active() and state.yolo_reaches(slot) and state.yolo_reaches(opened)
    assert 590 <= grant.remaining_secs() <= 600
    # What a sub-agent of the chat inherits.
    state.sessions.set_approval_policy.assert_any_call(body["session_key"], "auto")
    count = grant._activation_count
    await gateway.adopt(yolo=598)
    assert grant._activation_count == count  # the same deadline, read again
    await gateway.adopt(yolo=3000)
    assert grant.remaining_secs() > 2900
    await gateway.adopt(yolo=-1)
    assert grant.is_permanent and not grant.is_declared
    await gateway.adopt(yolo=0)
    assert not grant.has_grant() and not state.is_yolo_active()
    state.sessions.set_approval_policy.assert_any_call(body["session_key"], "")


@pytest.mark.asyncio
async def test_a_chat_with_no_yolo_leaves_one_turned_on_in_its_lease(gateway: _Gateway) -> None:
    safety_override().activate("dashboard", 600)
    assert (await gateway.adopt(yolo=0))[0] == 200
    assert safety_override().held_from("dashboard")


@pytest.mark.asyncio
async def test_a_yolo_the_policy_forbids_is_not_had_on_the_runner(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import safety_override_grant

    monkeypatch.setattr(safety_override_grant, "yolo_policy_permits", lambda: False)
    assert (await gateway.adopt(yolo=600))[0] == 200
    assert not safety_override().has_grant()


@pytest.mark.asyncio
async def test_a_lease_whose_server_cannot_be_asked_has_not_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = {"id": "srv", "url": "https://corp.example", "name": "Corp"}
    answer: Any = {"state": "held"}

    async def get_lease(_url: str, _token: str, lease_id: str) -> dict[str, Any]:
        assert lease_id == "l-1"
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(pool_client, "get_lease", get_lease)
    monkeypatch.setattr(store, "server", lambda _id: server)
    monkeypatch.setattr(store, "connection", lambda _id: Connection("t", "", "Ada", ""))
    assert await runner_crew_rows._lease_state("srv/l-1") == "held"
    answer = ServerRefused("unreachable", "no answer")
    assert await runner_crew_rows._lease_state("srv/l-1") == ""
    answer = ServerRefused("not_found", "no such lease", status=404)
    assert await runner_crew_rows._lease_state("srv/l-1") == "ended"
    monkeypatch.setattr(store, "connection", lambda _id: None)
    assert await runner_crew_rows._lease_state("srv/l-1") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("attached", [True, False])
async def test_a_woken_chat_is_answered_once_a_runtime_is_there_or_the_wait_is_over(
    monkeypatch: pytest.MonkeyPatch, attached: bool
) -> None:
    from kiro_crew.dashboard import chat_runner

    provider = object()
    held: list[Any] = [provider] if attached else []
    started: list[Any] = []
    watched: list[Any] = []

    def start(_state: Any, _slot: Any, **asked: Any) -> None:
        started.append(asked)
        if len(started) == 1:
            held.append(provider)
            asked["on_ended"]()

    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", start)
    monkeypatch.setattr(chat_runner, "_watch_agent_turns", lambda *a: watched.append(a[2]))
    sessions = SimpleNamespace(get_provider=lambda _key: held[0] if held else None)
    state: Any = SimpleNamespace(sessions=sessions)
    slot = SimpleNamespace(key="runner-1", linked_session_key="")
    await runner_host._wake(state, slot)
    assert watched == [provider] and len(started) == (0 if attached else 1)
    if not attached:
        # A runtime that never comes up does not hold the host's own ask for good.
        held.clear()
        monkeypatch.setattr(runner_host, "_WAKE_SECONDS", 0)
        await runner_host._wake(state, slot)
        assert watched == [provider] and len(started) == 2

"""``/api/webhook-connections``: a session's agent connects programs to its own chat.

Every call is made as the session's tool makes it: internal, attested, and from inside a
turn. The chat, its turns and the store are real (``webhook_connection_helpers``).
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from webhook_connection_helpers import (
    CHAT,
    SESSION,
    add_bot,
    desk_fixture,
    injected,
    stored,
    wired_fixture,
)

from kiro_crew import webhook_connections as connections
from kiro_crew import webhooks
from kiro_crew.dashboard import session_deliver

__all__ = ["desk_fixture", "wired_fixture"]

pytestmark = pytest.mark.asyncio

ROUTE = "/api/webhook-connections"


async def _in_turn(desk, slot, *calls) -> list[dict]:
    """The answers to *calls*, made one after the other from inside one owner's turn."""
    answers: list[dict] = []

    async def _tools() -> None:
        desk.agent.during = None
        for method, path, body in calls:
            answers.append((await desk.as_session(method, path, body))[1])

    desk.agent.during = _tools
    await desk.say(slot, "connect my build")
    await desk.quiet(slot)
    assert len(answers) == len(calls)
    return answers


async def test_a_session_connects_a_program_to_its_own_chat(desk):
    slot = desk.open_chat()
    before = time.time()

    [made] = await _in_turn(
        desk, slot, ("POST", ROUTE, {"label": "builds", "instruction": "Fix it"})
    )

    assert made["ok"] is True
    entry = stored(made["connection"]["id"])
    assert entry["target"] == {"kind": "chat", "id": CHAT, "label": "Builds"}
    assert entry["created_by"] == SESSION
    assert 0 <= entry["expires_at"] - before - connections.SESSION_TTL_DEFAULT_SECONDS < 60
    assert await desk.send(made["token"], "main is red") == (202, {"ok": True, "status": "started"})
    await desk.quiet(slot)
    [row] = injected(slot)
    assert "Fix it" in row["content"]


async def test_a_bots_own_chat_is_connected_as_the_bot(desk):
    add_bot("code-reviewer")
    owners = await desk.connect("bot", "code-reviewer")
    await desk.send(owners["token"], "open your chat")
    slot = desk.state.get_slot("member-code-reviewer")
    await desk.quiet(slot)
    answers: list[dict] = []

    async def _tool() -> None:
        desk.agent.during = None
        session = "dashboard:member-code-reviewer"
        answers.append((await desk.as_session("POST", ROUTE, {"label": "x"}, session=session))[1])

    desk.agent.during = _tool
    await desk.say(slot, "connect my build")
    await desk.quiet(slot)

    [made] = answers
    assert stored(made["connection"]["id"])["target"] == {
        "kind": "bot",
        "id": "code-reviewer",
        "label": "code-reviewer",
    }
    assert (await desk.send(made["token"], "x"))[0] == 202
    await desk.quiet(slot)


async def test_an_expired_connection_is_not_rotated(desk, monkeypatch):
    slot = desk.open_chat()
    [made] = await _in_turn(desk, slot, ("POST", ROUTE, {"label": "mine"}))
    later = time.time() + connections.SESSION_TTL_MAX_SECONDS
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: later))
    statuses: list[tuple[int, dict]] = []

    async def _tool() -> None:
        desk.agent.during = None
        body = {"id": made["connection"]["id"]}
        statuses.append(await desk.as_session("POST", f"{ROUTE}/rotate", body))

    desk.agent.during = _tool
    await desk.say(slot, "rotate it")
    await desk.quiet(slot)
    [(status, answer)] = statuses
    assert (status, answer["code"]) == (409, "expired")
    assert "make a new one" in answer["error"]


async def test_a_session_lists_and_ends_only_its_own(desk):
    slot = desk.open_chat()
    owners = await desk.connect()
    [mine] = await _in_turn(desk, slot, ("POST", ROUTE, {"label": "mine"}))
    own_id, foreign_id = mine["connection"]["id"], owners["entry"]["id"]

    listed, not_rotated, not_removed, removed, empty = await _in_turn(
        desk,
        slot,
        ("GET", ROUTE, None),
        ("POST", f"{ROUTE}/rotate", {"id": foreign_id}),
        ("POST", f"{ROUTE}/remove", {"id": foreign_id}),
        ("POST", f"{ROUTE}/remove", {"id": own_id}),
        ("GET", ROUTE, None),
    )

    assert [row["id"] for row in listed["connections"]] == [own_id]
    assert "token" not in listed["connections"][0]
    assert (not_rotated["ok"], not_rotated["refused"]) == (False, "not_found")
    assert (not_removed["ok"], not_removed["refused"]) == (False, "not_found")
    assert removed == {"ok": True}
    assert empty["connections"] == []
    assert stored(foreign_id)["label"] == "CI"


async def test_a_session_rotates_its_own(desk):
    slot = desk.open_chat()
    [made] = await _in_turn(desk, slot, ("POST", ROUTE, {"label": "mine"}))
    [fresh] = await _in_turn(
        desk, slot, ("POST", f"{ROUTE}/rotate", {"id": made["connection"]["id"]})
    )
    assert fresh["ok"] is True
    assert (await desk.send(made["token"], "x"))[0] == 401
    assert (await desk.send(fresh["token"], "x"))[0] == 202
    await desk.quiet(slot)


async def test_a_session_holds_a_limited_number(desk):
    slot = desk.open_chat()
    calls = [("POST", ROUTE, {"label": f"c{i}"}) for i in range(connections.MAX_PER_SESSION + 1)]
    answers = await _in_turn(desk, slot, *calls)
    assert [a["ok"] for a in answers] == [True] * connections.MAX_PER_SESSION + [False]
    assert answers[-1]["refused"] == "limit_reached"
    assert len(webhooks.token_store().public_entries()) == connections.MAX_PER_SESSION


@pytest.mark.parametrize("hours", [0, 721, "24", True, 1.5])
async def test_the_end_must_be_within_thirty_days(desk, hours):
    slot = desk.open_chat()
    [answer] = await _in_turn(
        desk, slot, ("POST", ROUTE, {"label": "x", "expires_in_hours": hours})
    )
    assert answer["code"] == "invalid_expiry"
    assert webhooks.token_store().public_entries() == []


@pytest.mark.parametrize("path", [ROUTE, f"{ROUTE}/rotate"])
async def test_a_session_with_no_running_turn_gets_no_secret(desk, path):
    desk.open_chat()
    status, answer = await desk.as_session("POST", path, {"label": "x", "id": "x"})
    assert (status, answer["refused"]) == (200, "not_the_owners_turn")


async def test_an_apps_turn_gets_no_secret(desk):
    slot = desk.open_chat()
    answers: list[dict] = []

    async def _tool() -> None:
        answers.append((await desk.as_session("POST", ROUTE, {"label": "x"}))[1])

    desk.agent.during = _tool
    await session_deliver.deliver(
        desk.state, slot, "make a webhook", session_deliver.app("sample-app")
    )
    await desk.quiet(slot)
    assert [a["refused"] for a in answers] == ["not_the_owners_turn"]
    assert webhooks.token_store().public_entries() == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", ROUTE),
        ("POST", ROUTE),
        ("POST", f"{ROUTE}/rotate"),
        ("POST", f"{ROUTE}/remove"),
    ],
)
async def test_only_an_attested_session_is_answered(desk, method, path):
    desk.open_chat()
    resp = await desk.client.request(method, path, json={}, headers={"X-Session-Key": SESSION})
    assert (resp.status, (await resp.json())["code"]) == (403, "internal_secret_required")
    status, answer = await desk.as_session(method, path, {}, **{"X-Unattested": "1"})
    assert (status, answer["ok"], answer["refused"]) == (200, False, "identity")


async def test_a_session_with_no_dashboard_chat_is_refused(desk):
    """A chat opened from Slack runs under Slack's own key: no chat answers a send there."""
    status, answer = await desk.as_session("POST", ROUTE, {"label": "x"}, session="slack:1.2")
    assert (status, answer.get("ok", False)) in ((200, False), (400, False))
    assert webhooks.token_store().public_entries() == []


async def test_a_session_ends_its_own_with_no_turn_running(desk):
    slot = desk.open_chat()
    [made] = await _in_turn(desk, slot, ("POST", ROUTE, {"label": "mine"}))
    _, answer = await desk.as_session("POST", f"{ROUTE}/remove", {"id": made["connection"]["id"]})
    assert answer == {"ok": True}
    assert (await desk.send(made["token"], "x"))[0] == 401

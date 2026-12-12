"""``POST /api/agent-ask/watch``: one long-poll over many cards, each checked
against its own caller's signed token, returning which ended and no answer text."""

from __future__ import annotations

import asyncio
import json

import pytest
from test_ask_question_blocking import QUESTIONS, SK, _HandlerState, _request

from kiro_crew.dashboard.handlers import agent_ask_watch as route
from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator

OTHER = "dashboard:chat-2"


@pytest.fixture(autouse=True)
def _tokens(_floor_monkeypatch):
    """A token verifies to the key it names, ``tok:<key>``."""
    _floor_monkeypatch.setattr(
        route, "verify_session_token", lambda t: t[4:] if t.startswith("tok:") else ""
    )
    _floor_monkeypatch.setattr(
        route, "ASK_WAIT_SLICE_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    _floor_monkeypatch.setattr(route, "sel", lambda: _Audit)


class _Audit:
    rows: list = []

    @classmethod
    def log_api_access(cls, **row):
        cls.rows.append(row)


async def _opened(*owners: str) -> _HandlerState:
    st = _HandlerState()
    for i, owner in enumerate(owners):
        await QuestionCoordinator.open_agent_ask(st, f"a{i}", "chat-1", owner, QUESTIONS)
    return st


def _ticket(ask_id: str, key: str, token: str | None = None) -> dict:
    return {"ask_id": ask_id, "session_key": key, "token": token or f"tok:{key}"}


async def _watch(st, tickets, *, internal=True):
    resp = await route.api_agent_ask_watch(_request(st, {"asks": tickets}, internal=internal))
    return resp.status, json.loads(resp.body)


def test_only_an_internal_caller_may_watch():
    async def go():
        st = await _opened(SK)
        return await _watch(st, [_ticket("a0", SK)], internal=False)

    status, body = asyncio.run(go())
    assert status == 403
    assert body["code"] == "internal_callers_only"


def test_a_card_is_named_only_by_its_own_callers_token():
    async def go():
        st = await _opened(SK, OTHER)
        forged = [_ticket("a1", SK), _ticket("a1", OTHER, token="tok:" + SK), _ticket("a0", SK)]
        before = st._agent_asks["a1"]["last_poll"]
        status, body = await _watch(st, forged)
        return status, body, before, st._agent_asks["a1"]["last_poll"]

    status, body, before, after = asyncio.run(go())
    assert status == 200
    assert body == {"ready": [], "missing": ["a1", "a1"]}
    assert after == before  # a forged entry does not keep another session's card alive
    assert _Audit.rows[-1]["outcome"] == "denied"


def test_an_answer_ends_the_wait_and_names_only_the_card():
    async def go():
        st = await _opened(SK, SK)
        # Set a second back, far inside the stale bound: two clock reads can tie on a
        # coarse clock (Windows' monotonic), so the order is set, not raced.
        polled = st._agent_asks["a0"]["last_poll"] - 1.0
        st._agent_asks["a0"]["last_poll"] = polled
        task = asyncio.create_task(_watch(st, [_ticket("a0", SK), _ticket("a1", SK)]))
        await asyncio.sleep(0)
        QuestionCoordinator.resolve(st, "a1", {"Which colour?": "Red"})
        status, body = await task
        return status, body, polled, st._agent_asks["a0"]["last_poll"]

    status, body, polled, after = asyncio.run(go())
    assert (status, body) == (200, {"ready": ["a1"], "missing": []})
    assert after > polled  # a live card it named counts as polled
    assert "answers" not in json.dumps(body)


def test_a_list_past_the_bound_is_refused_whole():
    async def go():
        st = await _opened(SK)
        return await _watch(st, [_ticket("a0", SK)] * (route.WATCH_MAX_ASKS + 1))

    status, body = asyncio.run(go())
    assert status == 400
    assert body["code"] == "invalid_ask_list"

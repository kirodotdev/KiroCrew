"""``POST /api/agent-ask/watch``: one long-poll over many cards, each checked
against its own caller's signed token, returning which ended and no answer text."""

from __future__ import annotations

import asyncio
import json

import aiohttp
import pytest
from aiohttp import web
from test_ask_question_blocking import QUESTIONS, SK, _HandlerState, _request

from kiro_crew.dashboard.handlers import agent_ask_watch as route
from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator
from kiro_crew.testing.wait import async_wait_until, default_timeout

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


def _callbacks(st, *ask_ids: str) -> list[int]:
    """How many callbacks each card's own future holds: a live shield adds one."""
    return [len(st._agent_asks[a]["future"]._callbacks or ()) for a in ask_ids]


def test_a_batch_with_an_ended_card_leaves_no_shield_on_the_pending_ones():
    async def go():
        st = await _opened(SK, SK, SK, SK)
        before = _callbacks(st, "a1", "a2", "a3")
        QuestionCoordinator.resolve(st, "a0", {"Which colour?": "Red"})
        tickets = [_ticket(f"a{i}", SK) for i in range(4)]
        bodies = [await _watch(st, tickets) for _ in range(5)]
        return bodies, before, _callbacks(st, "a1", "a2", "a3")

    bodies, before, after = asyncio.run(go())
    assert all(body == (200, {"ready": ["a0"], "missing": []}) for body in bodies)
    assert after == before


def test_a_watch_cancelled_while_waiting_leaves_no_shield_behind(_floor_monkeypatch):
    # A slice as long as a lost run's bound: the request is still waiting when cancelled.
    _floor_monkeypatch.setattr(route, "ASK_WAIT_SLICE_SECS", default_timeout())

    async def go():
        st = await _opened(SK, SK, SK)
        before = _callbacks(st, "a0", "a1", "a2")
        task = asyncio.create_task(_watch(st, [_ticket(f"a{i}", SK) for i in range(3)]))
        await async_wait_until(lambda: _callbacks(st, "a0", "a1", "a2") != before)
        waiting = _callbacks(st, "a0", "a1", "a2")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return before, waiting, _callbacks(st, "a0", "a1", "a2")

    before, waiting, after = asyncio.run(go())
    assert waiting != before  # the request did wait on them
    assert after == before


def test_a_watch_that_times_out_leaves_no_shield_behind():
    """No card ends inside the (shortened) slice: the request answers empty and
    every shield it made is gone."""

    async def go():
        st = await _opened(SK, SK, SK)
        before = _callbacks(st, "a0", "a1", "a2")
        body = await _watch(st, [_ticket(f"a{i}", SK) for i in range(3)])
        await asyncio.sleep(0)  # one turn: a cancelled shield detaches on the next one
        return body, before, _callbacks(st, "a0", "a1", "a2")

    body, before, after = asyncio.run(go())
    assert body == (200, {"ready": [], "missing": []})
    assert after == before


def test_the_cards_of_a_backend_that_ended_end_too(_floor_monkeypatch):
    """gatewayd was killed with a card open: an answer would reach no call, so the card
    leaves the screen instead of taking one."""
    _floor_monkeypatch.setattr(route, "ASK_WAIT_SLICE_SECS", default_timeout())
    _floor_monkeypatch.setattr(route, "_LOOK_SECS", 0.01)  # flake-ok: a shortened poll interval
    _floor_monkeypatch.setattr(route, "_CUT_GRACE_SECS", 0.0)

    async def go():
        st = await _opened(SK, OTHER)
        before = _callbacks(st, "a0")

        async def watch(request):
            request["internal_auth"] = True
            return await route.api_agent_ask_watch(request)

        app = web.Application()
        app["state"] = st
        app.router.add_post("/watch", watch)
        # As the dashboard serves it: a handler outlives its client (``TestServer`` would
        # cancel it at the cut).
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            url = "http://127.0.0.1:%d/watch" % runner.addresses[0][1]
            async with aiohttp.ClientSession() as backend:
                asks = {"asks": [_ticket("a0", SK)]}
                sent = asyncio.create_task(backend.post(url, json=asks))
                await async_wait_until(lambda: _callbacks(st, "a0") != before)
                sent.cancel()  # its connection closes with no answer read
                await async_wait_until(lambda: st._agent_asks["a0"]["future"].done())
        finally:
            await runner.cleanup()
        return st

    st = asyncio.run(go())
    assert st._agent_asks["a0"]["reason"] == "expired" and "a0" not in st._pending_questions
    assert "a1" in st._pending_questions, "a card the request did not name stays"


def test_a_card_its_call_polls_after_the_cut_stays(_floor_monkeypatch):
    """The request failed and the backend lives: its call polls its own card."""
    _floor_monkeypatch.setattr(route, "_CUT_GRACE_SECS", 0.0)

    async def go():
        st = await _opened(SK, SK)
        ending = asyncio.create_task(route._end_unpolled(st, ["a0", "a1"]))
        await asyncio.sleep(0)  # it has read when each was polled last
        st._agent_asks["a0"]["last_poll"] += 1.0
        await ending
        return st

    assert set(asyncio.run(go())._pending_questions) == {"a0"}


def test_a_card_whose_backend_ended_between_two_requests_ends_too(_floor_monkeypatch):
    """The request was answered before gatewayd was killed, so no connection was cut: the
    card ends once nothing polls it, and one that is polled stays."""
    _floor_monkeypatch.setattr(route, "_LEFT_SECS", 0.0)
    _floor_monkeypatch.setattr(route, "_CUT_GRACE_SECS", 0.0)

    async def go():
        st = await _opened(SK, SK)
        route._mark_polled(st, ["a0", "a1"])
        st._agent_asks["a1"]["last_poll"] += default_timeout()
        await async_wait_until(lambda: st._agent_asks["a0"]["future"].done())
        return st._agent_asks["a0"]["reason"], set(st._pending_questions)

    reason, pending = asyncio.run(go())
    assert reason == "expired"
    assert pending == {"a1"}, "a card its call polled later stays"


def test_a_card_unpolled_while_the_computer_slept_waits_for_one_more_poll(_floor_monkeypatch):
    """Windows' clock counts the sleep, so on waking every open card looks long unpolled."""
    graces: list[list[str]] = []

    async def go():
        st = await _opened(SK)

        async def polled_in_the_grace(state, ask_ids):
            graces.append(ask_ids)
            state._agent_asks["a0"]["last_poll"] += 2 * default_timeout()

        _floor_monkeypatch.setattr(route, "_end_unpolled", polled_in_the_grace)
        st._agent_asks["a0"]["last_poll"] -= default_timeout()
        watch = asyncio.create_task(route._end_when_left(st, "a0"))
        await async_wait_until(lambda: bool(graces))
        await asyncio.sleep(0)
        waits = not watch.done()
        watch.cancel()
        return waits, set(st._pending_questions)

    _floor_monkeypatch.setattr(route, "_LEFT_SECS", default_timeout())
    assert asyncio.run(go()) == (True, {"a0"})
    assert graces == [["a0"]]


def test_a_card_is_watched_for_its_caller_once():
    async def go():
        st = await _opened(SK)
        route._mark_polled(st, ["a0"])
        watch = st._agent_asks["a0"]["left_watch"]
        route._mark_polled(st, ["a0"])
        return watch is st._agent_asks["a0"]["left_watch"]

    assert asyncio.run(go())

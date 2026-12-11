"""A browser step on the live view, over its two routes (``browser_step_ask``).

Pinned: only the dashboard owner presses Allow once, Trust or Deny, never the
internal secret the agent's tool holds; ``chat_reply`` ends the steps that
waited when the person pressed send, never one opened after;
the parked poll reads only its own session's step and may withdraw it; the live
card carries the oldest waiting step and nothing typed.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_browser_live_routes import _app, _post

from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.browser_harness import step_approval as sa
from kiro_crew.dashboard import browser_step_notice
from kiro_crew.dashboard.handlers import browser_ask
from kiro_crew.dashboard.handlers import browser_step_ask as steps

pytestmark = pytest.mark.asyncio

KEY = "chat-1"
SESSION = "dashboard:chat-1"


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(steps, "_audit", lambda *_a, **_k: None)
    lh.reset_live_hub()
    yield
    lh.reset_live_hub()


class _Marks:
    _slots: dict[str, Any] = {KEY: SimpleNamespace(display_title="")}

    def __init__(self) -> None:
        self.notification_bus = SimpleNamespace(push=lambda _p: None)

    def mark_question_pending(self, *_a: Any, **_k: Any) -> None:
        return None

    def clear_question_pending(self, *_a: Any, **_k: Any) -> bool:
        return True


async def _one_window(_event: str, _data: Any) -> int:
    return 1


async def _open(trust_host: str = "") -> sa.StepApproval:
    hub = lh.get_live_hub()
    hub._session(KEY).state = "live"
    if hub._publish is None:
        hub.bind(_one_window, None)
    step_id = await steps.open_step(
        _Marks(), SESSION, KEY, "cdp", b"d", "cdp Page.reload {}", trust_host=trust_host
    )
    step = steps.find(SESSION, step_id)
    assert step is not None
    return step


async def _answer(body: dict[str, Any], kind: str = "owner") -> tuple[int, dict[str, Any]]:
    app, _wire = _app(kind)
    async with TestClient(TestServer(app)) as client:
        return await _post(client, "/api/browser/ask/answer", {"session_key": KEY, **body})


def _poll_app() -> web.Application:
    @web.middleware
    async def internal(request: web.Request, handler: Any) -> Any:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app.router.add_post("/api/browser/ask/poll", browser_ask.api_browser_ask_poll)
    return app


async def _poll(body: dict[str, Any]) -> dict[str, Any]:
    async with TestClient(TestServer(_poll_app())) as client:
        _status, out = await _post(client, "/api/browser/ask/poll", body)
    return out


async def test_the_owner_presses_and_the_parked_poll_reads_the_outcome() -> None:
    step = await _open(trust_host="app.example")
    wire = lh.live_event(lh.get_live_hub().get(KEY))["approval"]  # type: ignore[arg-type]
    assert wire["id"] == step.id and wire["trust_host"] == "app.example"
    assert set(wire) == {"id", "op", "shown", "hidden", "position", "count", "upto", "trust_host"}
    assert await _answer({"ask_id": step.id, "action": "trust"}) == (
        200,
        {"ok": True, "outcome": sa.TRUSTED},
    )
    assert await _poll({"session_key": SESSION, "ask_id": step.id}) == {
        "done": True,
        "outcome": sa.TRUSTED,
    }
    # Answered once: a second press is stale.
    assert (await _answer({"ask_id": step.id, "action": "deny"}))[0] == 409


@pytest.mark.parametrize("kind", ["internal", "app", "anon"])
async def test_nobody_but_the_owner_can_press(kind: str) -> None:
    step = await _open()
    status, _out = await _answer({"ask_id": step.id, "action": "allow"}, kind=kind)
    assert status == 403 and not step.outcome


async def test_a_press_that_is_not_one_of_the_three_is_refused() -> None:
    step = await _open()
    assert (await _answer({"ask_id": step.id, "action": "yes please"}))[0] == 400
    assert (await _answer({"ask_id": step.id, "action": "trust"}))[0] == 400
    assert not step.outcome


@pytest.mark.parametrize("reason", ["composer", "queued"])
async def test_a_chat_message_ends_every_waiting_step(reason: str) -> None:
    first, second = await _open(), await _open()
    upto = lh.live_event(lh.get_live_hub().get(KEY))["approval"]["upto"]  # type: ignore[arg-type,index]
    status, out = await _answer({"action": "chat_reply", "reason": reason, "upto": upto})
    assert (status, out) == (200, {"ok": True, "ended": 2})
    assert first.outcome == second.outcome == reason


async def test_a_late_send_receipt_leaves_the_step_its_own_turn_opened() -> None:
    # The view's upto at the press names the step that waited then; the message's
    # own turn opens a second before the receipt comes back.
    waited = await _open()
    upto = lh.live_event(lh.get_live_hub().get(KEY))["approval"]["upto"]  # type: ignore[arg-type,index]
    opened_after = await _open()
    status, out = await _answer({"action": "chat_reply", "reason": "composer", "upto": upto})
    assert (status, out) == (200, {"ok": True, "ended": 1})
    assert waited.outcome == sa.COMPOSER and not opened_after.outcome


@pytest.mark.parametrize("upto", [None, "3", -1, True])
async def test_a_chat_reply_without_a_press_time_bound_is_refused(upto: Any) -> None:
    step = await _open()
    body = {"action": "chat_reply", "reason": "composer"}
    if upto is not None:
        body["upto"] = upto
    assert (await _answer(body))[0] == 400 and not step.outcome


async def test_the_poll_reads_only_its_own_session_and_may_withdraw() -> None:
    step = await _open()
    other = await _poll({"session_key": "dashboard:chat-2", "ask_id": step.id})
    assert other == {"done": True, "outcome": "cancelled"} and not step.outcome
    out = await _poll({"session_key": SESSION, "ask_id": step.id, "withdraw": True})
    assert out == {"done": True, "outcome": sa.CANCELLED}
    assert steps.find(SESSION, step.id) is None


async def test_the_live_card_shows_the_oldest_waiting_step_and_how_many_wait() -> None:
    first, _ = await _open(), await _open()
    wire = lh.live_event(lh.get_live_hub().get(KEY))["approval"]  # type: ignore[arg-type]
    assert (wire["id"], wire["position"], wire["count"]) == (first.id, 1, 2)
    first.settle(sa.DENIED)
    await asyncio.sleep(0)
    wire = lh.live_event(lh.get_live_hub().get(KEY))["approval"]  # type: ignore[arg-type]
    assert wire["count"] == 1 and wire["id"] != first.id


async def test_a_step_before_any_tab_still_gets_a_card_to_sit_on() -> None:
    # An http_get as the turn's first step: the session has no state yet.
    hub = lh.get_live_hub()
    hub._session(KEY)
    hub.bind(_one_window, None)
    step_id = await steps.open_step(_Marks(), SESSION, KEY, "http_get", b"d", "http_get https://a/")
    assert step_id and lh.live_event(hub.get(KEY))["approval"]["id"] == step_id  # type: ignore[arg-type]


@pytest.mark.parametrize("before", [lh.STATE_WAITING_ALLOW, lh.STATE_ERROR, lh.STATE_DONE])
async def test_a_step_puts_a_card_that_would_drop_it_back_live(before: str) -> None:
    # A Chrome Allow sheet already answered, or a card a failed start ended.
    hub = lh.get_live_hub()
    hub._session(KEY).state = before
    hub.bind(_one_window, None)
    step_id = await steps.open_step(_Marks(), SESSION, KEY, "http_get", b"d", "http_get https://a/")
    session = hub.get(KEY)
    assert session is not None and session.state == lh.STATE_LIVE
    assert lh.live_event(session)["approval"]["id"] == step_id  # type: ignore[index]


async def test_no_window_refuses_the_step_and_sends_no_note(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes: list[str] = []
    _floor_monkeypatch.setattr(
        browser_step_notice, "step_waiting", lambda _s, _k, step_id, _t: notes.append(step_id)
    )

    async def _no_window(_event: str, _data: Any) -> int:
        return 0

    hub = lh.get_live_hub()
    hub._session(KEY).state = "live"
    hub.bind(_no_window, None)
    assert await steps.open_step(_Marks(), SESSION, KEY, "cdp", b"d", "cdp Page.reload {}") == ""
    assert notes == []
    assert lh.live_event(hub.get(KEY))["approval"] is None  # type: ignore[arg-type]


async def test_a_step_answered_while_its_view_goes_out_sends_no_note(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes: list[str] = []
    _floor_monkeypatch.setattr(
        browser_step_notice, "step_waiting", lambda _s, _k, step_id, _t: notes.append(step_id)
    )
    hub = lh.get_live_hub()

    async def _denied_elsewhere(_event: str, _data: Any) -> int:
        # Another window presses Deny before this publication returns.
        for step in list(hub._session(KEY).approvals):
            step.settle(sa.DENIED)
        return 1

    hub._session(KEY).state = "live"
    hub.bind(_denied_elsewhere, None)
    step_id = await steps.open_step(_Marks(), SESSION, KEY, "cdp", b"d", "cdp Page.reload {}")
    assert step_id and notes == []

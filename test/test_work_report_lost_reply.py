"""A work-ledger write whose reply is lost lands once, and the tool says so.

The tool half (``mcp_work``) posts through ``gateway._post`` and stops waiting at the
client timeout. The route goes on: it waits for the board lock and finishes the
write after the client stopped waiting, because the gateway does not cancel a
handler whose client went away. Each write therefore carries one request id
(``mcp_work_once``), is resent under it while the reply is lost, and the route
answers a resend from the first post's kept reply (``session_control_replay.once``).

Driven end to end: the real tool, the real loopback client, the gateway's own runner,
and the real routes and store. The stall is the board lock, held by the test, which
is what a slower ledger write ahead of this one does. Each test names the posts
whose reply it loses, by write and attempt, and only those get a shortened client
timeout; every other post keeps the wait the tool gives it. A route that raises after
it wrote reaches the tool as aiohttp's bare 500 page, and reads as a lost reply too.
The last two tests call a route's gate directly, without the server.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import mcp_core, mcp_work, mcp_work_once
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control_replay as replay
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.slowloris import build_hardened_runner
from kiro_crew.mcp_core_parts import gateway
from kiro_crew.metrics import work as work_metrics
from kiro_crew.testing.wait import async_wait_until, await_until

CONDUCTOR = "chat-b067-conductor"
WORKER = "chat-b067-worker"

#: A lost post's client timeout. The route is held on the board lock until the test
#: has seen what it waits for, so this post's reply is lost whatever the host's speed.
_LOST_S = 0.5

#: The real client, bound at import: the conftest floor replaces ``mcp_core._post``
#: (and so ``gateway._post``) with a recorder for every test, and this module needs
#: the real one, pointed at its own server.
_REAL_POST = gateway._post


class _Slot:
    def __init__(self, created_by: str) -> None:
        self._created_by = created_by
        self.workspace = "default"
        self.running = False


_SLOTS: dict[str, _Slot] = {}


@pytest.fixture(autouse=True)
def _ledger(tmp_path, _floor_monkeypatch):
    """An isolated data home and the route gates ``test_work_ledger_tools`` opens."""
    mp = _floor_monkeypatch
    mp.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_recognize_session", _recognized)
    mp.setattr(routes, "_is_restricted_session", lambda *a: False)
    mp.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    mp.setattr(routes.crew_log_emit, "enabled", lambda: True)
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    mp.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    mp.setattr(mcp_work_once, "PAUSE_S", 0.0)
    _SLOTS.clear()
    yield
    _SLOTS.clear()


def _state() -> MagicMock:
    state = MagicMock()
    state.get_slot = MagicMock(side_effect=lambda key: _SLOTS.get(key))
    return state


async def _record(sk: str, body: dict[str, Any]) -> dict[str, Any]:
    """A conductor write straight through the route (setup, not under test)."""
    app = web.Application()
    app["state"] = _state()
    req = make_mocked_request(
        "POST", "/api/work-ledger/record", app=app, headers={"X-Session-Key": sk}
    )
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    resp = await routes.api_work_ledger_record(req)
    out = json.loads(resp.text)
    assert resp.status == 200, out
    return out


async def _bound_item() -> str:
    await _record(CONDUCTOR, {"action": "goal", "goal": "b067", "round": 1})
    created = await _record(
        CONDUCTOR, {"action": "create", "title": "b067", "acceptance": {"kind": "human_approval"}}
    )
    item_id = created["item"]["item_id"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    await _record(CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": WORKER})
    return item_id


class _Gateway:
    """What the test server saw: each post's ``(action, attempt)`` as it arrived, and
    each reply's status and text as it ended."""

    def __init__(self) -> None:
        self.arrived: list[tuple[str, int]] = []
        self.finished: list[int] = []
        self.replies: list[tuple[int, str]] = []
        #: The ``(action, attempt)`` posts whose client gives up after ``_LOST_S``.
        #: Keyed on the write as well as the attempt: each write of a verdict and its
        #: close starts at attempt 0, and only the lost one may be cut short.
        self.lose: set[tuple[str, int]] = set()


def _write_of(body: dict[str, Any] | None) -> tuple[str, int]:
    """A post's ``(action, attempt)``; a report carries no action."""
    body = body or {}
    return str(body.get("action") or "report"), int(body.get(mcp_work_once.ATTEMPT_FIELD) or 0)


@pytest_asyncio.fixture
async def gw(monkeypatch):
    """The two write routes on a loopback server, and the work tools pointed at it."""
    seen = _Gateway()

    @web.middleware
    async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
        # What ``token_auth`` sets for a verified internal-secret caller.
        request["internal_auth"] = True
        seen.arrived.append(_write_of(await request.json()))
        try:
            resp = await handler(request)
        except BaseException:
            seen.finished.append(-1)
            raise
        seen.finished.append(resp.status)
        seen.replies.append((resp.status, getattr(resp, "text", None) or ""))
        return resp

    app = web.Application(middlewares=[_internal])
    app["state"] = _state()
    app.router.add_post("/api/work-ledger/report", routes.api_work_report)
    app.router.add_post("/api/work-ledger/record", routes.api_work_ledger_record)
    # The gateway's own runner, not aiohttp's TestServer: TestServer cancels a
    # handler whose client went away, and the gateway's runner does not.
    runner = build_hardened_runner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    host, port = runner.addresses[0][:2]
    # Through the facade, which carries each patch to every owner that binds the name.
    monkeypatch.setattr(mcp_core, "_resolve_api_target", lambda: (f"http://{host}:{port}", ""))
    monkeypatch.setattr(mcp_core, "_internal_secret", lambda: "secret")
    monkeypatch.setattr(mcp_core, "_session_token_header", lambda: {})
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (WORKER, ""))

    def _post(
        path: str, body: dict | None = None, *, session_key: str | None = None, timeout: float = 30
    ) -> dict:
        if _write_of(body) in seen.lose:
            timeout = _LOST_S
        return _REAL_POST(path, body, session_key=session_key, timeout=timeout)

    monkeypatch.setattr(mcp_work, "_post", _post)
    try:
        yield seen
    finally:
        await runner.cleanup()


def _tool(name: str, args: dict[str, Any]) -> asyncio.Future[str]:
    """The tool call, off the loop the gateway runs on."""
    return asyncio.ensure_future(asyncio.to_thread(mcp_work._call_tool_inner, name, args))


async def _first_reply_lost(
    seen: _Gateway, name: str, args: dict[str, Any], *, write: str = ""
) -> str:
    """Call *name* while a slower write holds the board, until its resend arrives.

    The reply of *write*'s first post (by default the call's own action, or
    ``report``) is lost; the resend waits on that post, which finishes once the test
    lets go of the lock. Every other post keeps the wait the tool gives it.
    """
    lost = write or str(args.get("action") or "report")
    seen.lose = {(lost, 0)}
    async with routes._board_lock(CONDUCTOR):
        call = _tool(name, args)
        await async_wait_until(lambda: (lost, 1) in seen.arrived, describe=lambda: seen.arrived)
    return await await_until(call, what=f"the {name} call")


def _events(item_id: str, kind: str) -> list[tuple[str | None, str]]:
    return [(e.status, e.text) for e in wl.read_events(CONDUCTOR, item_id) if e.kind == kind]


@pytest.mark.asyncio
async def test_a_report_whose_first_reply_was_lost_is_recorded_once(gw):
    item_id = await _bound_item()
    sent = {"status": "question", "summary": "repro ready; options A/B/C"}

    reply = await _first_reply_lost(gw, "work_report", sent)

    assert reply == f"Recorded. status=question item={item_id}", reply
    await async_wait_until(lambda: len(gw.finished) == 2, describe=lambda: gw.finished)
    assert gw.finished == [200, 200]
    assert _events(item_id, "report") == [("question", sent["summary"])]


@pytest.mark.asyncio
async def test_a_done_whose_first_reply_was_lost_is_accepted_without_a_refusal(gw):
    """chat-1857: the conductor accepted the copy the worker was told had failed, and
    the worker's resend was refused ``item_closed``. Told the truth, it sends none."""
    item_id = await _bound_item()
    done = {"status": "done", "summary": "fixed", "artifacts": {"commit": "abc1234"}}

    reply = await _first_reply_lost(gw, "work_report", done)
    assert reply == f"Recorded. status=done item={item_id}", reply
    await _record(CONDUCTOR, {"action": "verdict", "item_id": item_id, "verdict": "pass"})
    await _record(CONDUCTOR, {"action": "close", "item_id": item_id, "state": "accepted"})

    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.state == "accepted"
    assert _events(item_id, "report") == [("done", "fixed")]
    assert all(status == 200 for status in gw.finished), gw.finished


@pytest.mark.asyncio
async def test_a_conductor_write_whose_first_reply_was_lost_is_recorded_once(gw, monkeypatch):
    item_id = await _bound_item()
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (CONDUCTOR, ""))
    args = {"action": "decide", "item_id": item_id, "decision": "take option A"}

    reply = await _first_reply_lost(gw, "work_ledger_record", args)

    assert reply.startswith(f"Recorded decide. item={item_id}"), reply
    assert "Warning" not in reply, reply
    assert _events(item_id, "decision") == [(None, "take option A")]


@pytest.mark.asyncio
async def test_when_every_reply_is_lost_the_tool_says_it_may_still_be_recorded(gw):
    """No resend gets an answer in time either; the report still lands once."""
    item_id = await _bound_item()
    gw.lose = {("report", attempt) for attempt in range(mcp_work_once.MAX_ATTEMPTS)}
    sent = {"status": "question", "summary": "repro ready; options A/B/C"}

    async with routes._board_lock(CONDUCTOR):
        reply = await await_until(_tool("work_report", sent), what="the work_report call")

    tries = mcp_work_once.MAX_ATTEMPTS
    assert reply.startswith(f"Error: no reply from the gateway after {tries} tries"), reply
    assert "Your report may still be recorded" in reply, reply
    assert "read work_brief" in reply, reply
    assert "could not" not in reply, reply
    # Released, the first post records the report and each resend replays it.
    await async_wait_until(lambda: len(gw.finished) == tries, describe=lambda: gw.finished)
    assert gw.finished == [200] * tries
    assert _events(item_id, "report") == [("question", sent["summary"])]


@pytest.mark.asyncio
async def test_a_close_with_a_verdict_lands_both_writes_once(gw, monkeypatch):
    """The verdict's reply is lost; the close goes out under its own id after it."""
    item_id = await _bound_item()
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (CONDUCTOR, ""))
    args = {"action": "close", "item_id": item_id, "state": "accepted", "verdict": "pass"}

    reply = await _first_reply_lost(gw, "work_ledger_record", args, write="verdict")

    assert reply.startswith(f"Recorded close. item={item_id} state=accepted"), reply
    assert gw.arrived == [("verdict", 0), ("verdict", 1), ("close", 0)]
    assert [kind for kind in ("verdict", "close") if _events(item_id, kind)] == [
        "verdict",
        "close",
    ]
    assert len(_events(item_id, "verdict")) == 1


@pytest.mark.asyncio
async def test_a_resend_from_a_caller_refused_since_the_first_post_gets_no_replay(gw, monkeypatch):
    """The resend passes the caller gate again: a kept reply never reaches a session
    the gate now refuses, here one switched to a restricted mode between the posts."""
    item_id = await _bound_item()
    sent = {"status": "question", "summary": "repro ready; options A/B/C"}
    gw.lose = {("report", 0)}
    real_lock = routes._board_lock
    queued = asyncio.Event()

    def _lock(slot: str) -> Any:
        # The first post asks for the board only after it passed the caller gate.
        queued.set()
        return real_lock(slot)

    async with real_lock(CONDUCTOR):
        monkeypatch.setattr(routes, "_board_lock", _lock)
        call = _tool("work_report", sent)
        await await_until(queued, what="the first post reaching the board lock")
        await async_wait_until(lambda: ("report", 1) in gw.arrived, describe=lambda: gw.arrived)
        monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: True)
    reply = await await_until(call, what="the work_report call")

    await async_wait_until(lambda: len(gw.replies) == 2, describe=lambda: gw.replies)
    # The first post's 200 (its client already gone) and the resend's refusal.
    assert sorted(status for status, _text in gw.replies) == [200, 403], gw.replies
    refused = json.loads(next(text for status, text in gw.replies if status == 403))
    assert refused["code"] == "restricted_session", refused
    assert "replay" not in refused, refused
    # The first post landed; the tool, told nothing about it, does not call it failed.
    assert reply.startswith("Error: no reply from the gateway after 2 tries"), reply
    assert _events(item_id, "report") == [("question", sent["summary"])]


@pytest.mark.asyncio
async def test_a_report_whose_route_raised_after_recording_is_not_called_refused(gw, monkeypatch):
    """Told "could not record your report", the worker sends it again and its conductor
    gets it twice. The tool says it may be recorded, at once, and posts it once."""
    item_id = await _bound_item()

    def _raise(*a: Any) -> None:
        raise RuntimeError("bookkeeping after the write failed")

    monkeypatch.setattr(work_metrics, "record_report", _raise)
    sent = {"status": "question", "summary": "repro ready; options A/B/C"}

    reply = await await_until(_tool("work_report", sent), what="the work_report call")

    assert "could not" not in reply, reply
    assert "Your report may still be recorded" in reply, reply
    assert "Do NOT send it again yet: read work_brief" in reply, reply
    assert replay._FIRST_ATTEMPT_FAILED["error"] in reply, reply
    assert (gw.arrived, gw.finished) == ([("report", 0)], [-1])
    assert _events(item_id, "report") == [("question", sent["summary"])]


@pytest.mark.asyncio
async def test_a_refusal_the_report_route_wrote_at_503_still_reads_as_refused(gw, monkeypatch):
    """The crew log did not take the report and the route undid it: a coded 503."""
    item_id = await _bound_item()
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: False)
    sent = {"status": "question", "summary": "repro ready; options A/B/C"}

    reply = await await_until(_tool("work_report", sent), what="the work_report call")

    assert reply.startswith("Error: could not record your report:"), reply
    assert "[crew_log_unrecorded]" in reply, reply
    assert (gw.arrived, gw.finished) == ([("report", 0)], [503])
    assert _events(item_id, "report") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route, path",
    [
        (routes.api_work_report, "/api/work-ledger/report"),
        (routes.api_work_ledger_record, "/api/work-ledger/record"),
    ],
)
async def test_a_caller_without_the_internal_secret_keeps_no_reply(route, path):
    """Refused before the replay table is touched, so it cannot fill the shared table."""
    app = web.Application()
    app["state"] = _state()
    request = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": WORKER})
    body = {"status": "progress", "summary": "s", "request_id": "a" * 32, "request_attempt": 0}
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]

    resp = await route(request)

    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "internal_auth_required"
    assert not replay._kept


@pytest.mark.asyncio
async def test_a_record_replay_is_withheld_from_a_code_channel_conductor(monkeypatch):
    """The kept reply may predate the code-channel route, so it is not replayed there."""

    async def _admitted(request: web.Request, operation: str, **_kw: object) -> tuple[str, None]:
        return CONDUCTOR, None

    monkeypatch.setattr(routes, "_caller_key", _admitted)
    monkeypatch.setattr(routes, "_code_channel_caller", lambda request: True)
    request = make_mocked_request("POST", "/api/work-ledger/record")
    refused = await routes._readmit_caller(request, "work_ledger_record", {})
    assert refused is not None and refused.status == 403
    assert json.loads(refused.text)["code"] == "channel_session"
    # A report's reply names only the item and its status, so it is replayed.
    assert await routes._readmit_caller(request, "work_report", {}) is None

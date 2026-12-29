"""A session-control call whose route raised is an unknown outcome, never a refusal.

aiohttp answers a route that raised with a bare 500 page and no code, which
``_post_once`` raised as a refusal: "could not send" for a message already delivered.
It is told at once in the replay table's words and not posted again. Driven over
loopback HTTP: the real replay table, error decoder and tool table.
"""

from __future__ import annotations

import asyncio
import io
import json
import urllib.error
from email.message import Message
from typing import Any
from urllib.request import Request

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew import loopback_http, mcp_session_once
from kiro_crew.dashboard import session_control_replay
from kiro_crew.mcp_core_parts.gateway import _http_error_body
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import DashboardRequest, InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SEND_ARGS = {"target": "chat-2", "message": "go"}
_BROADCAST_ARGS = {"targets": ["chat-2"], "message": "go", "mode": "queue"}
_CRASH_PAGE = b"500 Internal Server Error\n\nServer got itself in trouble"
#: (tool, args, replay op, what its unknown outcome reads)
_CASES = [
    ("session_send", _SEND_ARGS, "send", "may still have been delivered"),
    ("session_create", {"title": "worker"}, "create", "may still have been opened"),
    ("session_retry", {"target": "chat-2"}, "retry", "may still have been started again"),
    ("session_broadcast", _BROADCAST_ARGS, "broadcast", "may still have reached"),
]


async def _crash() -> web.Response:
    raise RuntimeError("bookkeeping after the side effect failed")


async def _coded_refusal() -> web.Response:
    return web.json_response({"error": "rolled back", "code": "x_failed"}, status=500)


async def _bare_conflict() -> web.Response:
    raise web.HTTPConflict()


async def _admit(_request, _op, _body) -> None: ...


class _Gateway:
    """Loopback session-control routes that act, then *answer*; replayed when *kept*."""

    def __init__(self, answer, kept: bool) -> None:
        self.posts = 0
        self.acted: list[str] = []
        app = web.Application()
        for _tool, _args, op, _unknown in _CASES:
            app.router.add_post(f"/api/session-control/{op}", self._route(op, answer, kept))
        self.server = TestServer(app)

    def _route(self, op: str, answer, kept: bool):
        async def _run() -> web.Response:
            self.acted.append(op)  # delivered, opened or restarted...
            return await answer()

        async def _handler(request: web.Request) -> web.Response:
            self.posts += 1
            if not kept:
                return await _run()
            return await session_control_replay.once(request, op, _run, readmit=_admit)

        return _handler

    def answer(self, req: DashboardRequest) -> Any:
        """One POST over HTTP, decoded as ``gateway._send`` decodes it."""
        http = Request(
            str(self.server.make_url(req.path)),
            data=json.dumps(req.body or {}).encode(),
            headers={"Content-Type": "application/json", "X-Session-Key": req.session_key or ""},
            method="POST",
        )
        try:
            with loopback_http.loopback_urlopen(http, timeout=FALLBACK_TIMEOUT_SECS) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return _http_error_body(exc)

    async def call(self, tool: str, args: dict[str, Any], routes: dict | None = None) -> str:
        await self.server.start_server()
        posts = {f"POST /api/session-control/{op}": self.answer for _t, _a, op, _u in _CASES}
        dash = InMemoryDashboardClient({"GET /api/chat/slots": [], **posts, **(routes or {})})
        ctx = ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
        try:
            return await asyncio.to_thread(TABLE.call, tool, args, ctx)
        finally:
            await self.server.close()


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mcp_session_once, "LOST_REPLY_PAUSE_SECS", 0.0)
    session_control_replay.reset_for_tests()
    yield lambda answer=_crash, kept=True: _Gateway(answer, kept)
    session_control_replay.reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "args", "op", "unknown"), _CASES, ids=[c[0] for c in _CASES])
async def test_a_route_that_raised_after_acting_is_not_reported_as_a_refusal(
    serve, tool, args, op, unknown
) -> None:
    gateway = serve()
    out = await gateway.call(tool, args)

    # Told it was refused, the Bot resends: a second delivery, session or turn.
    assert f"could not {op}" not in out, out
    assert unknown in out and "Do NOT" in out, out
    assert session_control_replay._FIRST_ATTEMPT_FAILED["error"] in out, out
    # Not posted again: a resend could only repeat that, or run the route twice.
    assert (gateway.posts, gateway.acted) == (1, [op])


@pytest.mark.asyncio
async def test_work_dispatch_reports_a_seed_whose_route_raised_as_unknown(serve) -> None:
    gateway = serve()
    args = {"title": "t", "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"}}
    args |= {"agent": "kirocrew-worker", "agent_kind": "template", "seed": "go"}
    routes = {
        "POST /api/work-ledger/record": {"item": {"item_id": "it_1"}},
        "POST /api/session-control/create": {"target": "chat-9"},
    }
    out = await gateway.call("work_dispatch", args, routes)

    assert gateway.acted == ["send"]
    assert "step=seed outcome=outcome_unknown" in out, out
    assert "a blind resend can seed it twice" in out, out
    assert "once the refusal is resolved" not in out, out


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [_coded_refusal, _bare_conflict], ids=["coded-500", "bare-409"])
async def test_a_refusal_the_route_wrote_still_reads_as_a_refusal(serve, answer) -> None:
    gateway = serve(answer)
    out = await gateway.call("session_send", _SEND_ARGS)

    assert gateway.posts == 1
    assert out.startswith("Error: could not send to that session"), out


@pytest.mark.asyncio
async def test_a_route_that_raised_with_no_reply_kept_is_not_run_again(serve) -> None:
    # No reply kept for the id (a restart, a full table): a resend would run it again.
    gateway = serve(kept=False)
    out = await gateway.call("session_send", _SEND_ARGS)

    assert "could not send" not in out and "may still have been delivered" in out, out
    assert (gateway.posts, gateway.acted) == (1, ["send"])


@pytest.mark.parametrize(
    ("status", "body", "fault"),
    [
        (500, _CRASH_PAGE, True),
        (502, b"", True),
        (500, b'{"detail": "no error key"}', True),
        (500, b'{"error": "rolled back", "code": "close_failed"}', False),
        (503, b'{"error": "reopen failed"}', False),
        (404, b"404: Not Found", False),
        (413, b"", False),
    ],
)
def test_only_a_5xx_the_route_did_not_answer_is_a_server_fault(status, body, fault) -> None:
    exc = urllib.error.HTTPError("http://x/", status, "x", Message(), io.BytesIO(body))
    assert bool(_http_error_body(exc).get("server_fault")) is fault

"""Every session tool that opens or delivers something survives a lost reply.

``test_session_control_lost_reply.py`` pins the replay for ``session_send`` and
``session_create``. The same lost reply (a slow gateway outlasting the client's
wait) repeats a fork, a broadcast, a continue, a note, and a crew create or send
when the caller retries. Pinned here, for each of those tools:

* a lost reply is resent under the same id, and the reply is reported;
* replies lost on every try say the work may have happened and must not be repeated;
* a resend the gateway did not replay is reported as a possible double;
* except a broadcast, which posts once and reports a lost reply without a resend;

and, for each of their routes, that a resend of the same id does the work once.
A close is not replayed, but its lost reply, or its route raising after it acted,
is still reported as a close that may still finish, never as a refusal, because its
repeat is refused once the first lands.
A last test lists every session-control route and fails when a new one is neither
replayed nor named with the reason it cannot do its work twice.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import urllib.error
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import mcp_session_once, remote_dispatch
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_control_replay
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.mcp_core_parts.gateway import _http_error_body
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_dashboard_session_runs import (
    BROADCAST_DELIVERY_BUDGET_SECS,
    BROADCAST_RESPONSE_MARGIN_SECS,
)
from kiro_crew.mcp_tools.dashboard_client import DashboardRequest, InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.validation import KIRO_CLI_MCP_TIMEOUT_MS

_LOST = {"error": "timed out", "transport_error": True}
_CALLER = "dashboard:chat-1-100"


def _http_error(status: int, body: bytes) -> urllib.error.HTTPError:
    """The error urllib raises for a gateway reply of *status* carrying *body*."""
    return urllib.error.HTTPError("http://127.0.0.1/api/x", status, "x", {}, io.BytesIO(body))


@pytest.fixture(autouse=True)
def _fresh_replays(_floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setattr(mcp_session_once, "LOST_REPLY_PAUSE_SECS", 0.0)
    # The crew tools are reachable only with the remote-dispatch preview on.
    _floor_monkeypatch.setattr(remote_dispatch, "remote_dispatch_enabled", lambda: True)
    session_control_replay.reset_for_tests()
    yield
    session_control_replay.reset_for_tests()


# ── The tools ────────────────────────────────────────────────────────────────

#: tool, args, route, the route's answer, a phrase of the success reply, the
#: "Do NOT ..." phrase of the all-lost reply, and the possible-double phrase.
_TOOLS = [
    pytest.param(
        "session_fork",
        {"source": "chat-2"},
        "POST /api/session-control/fork",
        {"ok": True, "source": "chat-2", "target": "chat-9", "title": "t", "messages": 3},
        "Forked `chat-2` into `chat-9`",
        "Do NOT fork it again",
        "a second fork may have been opened",
        id="fork",
    ),
    pytest.param(
        "session_continue",
        {"target": "chat-2"},
        "POST /api/session-control/continue",
        {"ok": True, "target": "chat-2", "body": "continued"},
        "Continue sent to `chat-2`",
        "Do NOT continue it again",
        "it may have been told to continue twice",
        id="continue",
    ),
    pytest.param(
        "session_set_note",
        {"target": "chat-2", "note": "green"},
        "POST /api/session-control/set-note",
        {"ok": True, "visibleDeferred": False, "contextSkipped": False},
        "Left the note in `chat-2`",
        "Do NOT leave it again",
        "the note may have been left twice",
        id="set_note",
    ),
    pytest.param(
        "session_create",
        {"crew": "lab", "title": "w"},
        "POST /api/session-control/create",
        {"target": "chat-77", "crew_name": "lab", "title": "w"},
        "Opened `chat-77` (w) on crew `lab`",
        "Do NOT create it again",
        "a second crew session may have been opened",
        id="crew_create",
    ),
    pytest.param(
        "session_send",
        {"crew": "lab", "target": "chat-77", "message": "go"},
        "POST /api/session-control/send",
        {"target": "chat-77", "crew_name": "lab", "delivered": True},
        "delivered (queued if busy) to `chat-77` on crew `lab`",
        "Do NOT send it again",
        "the message may have been delivered twice",
        id="crew_send",
    ),
]


def _lost_then(reply: dict[str, Any], *, echo: bool = True):
    """A route that loses its first reply, then answers *reply*."""
    calls = {"n": 0}

    def _answer(req: DashboardRequest) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return _LOST
        if not echo:
            return dict(reply)
        stamp = {"request_id": req.body["request_id"], "replay": "replayed", "replay_attempt": 0}
        return {**reply, **stamp}

    return _answer


def _call(tool: str, args: dict[str, Any], routes: dict[str, Any]):
    dash = InMemoryDashboardClient(routes)
    out = TABLE.call(tool, args, ToolContext(dash, Caller.strict(_CALLER)))
    return out, dash.requests


@pytest.mark.parametrize(("tool", "args", "route", "ok", "done", "again", "double"), _TOOLS)
def test_a_lost_reply_is_resent_under_one_id_and_the_reply_reported(
    tool, args, route, ok, done, again, double
) -> None:
    out, (first, second) = _call(tool, args, {route: _lost_then(ok)})
    assert (first.body.pop("request_attempt"), second.body.pop("request_attempt")) == (0, 1)
    assert first.body == second.body and len(first.body["request_id"]) == 32
    assert done in out
    assert double not in out


@pytest.mark.parametrize(("tool", "args", "route", "ok", "done", "again", "double"), _TOOLS)
def test_a_reply_lost_on_every_try_says_not_to_repeat_it(
    tool, args, route, ok, done, again, double
) -> None:
    out, sent = _call(tool, args, {route: _LOST})
    assert len(sent) == mcp_session_once.LOST_REPLY_ATTEMPTS
    assert len({r.body["request_id"] for r in sent}) == 1
    assert out.startswith("Error: no reply from the gateway")
    assert again in out


@pytest.mark.parametrize(("tool", "args", "route", "ok", "done", "again", "double"), _TOOLS)
def test_a_resend_the_gateway_ran_again_is_reported_as_a_possible_double(
    tool, args, route, ok, done, again, double
) -> None:
    out, _ = _call(tool, args, {route: _lost_then(ok, echo=False)})
    assert done in out
    assert double in out


_CREW_CALLS = [
    pytest.param(
        "session_create",
        {"crew": "lab", "title": "w"},
        "POST /api/session-control/create",
        "crew session may still have been opened",
        "Do NOT create it again",
        id="crew_create",
    ),
    pytest.param(
        "session_send",
        {"crew": "lab", "target": "chat-77", "message": "go"},
        "POST /api/session-control/send",
        "message may still have been delivered",
        "Do NOT send it again",
        id="crew_send",
    ),
]


@pytest.mark.parametrize(
    "code", ["crew_peer_interrupted", "crew_peer_server_fault", "proxy_peer_unreachable"]
)
@pytest.mark.parametrize(("tool", "args", "route", "outcome", "again"), _CREW_CALLS)
def test_a_crew_call_the_crew_never_answered_says_not_to_repeat_it(
    tool, args, route, outcome, again, code
) -> None:
    """The hub's call to the crew went out and no answer came back: the crew may have acted."""
    cut = {"error": "that crew stopped answering partway through", "code": code}
    out, sent = _call(tool, args, {route: cut})
    assert len(sent) == 1
    assert outcome in out and again in out


@pytest.mark.parametrize(("tool", "args", "route", "outcome", "again"), _CREW_CALLS)
def test_a_crew_refusal_stays_a_refusal(tool, args, route, outcome, again) -> None:
    refused = {"error": "the crew answered 400", "code": "crew_peer_refused"}
    out, _ = _call(tool, args, {route: refused})
    assert out.startswith("Error: could not") and again not in out


_BROADCAST = "POST /api/session-control/broadcast"
_BROADCAST_ARGS = {"message": "rebase", "mode": "queue", "all": True}


def test_a_broadcast_posts_once_under_a_request_id() -> None:
    ok = {"ok": True, "mode": "queue", "requested": 1, "delivered": 1, "results": []}
    out, (sent,) = _call("session_broadcast", _BROADCAST_ARGS, {_BROADCAST: ok})
    assert len(sent.body["request_id"]) == 32 and sent.body["request_attempt"] == 0
    assert "Queued for 1/1 session(s)" in out


def test_a_lost_broadcast_reply_is_reported_inside_the_mcp_call_without_a_resend() -> None:
    not_sent = {
        "ok": True,
        "mode": "queue",
        "requested": 1,
        "delivered": 0,
        "results": [{"target": "chat-3", "ok": False, "not_sent": True, "error": "x"}],
    }
    out, sent = _call("session_broadcast", _BROADCAST_ARGS, {_BROADCAST: _lost_then(not_sent)})
    wait = BROADCAST_DELIVERY_BUDGET_SECS + BROADCAST_RESPONSE_MARGIN_SECS
    assert [r.timeout for r in sent] == [wait]
    assert wait < KIRO_CLI_MCP_TIMEOUT_MS / 1000
    assert out.startswith("Error: no reply from the gateway to this broadcast after 1 try")
    assert "Do NOT broadcast it again" in out
    assert "broadcast again with targets" not in out and "safe" not in out


# ── A close is not replayed, and a lost reply still says it may land ─────────

_CLOSE = "POST /api/session-control/close"
#: args, what a repeat answers once the close has landed, and where to look first.
_CLOSES = [
    pytest.param(
        {"target": "chat-2"}, "no open session matches", "session_history_list", id="local"
    ),
    pytest.param(
        {"crew": "lab", "target": "chat-77"},
        "crew_target_not_dispatched or crew_slot_not_found",
        "session_read_message and crew",
        id="crew",
    ),
]


@pytest.mark.parametrize(("args", "landed", "check"), _CLOSES)
def test_a_close_whose_reply_was_lost_says_it_may_still_land(args, landed, check) -> None:
    """The gateway's teardown outlasted the client's wait: the session may still close.

    Its repeat is refused once the first close lands, so a plain "could not close"
    sends the caller into a retry that fails for a close that worked.
    """
    out, sent = _call("session_close", args, {_CLOSE: _LOST})
    assert len(sent) == 1 and "request_id" not in sent[0].body
    assert out.startswith("Error: no reply from the gateway to this close after 1 try (timed out)")
    assert landed in out and "Do NOT close it again" in out
    assert check in out


@pytest.mark.parametrize(("args", "landed", "check"), _CLOSES)
def test_a_close_whose_route_raised_says_it_may_still_land(args, landed, check) -> None:
    """The route closed the session and then raised: aiohttp's bare 500, no refusal."""
    raised = _http_error_body(_http_error(500, b"500 Internal Server Error"))
    out, sent = _call("session_close", args, {_CLOSE: raised})
    assert len(sent) == 1
    assert out.startswith("Error: no reply from the gateway to this close after 1 try")
    assert landed in out and "Do NOT close it again" in out
    assert check in out


@pytest.mark.parametrize(
    ("status", "body", "fault"),
    [
        pytest.param(500, b"500 Internal Server Error", True, id="aiohttp-page"),
        pytest.param(502, b"", True, id="empty-5xx"),
        pytest.param(500, b'{"error": "rolled back", "code": "x"}', False, id="json-5xx"),
        pytest.param(500, b'{"detail": "no error key"}', True, id="json-5xx-without-error"),
        pytest.param(404, b"404: Not Found", False, id="bare-4xx"),
    ],
)
def test_only_a_5xx_the_route_did_not_answer_is_a_server_fault(status, body, fault) -> None:
    assert bool(_http_error_body(_http_error(status, body)).get("server_fault")) is fault


@pytest.mark.parametrize(
    "code", ["crew_peer_interrupted", "crew_peer_server_fault", "proxy_peer_unreachable"]
)
def test_a_crew_close_the_crew_never_answered_says_not_to_repeat_it(code) -> None:
    cut = {"error": "that crew stopped answering partway through", "code": code}
    out, sent = _call("session_close", {"crew": "lab", "target": "chat-77"}, {_CLOSE: cut})
    assert len(sent) == 1
    assert out.startswith("Error: the crew did not answer this close")
    assert "Do NOT close it again" in out


@pytest.mark.parametrize(
    ("args", "code"),
    [
        pytest.param({"target": "chat-2"}, "target_not_found", id="local"),
        pytest.param({"crew": "lab", "target": "chat-77"}, "crew_slot_not_found", id="crew"),
    ],
)
def test_a_close_refusal_stays_a_refusal(args, code) -> None:
    gone = {"error": "that session is not open", "code": code}
    out, _ = _call("session_close", args, {_CLOSE: gone})
    assert out.startswith("Error: could not close that") and "Do NOT" not in out


# ── The routes ───────────────────────────────────────────────────────────────

_ID = "0123456789abcdef0123456789abcdef"


def _request(state, caller, path: str, body: dict[str, Any]) -> MagicMock:
    request = MagicMock()
    request.app = {"state": state}
    request.path = path
    request.method = "POST"
    request.query = {}
    request.headers = {"X-Session-Key": _key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json():
        return body

    request.json = _json
    return request


def _twice(state, caller, route, path: str, body: dict[str, Any]):
    """*route* answering *body*, then a resend of it; both replies as ``(status, body)``."""

    async def _go():
        first = await route(_request(state, caller, path, dict(body)))
        resent = await route(_request(state, caller, path, dict(body)))
        return first, resent

    return [(r.status, json.loads(r.body.decode())) for r in asyncio.run(_go())]


#: route, the session-control verb it runs, its path, and a body for it.
_ROUTES = [
    pytest.param(
        handlers_sc.api_session_control_fork,
        "fork_session",
        "/api/session-control/fork",
        {"source": "chat-2"},
        id="fork",
    ),
    pytest.param(
        handlers_sc.api_session_control_continue,
        "continue_target",
        "/api/session-control/continue",
        {"target": "chat-2"},
        id="continue",
    ),
    pytest.param(
        handlers_sc.api_session_control_broadcast,
        "broadcast_to_targets",
        "/api/session-control/broadcast",
        {"message": "rebase", "mode": "queue", "targets": ["chat-2"]},
        id="broadcast",
    ),
]


@pytest.mark.parametrize(("route", "verb", "path", "body"), _ROUTES)
def test_a_resend_of_the_same_id_runs_the_verb_once(
    tmp_path, monkeypatch, route, verb, path, body
) -> None:
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    runs: list[dict[str, Any]] = []

    async def _verb(_state, **kwargs):
        runs.append(kwargs)
        return {"ok": True, "target": "chat-9"}

    monkeypatch.setattr(sc, verb, _verb)
    (status, first), (_, resent) = _twice(
        state, caller, route, path, {**body, "request_id": _ID, "request_attempt": 0}
    )
    assert status == 200, first
    assert len(runs) == 1
    assert (first["replay"], resent["replay"], resent["replay_attempt"]) == (
        "first",
        "replayed",
        0,
    )


@pytest.mark.parametrize(("route", "verb", "path", "body"), _ROUTES)
def test_a_crew_key_on_a_local_only_route_keeps_the_local_gate_on_a_resend(
    tmp_path, monkeypatch, route, verb, path, body
) -> None:
    """Only create and send go to a crew, so a stray ``crew`` key here is not a crew call."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    async def _verb(_state, **kwargs):
        return {"ok": True, "target": "chat-9"}

    monkeypatch.setattr(sc, verb, _verb)
    (status, first), (_, resent) = _twice(
        state, caller, route, path, {**body, "crew": "lab", "request_id": _ID}
    )
    assert status == 200, first
    assert resent["replay"] == "replayed", resent


def test_a_note_resent_after_its_reply_was_lost_is_left_once(tmp_path) -> None:
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    child = _slot(state, "chat-2")
    child._created_by = "chat-1"
    body = {"target": "chat-2", "note": "The build is green.", "request_id": _ID}
    (status, first), (_, resent) = _twice(
        state,
        caller,
        handlers_sc.api_session_control_set_note,
        "/api/session-control/set-note",
        body,
    )
    assert status == 200, first
    assert [m["content"] for m in child.messages if m.get("role") == "inject"] == [
        "The build is green."
    ]
    assert resent["replay"] == "replayed"


# ── Every route is either replayed or says why it need not be ────────────────

#: The session-control routes a resend cannot make do their work twice, and why.
#: A new route that opens or delivers something belongs in the replayed set instead.
_NOT_REPLAYED = {
    "stop": "a repeat stops a turn already stopping, which the reply says",
    "end_wait": "a repeat finds no wait to end",
    "set_model": "sets the same value again",
    "reload": "relaunches the agent process, keeping the conversation; opens or delivers nothing",
    "rename": "sets the same value again",
    "generate_title": "a repeat is refused by the one-per-window title budget",
    "set_color": "sets the same value again",
    "close": "a repeat finds the session already closed",
    "revive": "a repeat is refused: the session is already open",
    "history": "a read",
    "status": "a read",
    "adopt": "sets the same parent again",
    "handoff": "a repeat is refused already_manager or not_manager",
    "release": "a repeat finds the session already released",
    "read": "a read",
    "summary": "a read",
    "queue": "lists, or moves an entry to an absolute position, which a repeat leaves as it is",
    "run_queued": "a repeat finds the stop already pending (noop) or the entry gone",
}

_REPLAYED = {"create", "send", "fork", "broadcast", "continue", "retry", "set_note"}


def _routes() -> dict[str, Any]:
    return {
        name.removeprefix("api_session_control_"): inspect.unwrap(fn)
        for name, fn in vars(handlers_sc).items()
        if name.startswith("api_session_control_") and inspect.iscoroutinefunction(fn)
    }


def test_every_route_is_replayed_or_named_with_its_reason() -> None:
    routes = _routes()
    replayed = {
        op
        for op, fn in routes.items()
        if f'session_control_replay.once(request, "{op}"' in inspect.getsource(fn)
    }
    assert replayed == _REPLAYED
    assert set(routes) - replayed == set(_NOT_REPLAYED)

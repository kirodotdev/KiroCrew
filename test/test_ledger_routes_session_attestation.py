"""The session and work ledger routes answer only an attested calling session.

An internal-secret request over loopback TCP proves it came from this machine, not
which session sent it. Token auth logs such a request as "would refuse" when its
declared ``X-Session-Key`` is not attested, and the two ledger route families refuse
exactly that set with 403 ``session_unattested``, before session recognition and in
either ``dashboard.unattested_session_keys`` mode. These tests drive the real
``token_auth_middleware`` in front of the real route handlers over a real loopback
TCP connection; session recognition is replaced by a marker answer, so a request the
new gate lets through is seen to reach it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from token_auth_helpers import clear_nonces  # noqa: F401 - autouse isolation

import kiro_crew.dashboard.handlers as handlers_pkg
import kiro_crew.member_memory_auth as member_memory_auth
from kiro_crew.dashboard import token_auth, token_auth_callers
from kiro_crew.dashboard.agent_ipc import GRANT_KEY, Binding
from kiro_crew.dashboard.handlers import session_ledger as session_ledger_routes
from kiro_crew.dashboard.handlers import work_ledger

SECRET = "internal-secret-ledger-attestation"
#: The token this file's verifier double maps back to ``CALLER_KEY``.
GOOD_TOKEN = "good-session-token-value"
CALLER_KEY = "dashboard:slot-1"
OTHER_KEY = "dashboard:slot-2"
REACHED = 418

ROUTES = [
    ("GET", "/api/session-ledger", session_ledger_routes.api_session_ledger_get),
    ("POST", "/api/session-ledger/record", session_ledger_routes.api_session_ledger_record),
    ("GET", "/api/work-ledger", work_ledger.api_work_ledger_get),
    ("POST", "/api/work-ledger/record", work_ledger.api_work_ledger_record),
    ("GET", "/api/work-ledger/brief", work_ledger.api_work_brief),
    ("GET", "/api/work-ledger/accept-eval", work_ledger.api_work_ledger_accept_eval),
    ("POST", "/api/work-ledger/report", work_ledger.api_work_report),
    ("POST", "/api/work-ledger/rebuild", work_ledger.api_work_ledger_rebuild),
]
ROUTE_IDS = [f"{method} {path}" for method, path, _ in ROUTES]
INTERNAL = frozenset(path for _method, path, _handler in ROUTES)


@pytest.fixture(autouse=True)
def _gate_doubles(_floor_monkeypatch):
    """``GOOD_TOKEN`` verifies to ``CALLER_KEY``; recognition answers a marker.

    The marker stands for "the request reached session recognition", which is where
    every caller this change does not refuse goes on exactly as before.
    """
    _floor_monkeypatch.setattr(
        member_memory_auth,
        "verify_session_token",
        lambda token: CALLER_KEY if token == GOOD_TOKEN else "",
    )

    async def _reached(_state, _sk, _operation, **_kwargs):
        return web.json_response({"code": "reached_recognition"}, status=REACHED)

    _floor_monkeypatch.setattr(session_ledger_routes, "_recognize_session", _reached)
    # Through the facade, which reaches every owner that binds the name.
    _floor_monkeypatch.setattr(work_ledger, "_recognize_session", _reached)
    _floor_monkeypatch.setattr(token_auth, "unattested_session_key_mode", lambda: "log")


@pytest.fixture
def sel_rows(monkeypatch) -> list[dict]:
    """The dashboard-source SEL rows both route families write."""
    rows: list[dict] = []
    recorder = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr(session_ledger_routes, "sel", lambda: recorder)
    monkeypatch.setattr(handlers_pkg, "sel", lambda: recorder)
    return rows


def _client(middlewares: tuple = ()) -> TestClient:
    app = web.Application(
        middlewares=[
            *middlewares,
            token_auth.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET),
        ]
    )
    app["state"] = SimpleNamespace(_slots={})
    for method, path, handler in ROUTES:
        app.router.add_route(method, path, handler)
    return TestClient(TestServer(app, host="127.0.0.1"))


def _headers(key: str | None, token: str | None = None, secret: bool = True) -> dict:
    headers = {"X-Internal-Secret": SECRET} if secret else {}
    if key is not None:
        headers["X-Session-Key"] = key
    if token is not None:
        headers["X-Session-Token"] = token
    return headers


async def _call(method: str, path: str, headers: dict, middlewares: tuple = ()) -> tuple[int, dict]:
    async with _client(middlewares) as client:
        kwargs = {"json": {}} if method == "POST" else {}
        resp = await client.request(method, path, headers=headers, **kwargs)
        if resp.content_type != "application/json":
            return resp.status, {"text": await resp.text()}
        return resp.status, await resp.json()


def _refused_unattested(answer: tuple[int, dict]) -> bool:
    status, body = answer
    return status == 403 and body.get("code") == "session_unattested"


class TestAnUnattestedTcpKeyIsRefused:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize(
        "token", [None, "forged", GOOD_TOKEN], ids=["no-token", "forged", "token-for-another-key"]
    )
    async def test_another_sessions_key_is_refused_in_log_mode(
        self, method, path, _handler, token, sel_rows
    ) -> None:
        status, body = await _call(method, path, _headers(OTHER_KEY, token=token))
        assert status == 403
        assert body["code"] == "session_unattested"
        assert body["error"] == "caller session is not attested"
        denied = [r for r in sel_rows if r.get("resources") == "unattested_session_block"]
        assert len(denied) == 1
        assert denied[0]["outcome"] == "denied" and denied[0]["caller"] == OTHER_KEY
        assert all(GOOD_TOKEN not in str(v) and "forged" not in str(v) for v in denied[0].values())

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    async def test_the_work_ledger_refusal_carries_its_null_field(
        self, method, path, _handler
    ) -> None:
        status, body = await _call(method, path, _headers(OTHER_KEY))
        assert status == 403
        if path.startswith("/api/work-ledger"):
            assert body == {
                "error": "caller session is not attested",
                "code": "session_unattested",
                "field": None,
            }

    @pytest.mark.asyncio
    async def test_enforce_mode_still_answers_session_required_first(self, monkeypatch) -> None:
        monkeypatch.setattr(token_auth, "unattested_session_key_mode", lambda: "enforce")
        status, body = await _call("GET", "/api/session-ledger", _headers(OTHER_KEY))
        assert status == 403
        assert body.get("code") != "session_unattested"


class TestEveryOtherCallerIsAnsweredAsBefore:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize(
        "headers",
        [
            _headers(CALLER_KEY, token=GOOD_TOKEN),
            _headers("dashboard:ui"),
            _headers(None),
            _headers("  "),
        ],
        ids=["attested-token", "dashboard-ui", "no-key", "blank-key"],
    )
    async def test_an_attested_or_exempt_tcp_caller_reaches_recognition(
        self, method, path, _handler, headers
    ) -> None:
        status, _body = await _call(method, path, headers)
        assert status == REACHED

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize(
        "peer_verified", [True, False], ids=["peer-verified", "peer-unidentified"]
    )
    async def test_a_unix_socket_caller_is_not_judged_here(
        self, monkeypatch, method, path, _handler, peer_verified
    ) -> None:
        async def _peer_check(request, _sock, _path):
            if peer_verified:
                request["peer_verified"] = True
            return None

        monkeypatch.setattr(token_auth, "_unix_request_socket", lambda _request: object())
        monkeypatch.setattr(token_auth, "_verify_unix_peer", _peer_check)
        status, _body = await _call(method, path, _headers(OTHER_KEY))
        assert status == REACHED

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    async def test_an_agent_socket_grant_is_not_judged_here(
        self, monkeypatch, method, path, _handler
    ) -> None:
        async def _granted(request, *, internal):
            request[GRANT_KEY] = Binding(server="kirocrew-core", session_token="t", pid=1)
            return None

        monkeypatch.setattr(token_auth, "request_on_agent_socket", lambda _request: True)
        monkeypatch.setattr(token_auth, "agent_socket_gate", _granted)
        status, _body = await _call(method, path, _headers(OTHER_KEY, secret=False))
        assert status == REACHED

    @pytest.mark.asyncio
    async def test_a_cookie_caller_still_gets_the_work_ledgers_own_refusal(self, sel_rows) -> None:
        # No secret: the request is not an internal-secret one, so the new gate has
        # nothing to judge and the existing ``internal_auth_required`` answer stands.
        request = make_mocked_request(
            "GET", "/api/work-ledger", headers=_headers(OTHER_KEY, secret=False)
        )
        _key, refusal = await work_ledger._caller_key(request, "work_ledger_read")
        assert refusal is not None and refusal.status == 403
        assert b"internal_auth_required" in refusal.body


class TestTheRefusedSetIsTheWouldRefuseSet:
    """The routes refuse exactly the requests ``_note_unattested_tcp_session_key`` flags."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("method", "path", "_handler"), ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize("key", [CALLER_KEY, OTHER_KEY, "cron:job-1", "dashboard:ui", "", None])
    @pytest.mark.parametrize("token", [None, "forged", GOOD_TOKEN])
    async def test_refused_exactly_when_the_note_flags_the_request(
        self, monkeypatch, method, path, _handler, key, token
    ) -> None:
        verdicts: list[bool] = []
        real_note = token_auth_callers._note_unattested_tcp_session_key

        async def _spy(request):
            verdict = await real_note(request)
            verdicts.append(verdict)
            return verdict

        monkeypatch.setattr(token_auth, "_note_unattested_tcp_session_key", _spy)
        answer = await _call(method, path, _headers(key, token=token))
        assert len(verdicts) == 1
        assert _refused_unattested(answer) is verdicts[0]
        if not verdicts[0]:
            assert answer[0] == REACHED


class TestTheReplayReCheck:
    @pytest.mark.asyncio
    async def test_a_kept_reply_is_not_replayed_to_an_unattested_caller(self, sel_rows) -> None:
        request = make_mocked_request(
            "POST", "/api/work-ledger/record", headers=_headers(OTHER_KEY), app=web.Application()
        )
        request["internal_auth"] = True
        request["unattested_session_key"] = True
        refusal = await work_ledger._readmit_caller(request, "work_ledger_record", {})
        assert refusal is not None and refusal.status == 403
        assert b"session_unattested" in refusal.body
        assert [r["resources"] for r in sel_rows] == ["unattested_session_block"]

    @pytest.mark.asyncio
    async def test_a_refused_write_takes_no_room_in_the_kept_reply_table(self, monkeypatch) -> None:
        from kiro_crew.dashboard import session_control_replay

        kept_before = dict(session_control_replay._kept)
        async with _client() as client:
            resp = await client.post(
                "/api/work-ledger/record",
                headers=_headers(OTHER_KEY),
                json={"request_id": "a" * 32, "action": "goal", "goal": "x"},
            )
            assert resp.status == 403
        assert session_control_replay._kept == kept_before

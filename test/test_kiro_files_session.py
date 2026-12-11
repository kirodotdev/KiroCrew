"""The Kiro Files credential helper and its gateway route.

The route mints a Files session from the gateway's Kiro sign-in for the local owner
only and answers only that session; the helper prints it, or ``{}`` so the client
tries its next source; the gateway publishes the helper argv owner-only at boot.
Every server here is a loopback test server: nothing reaches the network.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_handlers_core_coverage_helpers import fake_sel_fixture  # noqa: F401
from loopback_servers import LoopbackThreadingHTTPServer

from kiro_crew import kiro_files_helper as helper
from kiro_crew import member_memory_auth as auth
from kiro_crew.auth.provider import BUILDER_ID_PROFILE_ARN, NotAuthenticated
from kiro_crew.auth.store import KasToken
from kiro_crew.dashboard.handlers import kiro_files_session as route
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.testing.wait import async_wait_until

ACCESS = "kiro-access-token-must-not-leave"
REFRESH = "kiro-refresh-token-must-not-leave"
ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/EXAMPLE"
SESSION = "v1.eyJzaWQiOiJzIiwiZXhwIjoxOTAwMDAwMDAwfQ.mac"
SECRET = "the-internal-secret"
_PEER_PID = 4242
_PROXY_ENV = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")


def _token(**overrides: Any) -> KasToken:
    fields: dict[str, Any] = {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "provider": "Enterprise",
        "identity": "identity_center",
        "profile_arn": ARN,
        "auth_method": "IdC",
    }
    fields.update(overrides)
    return KasToken(**fields)


class _Provider:
    def __init__(self, token: KasToken | None = None, error: Exception | None = None):
        self._token = token
        self._error = error

    async def current(self) -> KasToken:
        if self._error is not None:
            raise self._error
        assert self._token is not None
        return self._token


def _request(payload: Any = None) -> MagicMock:
    encoded = b"" if payload is None else json.dumps(payload).encode()
    request = MagicMock()
    request.headers = {}
    request.content_length = len(encoded)

    async def _chunks(size: int):
        for start in range(0, len(encoded), size):
            yield encoded[start : start + size]

    request.content = MagicMock()
    request.content.iter_chunked = _chunks
    request.can_read_body = bool(encoded)
    request.body_exists = bool(encoded)
    request.content_type = "application/json"
    request.charset = None
    return request


@pytest.fixture
def minted(monkeypatch):
    """Record each mint and answer a fixed Files session."""
    calls: list[tuple[str, str, str]] = []

    async def _mint(access: str, arn: str, token_type: str):
        calls.append((access, arn, token_type))
        return SESSION, 200

    monkeypatch.setattr(route, "_mint", _mint)
    monkeypatch.setattr(route, "_provider", lambda: _Provider(_token()))
    return calls


@pytest.fixture
def owner_gate(monkeypatch, fake_sel):
    """Let the handler-level tests past the owner gate, which is tested below."""

    async def _owner(request: Any) -> str:
        return "test-basis"

    monkeypatch.setattr(route, "_owner_basis", _owner)


def _route_rows(fake_sel: MagicMock) -> list[dict[str, Any]]:
    """The security-event rows this route wrote, as keyword dicts."""
    return [
        call.kwargs
        for call in fake_sel.log_api_access.call_args_list
        if call.kwargs.get("operation") == route.SEL_OPERATION
    ]


def _no_secret_in(rows: list[dict[str, Any]]) -> None:
    text = repr(rows)
    for secret in (SECRET, ACCESS, REFRESH, SESSION):
        assert secret not in text


# -- who may call: the real token_auth middleware and provenance gate ------------


def _peer(monkeypatch, *, host: bool, app: str | None) -> None:
    """The kernel's answer about the caller: a host process, a sandbox, or an app backend."""
    monkeypatch.setattr(auth, "_request_peer_pid", lambda request: _PEER_PID)
    monkeypatch.setattr(
        auth.platform_compat,
        "get_process_start_id",
        lambda pid: "synthetic-start" if pid == _PEER_PID else None,
    )
    monkeypatch.setattr(auth, "_verified_host_process", lambda pid: host)
    monkeypatch.setattr(auth, "_gateway_spawned_app_backend", lambda pid: app)


def _client() -> TestClient:
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    app = web.Application(
        middlewares=[
            token_auth_middleware(
                internal_paths=_STRICT_INTERNAL_API_PATHS,
                internal_secret=SECRET,
                local_only=True,
            )
        ]
    )
    app.router.add_post(helper.SESSION_PATH, route.api_kiro_files_session)
    return TestClient(TestServer(app))


async def _call(headers: dict[str, str], path: str = helper.SESSION_PATH) -> tuple[int, str]:
    async with _client() as client:
        resp = await client.post(path, json={"api": helper.FILES_API}, headers=headers)
        return resp.status, await resp.text()


def test_the_route_is_a_strict_internal_path():
    assert helper.SESSION_PATH in _STRICT_INTERNAL_API_PATHS


@pytest.mark.asyncio
async def test_the_owner_process_gets_a_files_session(monkeypatch, minted, fake_sel):
    _peer(monkeypatch, host=True, app=None)

    status, text = await _call({"X-Internal-Secret": SECRET})

    assert status == 200
    assert json.loads(text)["files_session"] == SESSION
    assert minted == [(ACCESS, ARN, "SSO_OIDC")]
    (row,) = _route_rows(fake_sel)
    assert row["outcome"] == "success"
    assert row["resources"] == f"session-issued basis={auth._host_process_basis()}"
    _no_secret_in(_route_rows(fake_sel))


@pytest.mark.asyncio
async def test_an_agent_session_in_the_sandbox_is_refused(monkeypatch, minted, fake_sel):
    _peer(monkeypatch, host=False, app=None)

    for headers in (
        {"X-Internal-Secret": SECRET},
        {"X-Internal-Secret": SECRET, "X-Session-Key": "chat-agent-session"},
    ):
        status, text = await _call(headers)
        assert status in (401, 403)
        assert SESSION not in text

    assert minted == []
    rows = _route_rows(fake_sel)
    assert rows and {(r["outcome"], r["resources"]) for r in rows} == {
        ("denied", "unverified-owner-process")
    }
    _no_secret_in(rows)


@pytest.mark.asyncio
async def test_an_app_backend_is_refused_even_with_the_secret(monkeypatch, minted, fake_sel):
    _peer(monkeypatch, host=True, app="some-app")

    status, text = await _call({"X-Internal-Secret": SECRET})

    assert status == 403
    assert SESSION not in text
    assert minted == []
    rows = _route_rows(fake_sel)
    assert [(r["outcome"], r["resources"]) for r in rows] == [
        ("denied", "app-backend app=some-app")
    ]
    _no_secret_in(rows)


@pytest.mark.asyncio
async def test_an_app_token_or_no_secret_is_refused(monkeypatch, minted, fake_sel):
    from kiro_crew.dashboard.token_auth import generate_token

    _peer(monkeypatch, host=True, app=None)
    token = generate_token("some-app", 3600, app="some-app")

    for headers in ({}, {"X-Internal-Secret": "wrong"}, {"Authorization": f"Bearer {token}"}):
        status, text = await _call(headers)
        assert status in (401, 403)
        assert SESSION not in text

    assert minted == []


# -- what the route answers ----------------------------------------------------


@pytest.mark.asyncio
async def test_the_route_answers_a_files_session_and_never_a_kiro_token(minted, owner_gate, caplog):
    caplog.set_level(logging.DEBUG)

    response = await route.api_kiro_files_session(_request({"api": helper.FILES_API}))

    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert json.loads(response.body) == {"files_session": SESSION, "expires_at": 1900000000}
    assert ACCESS not in response.body.decode() and REFRESH not in response.body.decode()
    assert ACCESS not in caplog.text and REFRESH not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auth_method", "provider", "identity", "stored_arn", "sent_arn", "token_type"),
    [
        ("IdC", "Enterprise", "identity_center", ARN, ARN, "SSO_OIDC"),
        ("external_idp", "ExternalIdp", "external_idp", ARN, ARN, "EXTERNAL_IDP"),
        (None, "Google", "social", ARN, ARN, ""),
        # A Builder ID sign-in stores no profile; it is served under the fixed one.
        (None, "BuilderId", "builder_id", None, BUILDER_ID_PROFILE_ARN, ""),
    ],
    ids=["identity-center", "external-idp", "social", "builder-id"],
)
async def test_each_sign_in_kind_is_sent_with_the_kiro_call_profile_and_token_type(
    monkeypatch,
    minted,
    owner_gate,
    auth_method,
    provider,
    identity,
    stored_arn,
    sent_arn,
    token_type,
):
    token = _token(
        auth_method=auth_method, provider=provider, identity=identity, profile_arn=stored_arn
    )
    monkeypatch.setattr(route, "_provider", lambda: _Provider(token))

    response = await route.api_kiro_files_session(_request())

    assert response.status == 200
    assert minted == [(ACCESS, sent_arn, token_type)]


@pytest.mark.asyncio
async def test_a_session_with_no_expiry_claim_expires_with_the_kiro_token(monkeypatch, owner_gate):
    token = _token()

    async def _mint(access: str, arn: str, token_type: str):
        return "opaque-session", 200

    monkeypatch.setattr(route, "_provider", lambda: _Provider(token))
    monkeypatch.setattr(route, "_mint", _mint)

    body = json.loads((await route.api_kiro_files_session(_request())).body)

    assert body == {
        "files_session": "opaque-session",
        "expires_at": int(token.expires_at.timestamp()),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "code"),
    [
        (_Provider(error=NotAuthenticated("no stored Kiro credential")), "not_signed_in"),
        (_Provider(_token(profile_arn=None)), "no_profile"),
    ],
    ids=["no-sign-in", "no-profile"],
)
async def test_no_usable_sign_in_mints_nothing(monkeypatch, minted, owner_gate, provider, code):
    monkeypatch.setattr(route, "_provider", lambda: provider)

    response = await route.api_kiro_files_session(_request())

    assert response.status == 409
    assert json.loads(response.body) == {"error": code, "code": code}
    assert minted == []


@pytest.mark.asyncio
async def test_only_the_production_files_edge_is_served(minted, owner_gate, fake_sel):
    response = await route.api_kiro_files_session(_request({"api": "https://files.example.com"}))

    assert response.status == 409
    assert json.loads(response.body) == {"error": "edge_not_served", "code": "edge_not_served"}
    assert minted == []
    assert [(r["outcome"], r["resources"]) for r in _route_rows(fake_sel)] == [
        ("denied", "edge-not-served")
    ]


@pytest.mark.asyncio
async def test_the_production_edge_with_a_trailing_slash_is_served(minted, owner_gate):
    response = await route.api_kiro_files_session(_request({"api": helper.FILES_API + "/"}))

    assert response.status == 200
    assert minted == [(ACCESS, ARN, "SSO_OIDC")]


@pytest.mark.asyncio
async def test_a_failure_names_a_category_and_never_the_token(monkeypatch, owner_gate, caplog):
    async def _mint(access: str, arn: str, token_type: str):
        raise RuntimeError(f"upstream said {access}")

    monkeypatch.setattr(route, "_provider", lambda: _Provider(_token()))
    monkeypatch.setattr(route, "_mint", _mint)
    caplog.set_level(logging.DEBUG)

    response = await route.api_kiro_files_session(_request())

    assert response.status == 502
    assert json.loads(response.body) == {
        "error": "files_unreachable",
        "code": "files_unreachable",
    }
    assert ACCESS not in caplog.text


@pytest.mark.asyncio
async def test_a_slow_sign_in_is_answered_and_its_outcome_still_read(monkeypatch, owner_gate):
    release = asyncio.Event()
    finished: list[bool] = []

    class _Slow:
        async def current(self) -> KasToken:
            await release.wait()
            finished.append(True)
            raise RuntimeError("renewal failed late")

    monkeypatch.setattr(route, "_provider", lambda: _Slow())
    # A zero budget expires at once, so the route answers while the read still waits.
    monkeypatch.setattr(route, "ROUTE_BUDGET_SECS", 0)

    response = await route.api_kiro_files_session(_request())
    assert finished == []
    release.set()
    await async_wait_until(lambda: finished == [True], describe=lambda: finished)

    assert response.status == 503


def test_session_expiry_reads_both_session_shapes():
    assert route.session_expiry(SESSION) == 1900000000
    assert route.session_expiry("v2.kid." + SESSION.split(".")[1] + ".sig") == 1900000000
    assert route.session_expiry("not-a-session") is None


# -- the real mint against a loopback Files edge -------------------------------


@contextlib.asynccontextmanager
async def _files_edge(monkeypatch, mode: str = "ok"):
    """A loopback stand-in for the Files edge, with the route pointed at it."""
    seen: list[dict[str, Any]] = []

    async def _session(request: web.Request) -> web.StreamResponse:
        seen.append({"path": request.path, "headers": dict(request.headers)})
        if mode == "redirect":
            raise web.HTTPFound("/v1/elsewhere")
        if mode == "refused":
            return web.json_response({"code": "denied"}, status=401)
        token = SESSION + ("x" * 5000 if mode == "too-long" else "")
        return web.json_response({"session_token": token})

    async def _elsewhere(request: web.Request) -> web.Response:
        seen.append({"path": request.path, "headers": dict(request.headers)})
        return web.json_response({"session_token": SESSION})

    app = web.Application()
    app.router.add_post("/v1/session", _session)
    app.router.add_post("/v1/elsewhere", _elsewhere)
    server = TestServer(app)
    await server.start_server()
    for key in _PROXY_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(route, "FILES_API", str(server.make_url("")).rstrip("/"))
    try:
        yield seen
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_the_mint_posts_to_the_files_edge_with_the_token_type(monkeypatch):
    async with _files_edge(monkeypatch) as seen:
        assert await route._mint(ACCESS, ARN, "SSO_OIDC") == (SESSION, 200)

    (call,) = seen
    assert call["path"] == "/v1/session"
    headers = {k.lower(): v for k, v in call["headers"].items()}
    assert headers["authorization"] == f"Bearer {ACCESS}"
    assert headers["x-kiro-profile-arn"] == ARN
    assert headers["tokentype"] == "SSO_OIDC"


@pytest.mark.asyncio
async def test_the_mint_sends_no_token_type_for_a_social_sign_in(monkeypatch):
    async with _files_edge(monkeypatch) as seen:
        await route._mint(ACCESS, ARN, "")

    assert "tokentype" not in {k.lower() for k in seen[0]["headers"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "status"), [("redirect", 302), ("refused", 401), ("too-long", 200)]
)
async def test_the_mint_follows_no_redirect_and_refuses_a_bad_answer(monkeypatch, mode, status):
    async with _files_edge(monkeypatch, mode) as seen:
        assert await route._mint(ACCESS, ARN, "SSO_OIDC") == (None, status)

    assert [call["path"] for call in seen] == ["/v1/session"]


# -- the helper ----------------------------------------------------------------


@pytest.fixture
def signed_out_of_kiro_cli(monkeypatch):
    monkeypatch.setattr(helper, "_kiro_cli_signed_out", lambda: True)


def test_the_helper_prints_the_session_it_was_given(monkeypatch, capsys, signed_out_of_kiro_cli):
    posted: list[tuple[str, dict]] = []

    def _post(path: str, body: dict) -> dict:
        posted.append((path, body))
        return {"files_session": SESSION, "expires_at": 1900000000}

    monkeypatch.setattr(helper, "_post", _post)
    monkeypatch.setenv("KIRO_FILES_API_URL", helper.FILES_API)

    assert helper.main([]) == 0

    assert json.loads(capsys.readouterr().out) == {
        "files_session": SESSION,
        "expires_at": 1900000000,
    }
    assert posted == [(helper.SESSION_PATH, {"api": helper.FILES_API})]


def test_the_helper_leaves_a_kiro_cli_sign_in_to_the_client(monkeypatch, capsys):
    monkeypatch.setattr(helper, "_kiro_cli_signed_out", lambda: False)
    monkeypatch.setattr(helper, "_post", lambda path, body: pytest.fail("asked the gateway"))

    assert helper.main([]) == 0
    assert capsys.readouterr().out == "{}"


@pytest.mark.parametrize(
    "answer",
    [
        {"error": "not_signed_in"},
        {"error": "no_profile"},
        {"error": "edge_not_served"},
        {"error": "forbidden"},
        {"error": "files_refused", "status": 401},
        {"error": "connection refused to http://127.0.0.1:1/secret", "transport_error": True},
    ],
    ids=["not-signed-in", "no-profile", "other-edge", "forbidden", "refused", "gateway-down"],
)
def test_the_helper_prints_an_empty_object_when_it_has_no_session(
    monkeypatch, capsys, signed_out_of_kiro_cli, answer
):
    monkeypatch.setattr(helper, "_post", lambda path, body: answer)

    assert helper.main([]) == 0

    out = capsys.readouterr()
    assert out.out == "{}"
    assert "127.0.0.1" not in out.err and "secret" not in out.err


def test_a_refusal_body_is_read_to_the_cap_only():
    import io
    import urllib.error

    body = json.dumps({"error": "forbidden", "pad": "x" * (2 * helper._MAX_ANSWER_BYTES)})
    exc = urllib.error.HTTPError("http://127.0.0.1/", 403, "Forbidden", {}, io.BytesIO(b""))
    reads: list[int] = []

    def _read(amount: int = -1) -> bytes:
        reads.append(amount)
        return body.encode()[:amount]

    exc.read = _read  # type: ignore[method-assign]

    assert helper._error_body(exc) == {}
    assert reads == [helper._MAX_ANSWER_BYTES]


def test_the_helper_refuses_a_relative_data_home(capsys):
    assert helper.main(["--data-home", "relative/home"]) == 2
    assert capsys.readouterr().out == ""


class _Gateway(BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802 - the http.server hook name
        length = int(self.headers.get("Content-Length", "0"))
        self.seen.append(
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": self.rfile.read(length),
            }
        )
        reply = json.dumps({"files_session": SESSION, "expires_at": 1900000000}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args: Any) -> None:
        pass


def _point_at(monkeypatch, base: str) -> None:
    from kiro_crew.mcp_core_parts import gateway

    monkeypatch.setattr(gateway, "_internal_secret", lambda: SECRET)
    monkeypatch.setattr(gateway, "_resolve_api_target", lambda: (base, ""))
    # The gateway module's own ``time`` name, never the stdlib module: a namespace that
    # delegates every clock to ``time`` and refuses ``sleep``, the core's retry backoff.
    clock = {name: getattr(time, name) for name in dir(time) if not name.startswith("_")}
    clock["sleep"] = lambda secs: pytest.fail("the helper retried with a backoff")
    monkeypatch.setattr(gateway, "time", SimpleNamespace(**clock))


def test_the_helper_posts_once_to_the_local_gateway(monkeypatch):
    _Gateway.seen = []
    server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _point_at(monkeypatch, f"http://127.0.0.1:{server.server_address[1]}")

        answer = helper._post(helper.SESSION_PATH, {"api": helper.FILES_API})
    finally:
        server.shutdown()

    assert answer == {"files_session": SESSION, "expires_at": 1900000000}
    (call,) = _Gateway.seen
    assert call["path"] == helper.SESSION_PATH
    assert call["headers"]["x-internal-secret"] == SECRET
    assert "x-session-key" not in call["headers"]
    assert json.loads(call["body"]) == {"api": helper.FILES_API}


def test_a_gateway_that_is_not_running_gets_one_connect_and_an_empty_object(
    monkeypatch, capsys, signed_out_of_kiro_cli
):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    _point_at(monkeypatch, f"http://127.0.0.1:{port}")

    assert helper.main([]) == 0
    assert capsys.readouterr().out == "{}"


# -- the published argv ----------------------------------------------------------


def test_the_published_argv_is_owner_only_and_names_no_credential():
    from kiro_crew.config.paths import data_home

    helper.publish_helper_argv()

    path = data_home().joinpath(*helper.HELPER_FILE_PARTS)
    argv = json.loads(path.read_text(encoding="utf-8"))
    assert argv[0] == helper._interpreter()
    assert argv[-4:] == ["-m", "kiro_crew.kiro_files_helper", "--data-home", str(data_home())]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_the_startup_hook_publishes_once_and_keeps_an_unchanged_file():
    from kiro_crew.config.paths import data_home

    path = data_home().joinpath(*helper.HELPER_FILE_PARTS)

    await helper.startup_publish()
    await asyncio.gather(*list(helper._PUBLISH_TASKS))
    first = path.stat()
    await helper.startup_publish()
    await asyncio.gather(*list(helper._PUBLISH_TASKS))

    assert json.loads(path.read_text(encoding="utf-8"))[0] == helper._interpreter()
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (first.st_ino, first.st_mtime_ns)


@pytest.mark.parametrize("console_exists", [True, False])
def test_a_windowless_interpreter_publishes_its_console_twin(monkeypatch, tmp_path, console_exists):
    windowless = tmp_path / "pythonw.exe"
    windowless.write_bytes(b"")
    if console_exists:
        (tmp_path / "python.exe").write_bytes(b"")
    monkeypatch.setattr(helper.sys, "executable", str(windowless))

    expected = tmp_path / ("python.exe" if console_exists else "pythonw.exe")
    assert helper._interpreter() == str(expected)


def test_the_argv_file_is_sealed_read_only_and_readable():
    from kiro_crew import sandbox

    leaf = "/".join(helper.HELPER_FILE_PARTS)
    assert leaf in sandbox._CREW_READONLY_LEAVES
    assert leaf in sandbox._CREW_CHILD_READABLE_LEAVES
    assert leaf not in sandbox._CREW_HIDDEN_LEAVES
    assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES


@pytest.mark.parametrize("user_site_isolated", [True, False], ids=["with-s", "user-site-kept"])
@pytest.mark.parametrize("windowless", [True, False], ids=["pythonw", "python"])
def test_the_argv_keeps_the_cwd_and_user_site_off_the_import_path(
    monkeypatch, tmp_path, user_site_isolated, windowless
):
    from kiro_crew import platform_compat_runtime

    exe = tmp_path / ("pythonw.exe" if windowless else "python3")
    exe.write_bytes(b"")
    (tmp_path / "python.exe").write_bytes(b"")
    monkeypatch.setattr(helper.sys, "executable", str(exe))
    monkeypatch.setattr(
        platform_compat_runtime, "is_bundled_interpreter", lambda: user_site_isolated
    )
    monkeypatch.setattr(platform_compat_runtime.site, "ENABLE_USER_SITE", True)

    argv = helper.helper_argv(tmp_path / "home")

    assert argv[0] == str(tmp_path / ("python.exe" if windowless else "python3"))
    flags = argv[1 : argv.index("-m")]
    assert "-P" in flags
    assert ("-s" in flags) is user_site_isolated
    assert argv[argv.index("-m") :] == [
        "-m",
        "kiro_crew.kiro_files_helper",
        "--data-home",
        str(tmp_path / "home"),
    ]

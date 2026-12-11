"""The Kiro Files credential helper and its gateway route.

A Kiro Files client on this machine runs ``python -m kiro_crew.kiro_files_helper``; the helper asks
``POST /api/kiro-files/session``; the route mints a short-lived Files session from the vault's Kiro
sign-in at an allowed Files edge and answers only that session. The Kiro bearer never leaves the
gateway, the route refuses every caller but an internal one, and nothing is written but the
published helper argv (no credential in it).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import stat
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Optional

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import kiro_files_helper
from kiro_crew.dashboard.handlers import kiro_files_session as route

KIRO_TOKEN = "kiro-bearer-under-test"
PROFILE_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/TESTPROFILE"


def _session_with_exp(exp: int) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"sid": "s", "exp": exp}).encode()).decode().rstrip("=")
    return f"v1.{claims}.mac"


@dataclass
class _Token:
    access_token: str = KIRO_TOKEN
    profile_arn: Optional[str] = PROFILE_ARN
    auth_method: Optional[str] = None


class _Provider:
    def __init__(self, token: Any = None, error: Optional[BaseException] = None) -> None:
        self.token = token if token is not None else _Token()
        self.error = error

    async def current(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.token


def _edge_app(seen: list, status: int = 200, body: Optional[dict] = None) -> web.Application:
    """A stand-in Files edge: records each /v1/session call's headers and answers *body*."""

    async def mint(request: web.Request) -> web.Response:
        seen.append({k.lower(): v for k, v in request.headers.items()})
        return web.json_response(body if body is not None else {"session_token": _session_with_exp(1_900_000_000)}, status=status)

    app = web.Application()
    app.router.add_post("/v1/session", mint)
    return app


def _gateway_app(*, internal: bool = True, app_claim: bool = False) -> web.Application:
    @web.middleware
    async def _auth(request, handler):
        if internal:
            request["internal_auth"] = True
        if app_claim:
            request["app"] = "some-app"
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app.router.add_post(route.SESSION_PATH, route.api_kiro_files_session)
    return app


@asynccontextmanager
async def _started(app: web.Application):
    c = TestClient(TestServer(app))
    await c.start_server()
    try:
        yield c
    finally:
        await c.close()


@pytest.fixture
def edge_allowed(monkeypatch):
    """Let the route mint at the stand-in edge (and only there)."""

    def allow(origin: str) -> None:
        monkeypatch.setattr(route, "FILES_API_ORIGINS", frozenset({origin}))

    return allow


@pytest.mark.asyncio
async def test_internal_caller_gets_a_files_session_and_the_bearer_goes_only_to_the_edge(monkeypatch, edge_allowed):
    seen: list = []
    monkeypatch.setattr(route, "_auth_provider", lambda: _Provider())
    async with _started(_edge_app(seen)) as edge:
        origin = str(edge.make_url("")).rstrip("/")
        edge_allowed(origin)
        async with _started(_gateway_app()) as gw:
            res = await gw.post(route.SESSION_PATH, json={"api": origin})
            body = await res.json()
    assert res.status == 200
    assert body == {"files_session": _session_with_exp(1_900_000_000), "expires_at": 1_900_000_000}
    assert KIRO_TOKEN not in json.dumps(body)
    assert res.headers["Cache-Control"] == "no-store"
    assert len(seen) == 1
    assert seen[0]["authorization"] == f"Bearer {KIRO_TOKEN}"
    assert seen[0]["x-kiro-profile-arn"] == PROFILE_ARN
    assert seen[0]["tokentype"] == "SSO_OIDC"


@pytest.mark.asyncio
async def test_an_external_idp_sign_in_is_sent_with_its_token_type(monkeypatch, edge_allowed):
    seen: list = []
    monkeypatch.setattr(route, "_auth_provider", lambda: _Provider(_Token(auth_method="external_idp")))
    async with _started(_edge_app(seen)) as edge:
        origin = str(edge.make_url("")).rstrip("/")
        edge_allowed(origin)
        async with _started(_gateway_app()) as gw:
            res = await gw.post(route.SESSION_PATH, json={"api": origin})
    assert res.status == 200
    assert seen[0]["tokentype"] == "EXTERNAL_IDP"


@pytest.mark.asyncio
@pytest.mark.parametrize("internal,app_claim", [(False, False), (True, True)])
async def test_only_an_internal_caller_without_an_app_claim_is_served(monkeypatch, internal, app_claim):
    called = []
    monkeypatch.setattr(route, "_auth_provider", lambda: called.append(1) or _Provider())
    async with _started(_gateway_app(internal=internal, app_claim=app_claim)) as gw:
        res = await gw.post(route.SESSION_PATH, json={"api": "https://kirokura.kiro.dev"})
        assert res.status == 403
        assert await res.json() == {"error": "forbidden", "code": "forbidden"}
    assert called == []


@pytest.mark.asyncio
async def test_an_edge_outside_the_allowed_origins_is_not_served_and_the_vault_is_not_read(monkeypatch):
    called = []
    monkeypatch.setattr(route, "_auth_provider", lambda: called.append(1) or _Provider())
    async with _started(_gateway_app()) as gw:
        for api in ("https://example.com", "http://kirokura.kiro.dev", "https://kirokura.kiro.dev.evil.test"):
            res = await gw.post(route.SESSION_PATH, json={"api": api})
            assert res.status == 409, api
            assert await res.json() == {"error": "stage_not_served", "code": "stage_not_served"}
        res = await gw.post(route.SESSION_PATH, json={})
        assert res.status == 400
    assert called == []


@pytest.mark.asyncio
async def test_no_sign_in_and_no_profile_are_answered_as_codes(monkeypatch):
    from kiro_crew.auth.provider import NotAuthenticated

    async with _started(_gateway_app()) as gw:
        monkeypatch.setattr(route, "_auth_provider", lambda: _Provider(error=NotAuthenticated("none")))
        res = await gw.post(route.SESSION_PATH, json={"api": "https://kirokura.kiro.dev"})
        assert (res.status, await res.json()) == (409, {"error": "not_signed_in", "code": "not_signed_in"})
        monkeypatch.setattr(route, "_auth_provider", lambda: _Provider(_Token(profile_arn=None)))
        res = await gw.post(route.SESSION_PATH, json={"api": "https://kirokura.kiro.dev"})
        assert (res.status, await res.json()) == (409, {"error": "no_profile", "code": "no_profile"})


@pytest.mark.asyncio
async def test_a_refusal_from_the_edge_is_a_fixed_code_with_no_token(monkeypatch, edge_allowed):
    seen: list = []
    monkeypatch.setattr(route, "_auth_provider", lambda: _Provider())
    async with _started(_edge_app(seen, status=401, body={"code": "invalid_token", "echo": KIRO_TOKEN})) as edge:
        origin = str(edge.make_url("")).rstrip("/")
        edge_allowed(origin)
        async with _started(_gateway_app()) as gw:
            res = await gw.post(route.SESSION_PATH, json={"api": origin})
            body = await res.json()
    assert res.status == 502
    assert body == {"error": "files_refused", "code": "files_refused", "edge_status": 401, "edge_code": "invalid_token"}
    assert KIRO_TOKEN not in json.dumps(body)


@pytest.mark.asyncio
async def test_a_session_answer_that_arrives_in_pieces_is_read_whole():
    session = _session_with_exp(1_900_000_000)
    whole = json.dumps({"session_token": session}).encode()

    async def mint(request: web.Request) -> web.StreamResponse:
        res = web.StreamResponse(headers={"Content-Type": "application/json"})
        await res.prepare(request)
        await res.write(whole[:10])
        await res.drain()
        # Long enough that the client's first read returns the first piece alone.
        await asyncio.sleep(0.2)
        await res.write(whole[10:])
        await res.write_eof()
        return res

    app = web.Application()
    app.router.add_post("/v1/session", mint)
    async with _started(app) as edge:
        got = await route._mint(str(edge.make_url("")).rstrip("/"), KIRO_TOKEN, PROFILE_ARN, "SSO_OIDC")
    assert got == (session, 200, "")


def test_session_expiry_reads_both_shapes_and_nothing_else():
    assert route.session_expiry(_session_with_exp(42)) == 42
    claims = base64.urlsafe_b64encode(json.dumps({"exp": 7}).encode()).decode().rstrip("=")
    assert route.session_expiry(f"v2.kid.{claims}.sig") == 7
    assert route.session_expiry("opaque") is None
    assert route.session_expiry("v1.!!.mac") is None


# ── the helper ──────────────────────────────────────────────────────────────────


def _run_helper(monkeypatch, capsys, answer: Any, argv=()) -> tuple[int, str, str]:
    asked: list = []
    monkeypatch.setattr(kiro_files_helper, "_post", lambda path, body: asked.append((path, body)) or answer)
    monkeypatch.setenv("KIRO_FILES_API_URL", "https://kirokura.kiro.dev")
    code = kiro_files_helper.main(argv)
    out = capsys.readouterr()
    if asked:
        assert asked == [(kiro_files_helper.SESSION_PATH, {"api": "https://kirokura.kiro.dev"})]
    return code, out.out, out.err


def test_helper_prints_the_session_and_nothing_else(monkeypatch, capsys):
    code, out, err = _run_helper(monkeypatch, capsys, {"files_session": "fs-1", "expires_at": 9})
    assert (code, json.loads(out), err) == (0, {"files_session": "fs-1", "expires_at": 9}, "")


@pytest.mark.parametrize("error", sorted(kiro_files_helper.FALL_THROUGH))
def test_helper_answers_nothing_here_when_crew_lends_nothing(monkeypatch, capsys, error):
    assert _run_helper(monkeypatch, capsys, {"error": error}) == (0, "{}", "")


def test_helper_failure_is_a_fixed_reason_never_the_gateway_text(monkeypatch, capsys):
    code, out, err = _run_helper(monkeypatch, capsys, {"error": "files_refused"})
    assert (code, out, err) == (1, "", "kiro-files credential helper: files_refused\n")
    code, out, err = _run_helper(monkeypatch, capsys, {"error": f"boom {KIRO_TOKEN} http://x"})
    assert (code, out, err) == (1, "", "kiro-files credential helper: unavailable\n")


def test_helper_refuses_a_relative_data_home(monkeypatch, capsys):
    assert _run_helper(monkeypatch, capsys, {}, argv=["--data-home", "rel"])[0] == 1


@pytest.mark.skipif(os.name != "posix", reason="the published file is POSIX only")
def test_publish_writes_only_the_helper_argv_owner_only(tmp_path):
    kiro_files_helper.publish(tmp_path)
    path = kiro_files_helper.published_path(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "argv": [sys.executable, "-m", "kiro_crew.kiro_files_helper", "--data-home", str(tmp_path)]
    }
    # Idempotent.
    kiro_files_helper.publish(tmp_path)
    assert json.loads(path.read_text())["argv"][2] == "kiro_crew.kiro_files_helper"


@pytest.mark.skipif(os.name != "posix", reason="the published file is POSIX only")
def test_publish_replaces_a_link_at_the_file_and_never_writes_through_it(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    home = tmp_path / "home"
    path = kiro_files_helper.published_path(home)
    path.parent.mkdir(parents=True)
    path.symlink_to(outside)
    kiro_files_helper.publish(home)
    assert outside.read_text() == "keep"
    assert not path.is_symlink()
    assert json.loads(path.read_text())["argv"][2] == "kiro_crew.kiro_files_helper"

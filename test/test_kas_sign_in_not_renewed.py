"""A sign-in ends only when the sign-in service refuses it.

A renewal the service puts off (a rate limit, a 5xx, a 403 on a Google or GitHub
sign-in) or that never reaches it leaves the stored sign-in good. The chat then says
the sign-in could not be renewed, never that the person is signed out, and a "try
later" answer is repeated for a short while instead of asked for again.

The sign-in service is a loopback server, so the status rules, the store and the
engine callback run as in production.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.acp import kas_host_auth
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.kas_host_auth import HostAuthCallbackError, answer_get_access_token
from kiro_crew.acp.kas_refused_sign_in import raise_prompt_error
from kiro_crew.acp.kas_transport import METHOD_KAS_AUTH_GET_ACCESS_TOKEN
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.kas_machine import raise_turn_error
from kiro_crew.auth import refresh as refresh_mod
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard import kiro_readiness
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

#: ``host_auth.KAS_SIGN_IN_NOT_RENEWED``, spelled out: the words a person reads.
_NOT_RENEWED = (
    "Couldn't renew your Kiro sign-in. You don't need to sign in again. Try again in a "
    "minute. If it keeps happening, check your network."
)

#: What the engine answers a turn with when its token callback failed.
_ENGINE_SIGNED_OUT = {
    "code": -32000,
    "message": (
        "Kiro could not load the available models because you are not signed in. "
        "Please sign in and retry."
    ),
    "data": {"errorType": "ModelRegistryUnauthenticatedError", "retryErrorType": "CLIENT_ERROR"},
}


def _token(refresh_token: str = "rt-1", *, identity: str = "social") -> KasToken:
    return KasToken(
        access_token="at-old",
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        provider="Google" if identity == "social" else "BuilderId",
        identity=identity,
        refresh_token=refresh_token,
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
        client_id="cid",
        client_secret="cs",
    )


class _Service:
    """A sign-in service that answers every renewal with ``status``."""

    def __init__(self) -> None:
        self.status = 200
        self.calls = 0
        self.failure = {"message": "no"}
        self.on_call: Callable[[], None] | None = None

    async def answer(self, _request: web.Request) -> web.Response:
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.status != 200:
            return web.json_response(self.failure, status=self.status)
        return web.json_response(
            {"accessToken": "at-new", "refreshToken": "rt-2", "expiresIn": 3600}
        )


@pytest_asyncio.fixture
async def service(monkeypatch):
    svc = _Service()
    app = web.Application()
    app.router.add_post("/refreshToken", svc.answer)
    app.router.add_post("/token", svc.answer)
    server = TestServer(app)
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(refresh_mod, "social_service_url", lambda: base)
    monkeypatch.setattr(refresh_mod, "oidc_url", lambda _region: base)
    monkeypatch.setattr(refresh_mod, "resolve_proxy", lambda _url: None)
    yield svc
    await server.close()


@pytest.fixture
def no_backoff(monkeypatch):
    delays = (0.0, 0.0)
    monkeypatch.setattr(
        kas_host_auth, "REFRESH_RETRY_DELAYS_SECS", delays
    )  # flake-ok: zero backoff, the tests count tries and never wait


@pytest.fixture
def store(tmp_path):
    with patch("kiro_crew.auth.bridge.data_home", return_value=tmp_path):
        yield TokenStore(tmp_path)


@pytest.fixture
def runtime(tmp_path):
    rt = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    rt._kas_host_auth = True

    async def answer_request(_method: str, *, rejected_digest: str | None = None) -> dict:
        return await answer_get_access_token(rejected_digest=rejected_digest)

    rt._harness_resolved = SimpleNamespace(answer_request=answer_request)
    rt.send_error = AsyncMock()
    rt.send_response = AsyncMock()
    return rt


async def _turn_error(runtime: AcpRuntime) -> AcpError:
    """The error a turn ends on after the engine asked for a token and got none."""
    await runtime._answer_get_access_token(1)
    with pytest.raises(AcpError) as raised:
        raise_turn_error(runtime, _ENGINE_SIGNED_OUT, None, backend=ACP_BACKEND_KAS)
    return raised.value


@pytest.mark.parametrize(
    ("identity", "status"),
    [("social", 403), ("social", 429), ("social", 500), ("social", 503), ("builder_id", 403)],
)
@pytest.mark.asyncio
async def test_a_put_off_renewal_never_reads_as_signed_out(
    service, store, runtime, no_backoff, identity, status
):
    store.save(_token(identity=identity))
    service.status = status
    err = await _turn_error(runtime)
    assert str(err) == _NOT_RENEWED
    assert (err.sign_in_needed, err.auth_required, err.transient) == (False, False, False)
    assert _terminal_error_meta(err) == {"notice": "sign_in_not_renewed"}
    assert store.refresh_rejected(identity) is None


@pytest.mark.asyncio
async def test_no_network_never_reads_as_signed_out(store, runtime, monkeypatch):
    store.save(_token())
    no_retry = ()
    monkeypatch.setattr(
        kas_host_auth, "REFRESH_RETRY_DELAYS_SECS", no_retry
    )  # flake-ok: no retry runs, so nothing here is waited on
    with patch.object(refresh_mod, "_refresh", AsyncMock(side_effect=aiohttp.ClientError())):
        err = await _turn_error(runtime)
    assert str(err) == _NOT_RENEWED


@pytest.mark.parametrize(
    ("identity", "status", "failure"),
    [
        ("social", 401, {"message": "no"}),
        ("social", 400, {"message": "no"}),
        ("builder_id", 400, {"error": "invalid_grant"}),
        ("builder_id", 403, {"error": "access_denied"}),
    ],
)
@pytest.mark.asyncio
async def test_a_refused_sign_in_still_ends(service, store, runtime, identity, status, failure):
    store.save(_token(identity=identity))
    service.status, service.failure = status, failure
    err = await _turn_error(runtime)
    assert err.auth_required is True
    assert str(err).startswith("Not signed in to Kiro.")
    assert store.refresh_rejected(identity) is not None


@pytest.mark.asyncio
async def test_a_refused_live_token_whose_renewal_fails_is_not_signed_out(
    service, store, runtime, no_backoff
):
    """Kiro refused the token early, the engine asked again, and the service is down."""
    live = _token()
    live.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    store.save(live)
    await runtime._answer_get_access_token(1)
    service.status = 503
    for request_id in (2, 3):
        await runtime._answer_host_request(
            request_id, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, {"forceRefresh": True}
        )
    assert service.calls == 3
    with pytest.raises(AcpError) as raised:
        raise_turn_error(runtime, _ENGINE_SIGNED_OUT, None, backend=ACP_BACKEND_KAS)
    assert str(raised.value) == _NOT_RENEWED


@pytest.mark.asyncio
async def test_a_refused_prompt_with_a_due_token_during_an_outage_is_not_signed_out(
    service, store, runtime, no_backoff
):
    """Kiro refused a prompt, and the token it came with cannot be renewed right now."""
    live = _token()
    live.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    store.save(live)
    await runtime._answer_get_access_token(1)
    store.save(_token())
    service.status = 503
    refused = {
        "code": -32000,
        "message": "Access denied. Please check your authentication.",
        "data": {"errorType": "AccessDeniedError"},
    }
    with pytest.raises(AcpError) as raised:
        await raise_prompt_error(runtime, refused, None, backend=ACP_BACKEND_KAS)
    assert str(raised.value) == _NOT_RENEWED
    assert _terminal_error_meta(raised.value) == {"notice": "sign_in_not_renewed"}


@pytest.mark.asyncio
async def test_a_served_token_ends_the_not_renewed_reading(service, store, runtime, no_backoff):
    """Kiro refusing a token the engine just got is a sign-out again."""
    store.save(_token())
    service.status = 503
    await runtime._answer_get_access_token(1)
    store.save(_token("rt-new-sign-in"))
    service.status = 200
    assert (await _turn_error(runtime)).auth_required is True


@pytest.mark.parametrize(("status", "tries"), [(403, 1), (429, 3), (503, 3)])
@pytest.mark.asyncio
async def test_a_try_later_answer_is_kept_then_asked_again(
    service, store, monkeypatch, no_backoff, status, tries
):
    store.save(_token())
    now = [1000.0]
    monkeypatch.setattr(refresh_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    service.status = status
    for _ in range(5):
        with pytest.raises(HostAuthCallbackError):
            await answer_get_access_token()
        now[0] += 1
    # The first ask spends its tries; the others are answered from memory, and do
    # not push the end of the hold out.
    assert service.calls == tries
    now[0] = 1000.0 + refresh_mod.KEPT_FAILURE_HOLD_SECS
    service.status = 200
    assert (await answer_get_access_token())["accessToken"] == "at-new"
    assert service.calls == tries + 1


@pytest.mark.asyncio
async def test_a_new_sign_in_is_asked_about_at_once(service, store, no_backoff):
    store.save(_token())
    service.status = 429
    with pytest.raises(HostAuthCallbackError):
        await answer_get_access_token()
    store.save(_token("rt-new-sign-in"))
    service.status = 200
    assert (await answer_get_access_token())["accessToken"] == "at-new"


@pytest.mark.asyncio
async def test_a_sign_in_landing_during_the_outage_is_not_held(service, store, no_backoff):
    """The failure is about the token that was due, not the one saved meanwhile."""
    store.save(_token())
    service.status = 503
    fresh = _token("rt-new-sign-in")
    fresh.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)

    def sign_in_on_the_last_try() -> None:
        if service.calls == 3:
            store.save(fresh, hold_refresh_lock=False)

    service.on_call = sign_in_on_the_last_try
    with pytest.raises(HostAuthCallbackError):
        await answer_get_access_token()
    assert refresh_mod._held_failures == {}


@pytest.mark.parametrize(
    ("status", "text"),
    [(503, _NOT_RENEWED), (401, "Not signed in to Kiro.")],
)
@pytest.mark.asyncio
async def test_an_edit_or_rewind_is_refused_with_the_same_reason(
    service, store, monkeypatch, status, text
):
    store.save(_token())
    service.status = status
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setattr(kiro_readiness, "_floor_denied_turn_sync", lambda *_a: False)
    monkeypatch.setattr(kiro_readiness, "_pin_unavailable_sync", lambda *_a: "")
    monkeypatch.setattr(kiro_readiness, "_machine_configured", lambda: False)
    monkeypatch.setattr(kiro_readiness, "_kas_engine_refusal_sync", lambda **_k: "")
    verdict, refusal = await kiro_readiness.kas_turn_verdict("s1", True)
    assert verdict == kiro_readiness.KAS_TURN_REFUSED
    assert refusal.startswith(text)

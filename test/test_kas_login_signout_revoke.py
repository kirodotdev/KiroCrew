"""Signing out of a Google or GitHub sign-in made in the browser also revokes it.

One made with a code can share its session with the page that approved it, so it is
only deleted.

The local sign-out comes first and never depends on that call. The sign-in service is
a loopback server; no test reaches Kiro.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
from datetime import datetime, timedelta, timezone

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _hit_callback,
    _poll_until_terminal,
    _state_from,
    loopback_shape,
)

from kiro_crew.auth import refresh
from kiro_crew.auth import service as service_mod
from kiro_crew.auth.login import device, portal
from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore, TokenStoreError
from kiro_crew.testing.wait import await_until

_SECRET = "rt-very-secret"
#: ``portal.BROWSER_SIGN_IN_EXTRA_KEY``, spelled out: stored sign-ins carry this name.
_MARK = "browser_sign_in"


def _token(
    identity: str = "social", refresh_token: str | None = _SECRET, *, browser: bool = True
) -> KasToken:
    return KasToken(
        access_token=f"at-{identity}",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="Google" if identity == "social" else "BuilderId",
        identity=identity,
        refresh_token=refresh_token,
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
        client_id="cid",
        client_secret="cs",
        extra={_MARK: True} if browser else {},
    )


class _Service:
    def __init__(self) -> None:
        self.status = 200
        self.headers: dict[str, str] = {}
        self.bodies: list[dict] = []
        self.others: list[tuple[str, dict]] = []
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def logout(self, request: web.Request) -> web.Response:
        self.bodies.append(await request.json())
        self.arrived.set()
        await self.release.wait()
        return web.json_response({"message": _SECRET}, status=self.status, headers=self.headers)

    async def sign_in(self, request: web.Request) -> web.Response:
        """Every other call: a code, its approval, a browser exchange, a renewal."""
        body = await request.json()
        self.others.append((request.path, body))
        if request.path == "/oauth/device/authorization":
            url = "https://app.kiro.dev/account/device"
            codes = {"deviceCode": "dc", "userCode": "ABCD-EFGH"}
            return web.json_response(
                {**codes, "verificationUri": url, "verificationUriComplete": url}
            )
        name = {"/oauth/token": "browser", "/oauth/device/poll": "code"}.get(
            request.path, "renewed"
        )
        return web.json_response(
            {
                "status": "authorized",
                "accessToken": f"at-{name}",
                "refreshToken": f"rt-{name}",
                "expiresIn": 3600,
                "profileArn": "arn:aws:codewhisperer:us-east-1:1:profile/x",
            }
        )


@pytest.fixture(autouse=True)
def _direct_connection(_floor_monkeypatch):
    """No proxy of the test host may stand between these tests and the local server."""
    for module in (service_mod, portal, device, refresh):
        _floor_monkeypatch.setattr(module, "resolve_proxy", lambda url: None)


@pytest_asyncio.fixture
async def social(monkeypatch):
    svc = _Service()
    app = web.Application()
    app.router.add_post("/logout", svc.logout)
    app.router.add_post("/{rest:.*}", svc.sign_in)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", str(server.make_url("")).rstrip("/"))
    try:
        yield svc
    finally:
        svc.release.set()
        await server.close()


async def _sign_out(store: TokenStore, identity: str = "social") -> None:
    service = KasLoginService(store)
    try:
        await service.logout(identity)
        assert store.resolve() is None  # before the call has ended
    finally:
        await service.close()


@pytest.mark.parametrize("status", [200, 204, 400, 401, 403, 429, 500, 503])
@pytest.mark.asyncio
async def test_a_sign_out_revokes_once_and_ignores_the_answer(tmp_path, social, caplog, status):
    caplog.set_level(logging.DEBUG)
    social.status = status
    store = TokenStore(tmp_path)
    store.save(_token())
    await _sign_out(store)
    assert social.bodies == [{"refreshToken": _SECRET}]
    assert _SECRET not in caplog.text


@pytest.mark.asyncio
async def test_a_slow_service_never_holds_the_sign_out(tmp_path, social, monkeypatch, caplog):
    monkeypatch.setattr(portal, "REVOKE_TIMEOUT", aiohttp.ClientTimeout(total=0.05))
    social.release.clear()
    store = TokenStore(tmp_path)
    store.save(_token())
    await _sign_out(store)  # close() returns although the service never answered
    assert store.resolve() is None
    assert "sign-out revoke failed: TimeoutError" in caplog.text
    assert _SECRET not in caplog.text


@pytest.mark.asyncio
async def test_a_sign_out_works_with_no_network(tmp_path, monkeypatch, caplog):
    with socket.socket() as taken:  # bound, never listening: every connect is refused
        taken.bind(("127.0.0.1", 0))
        monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", f"http://127.0.0.1:{taken.getsockname()[1]}")
        store = TokenStore(tmp_path)
        store.save(_token())
        await _sign_out(store)
    assert "sign-out revoke failed" in caplog.text
    assert _SECRET not in caplog.text


@pytest.mark.asyncio
async def test_the_token_never_follows_a_redirect(tmp_path, social):
    social.status, social.headers = 307, {"Location": "/logout"}
    store = TokenStore(tmp_path)
    store.save(_token())
    await _sign_out(store)
    assert len(social.bodies) == 1


@pytest.mark.parametrize(
    "token",
    [_token(refresh_token=None), _token("builder_id"), None],
    ids=["none", "other", "empty"],
)
@pytest.mark.asyncio
async def test_nothing_is_asked_without_a_google_or_github_renewal_token(tmp_path, social, token):
    store = TokenStore(tmp_path)
    if token is not None:
        store.save(token)
    await _sign_out(store, token.identity if token else "social")
    assert social.bodies == []


@pytest.mark.asyncio
async def test_a_google_sign_in_below_the_one_in_use_is_revoked_too(tmp_path, social):
    store = TokenStore(tmp_path)
    store.save(_token())
    store.save(_token("builder_id"))
    await _sign_out(store, "builder_id")
    assert social.bodies == [{"refreshToken": _SECRET}]


@pytest.mark.asyncio
async def test_a_new_sign_in_during_the_call_stays(tmp_path, social):
    social.release.clear()
    store = TokenStore(tmp_path)
    store.save(_token())
    service = KasLoginService(store)
    try:
        await service.logout("social")
        await await_until(social.arrived)
        # The call is still open, and it holds no lock a sign-in needs.
        saved = await service._save_token(_token(refresh_token="rt-new"))
        assert saved["status"] == "authorized"
        social.release.set()
    finally:
        await service.close()
    assert store.load("social").refresh_token == "rt-new"
    assert social.bodies == [{"refreshToken": _SECRET}]


@pytest.mark.asyncio
async def test_a_token_renewed_just_before_is_the_one_revoked(tmp_path, social):
    """Another process renewed it: the token read under the delete's lock is sent."""
    store = TokenStore(tmp_path)
    store.save(_token())
    TokenStore(tmp_path).save(_token(refresh_token="rt-renewed"))
    await _sign_out(store)
    assert social.bodies == [{"refreshToken": "rt-renewed"}]


@pytest.mark.asyncio
async def test_a_removed_token_is_revoked_even_when_the_sign_out_then_fails(
    tmp_path, social, monkeypatch
):
    store = TokenStore(tmp_path)
    store.save(_token())

    def _fail() -> None:
        raise TokenStoreError("disk says no")

    monkeypatch.setattr(store, "bump_signout_generation", _fail)
    with pytest.raises(TokenStoreError):
        await _sign_out(store)
    assert store.load("social") is None
    assert social.bodies == [{"refreshToken": _SECRET}]


# ── only a sign-in made in the browser ──


async def _browser_sign_in(service: KasLoginService) -> None:
    begun = await service.begin_loopback("google")
    query = {"login_option": "google", "code": "c", "state": _state_from(begun["auth_url"])}
    await _hit_callback(begun["port"], query)
    assert (await _poll_until_terminal(service, begun["login_id"]))["status"] == "authorized"


async def _code_sign_in(service: KasLoginService) -> None:
    begun = await service.begin_device("google")
    assert (await service.poll_device(begun["login_id"]))["status"] == "authorized"


async def _renew(store: TokenStore) -> dict:
    """Let the stored token end, then answer the engine, which renews it."""
    token = store.load("social")
    token.expires_at = datetime.now(timezone.utc)
    store.save(token)
    async with aiohttp.ClientSession() as session:
        return await KasAuthProvider(store, session=session).get_access_token_callback()


@pytest.mark.asyncio
async def test_a_browser_sign_in_keeps_its_mark_through_a_renewal(
    tmp_path, social, loopback_shape  # noqa: F811
):
    store = TokenStore(tmp_path)
    service = KasLoginService(store)
    try:
        await _browser_sign_in(service)
        answer = await _renew(store)
        await service.logout("social")
    finally:
        await service.close()
    assert social.bodies == [{"refreshToken": "rt-renewed"}]
    # The mark stays in the store: neither the engine nor the service is sent it.
    assert answer["accessToken"] == "at-renewed"
    assert _MARK not in str(answer)
    assert ("/refreshToken", {"refreshToken": "rt-browser"}) in social.others
    assert _MARK not in str(social.others)


@pytest.mark.parametrize("renewed", [False, True])
@pytest.mark.parametrize("over_a_browser_sign_in", [False, True])
@pytest.mark.asyncio
async def test_a_code_sign_in_is_never_revoked(
    tmp_path, social, loopback_shape, over_a_browser_sign_in, renewed  # noqa: F811
):
    store = TokenStore(tmp_path)
    service = KasLoginService(store)
    try:
        if over_a_browser_sign_in:
            await _browser_sign_in(service)
        await _code_sign_in(service)
        if renewed:
            await _renew(store)
        # no mark left from the older one; the sign-in's own login nonce is all it keeps
        assert set(store.load("social").extra) == {"login_nonce"}
        await service.logout("social")
    finally:
        await service.close()
    assert store.resolve() is None
    assert social.bodies == []


@pytest.mark.parametrize("extra", [None, [], "browser_sign_in", {_MARK: "yes"}], ids=str)
@pytest.mark.asyncio
async def test_an_odd_stored_extra_never_breaks_the_sign_out(tmp_path, social, extra):
    store = TokenStore(tmp_path)
    token = _token()
    token.extra = extra
    store.save(token)
    assert store.load("social").extra == extra
    await _sign_out(store)
    assert social.bodies == []


@pytest.mark.asyncio
async def test_a_sign_in_stored_before_the_mark_is_only_deleted(tmp_path, social):
    store = TokenStore(tmp_path)
    store.save(_token(browser=False))
    await _sign_out(store)
    assert social.bodies == []


@pytest.mark.asyncio
async def test_the_proxy_is_looked_up_off_the_event_loop(tmp_path, social, monkeypatch):
    threads: list[int] = []

    def _lookup(url: str) -> None:
        threads.append(threading.get_ident())

    monkeypatch.setattr(portal, "resolve_proxy", _lookup)
    store = TokenStore(tmp_path)
    store.save(_token())
    await _sign_out(store)
    assert len(threads) == 1 and threads[0] != threading.get_ident()


def test_the_shell_command_waits_for_the_call(tmp_path, monkeypatch):
    """`kirocrew kas logout` ends its event loop, so it must let the call end first."""
    from kiro_crew.cli_kas_login import _sign_out as shell_sign_out

    done: list[str] = []

    async def _slow(session, refresh_token: str) -> None:
        await asyncio.sleep(0)
        done.append(refresh_token)

    monkeypatch.setattr(portal, "revoke_sign_in", _slow)
    store = TokenStore(tmp_path)
    store.save(_token())
    asyncio.run(shell_sign_out(KasLoginService(store), "social"))
    assert done == [_SECRET]

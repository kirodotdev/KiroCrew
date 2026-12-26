"""Tests for the loopback (PKCE) sign-in path of KasLoginService.

The listener is real: ``begin_loopback`` binds one of the allowlisted loopback
ports and serves the portal redirect. Tests play the browser by GETting the
callback URL with aiohttp, and the token exchange is the scripted fake session
the device tests use — so no test touches Kiro's servers.

The allowlisted ports are shared machine-wide, so every test cancels its login
(or drives it to a terminal state) before returning: a leaked listener would make
the next test bind a different port, not fail, but would hold the port for the
whole 300s deadline. A signed-in listener keeps answering until that deadline by
design; the rootdir conftest cancels its close task with the test's loop.
"""

from __future__ import annotations

import asyncio
import errno
import socket
import threading
import urllib.parse

import aiohttp
import pytest

from kiro_crew import platform_compat
from kiro_crew.auth.login import portal
from kiro_crew.auth.service import (
    LOOPBACK_TIMEOUT_SECS,
    KasLoginService,
    LoopbackUnavailableError,
    UnknownLoginError,
)
from kiro_crew.auth.shape import Transport
from kiro_crew.auth.store import TokenStore
from kiro_crew.testing.wait import async_wait_until, await_until


class _FakeResp:
    def __init__(self, status: int, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type: str | None = "application/json"):
        return self._payload

    async def text(self):
        return str(self._payload)


class _FakeSession:
    def __init__(self, responses=None):
        self._responses = list(responses or [])
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        self.calls.append((url, json or {}))
        return self._responses.pop(0)

    async def close(self):
        self.closed = True


@pytest.fixture
def loopback_shape(monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", Transport.LOOPBACK.value)
    monkeypatch.delenv("KIRO_AUTH_INSTALL_SHAPE", raising=False)
    # Bind an ephemeral port, not one of the ten shared Cognito-allowlisted
    # ports: those belong to the operator's real sign-in (and to any parallel
    # test worker), so a test must neither collide with them nor squat on them.
    # The rest of the flow is port-agnostic — the redirect URI and the token
    # exchange both take whatever port the socket reports.
    monkeypatch.setattr(portal, "bind_allowed_port", _bind_ephemeral)


def _bind_ephemeral() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    return sock, sock.getsockname()[1]


def _port_is_closed(port: int) -> bool:
    """True when nothing listens on the loopback port any more."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(("127.0.0.1", port))
    except OSError:
        return True
    else:
        return False
    finally:
        probe.close()


def _service(tmp_path, responses=None):
    session = _FakeSession(responses)
    return KasLoginService(TokenStore(tmp_path), session=session), session


def _state_from(auth_url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)["state"][0]


async def _hit_callback(port: int, query: dict[str, str]) -> str:
    url = f"http://127.0.0.1:{port}/oauth/callback?{urllib.parse.urlencode(query)}"
    async with aiohttp.ClientSession() as s:
        async with s.get(url) as resp:
            return await resp.text()


async def _poll_until_terminal(service, login_id):
    async def _terminal():
        result = await service.poll_device(login_id)
        return result if result["status"] != "pending" else None

    return await async_wait_until(
        _terminal, describe=lambda: "login never reached a terminal state"
    )


@pytest.mark.asyncio
async def test_begin_loopback_refused_when_transport_is_device(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", Transport.DEVICE.value)
    service, _ = _service(tmp_path)
    with pytest.raises(LoopbackUnavailableError):
        await service.begin_loopback("google")


@pytest.mark.asyncio
async def test_begin_loopback_rejects_non_social_provider(tmp_path, loopback_shape):
    service, _ = _service(tmp_path)
    with pytest.raises(ValueError):
        await service.begin_loopback("builder_id")


@pytest.mark.asyncio
async def test_begin_loopback_returns_portal_url_and_holds_a_port(tmp_path, loopback_shape):
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    try:
        assert 0 < begin["port"] < 65536
        assert not _port_is_closed(begin["port"])  # the listener is up before we return
        parsed = urllib.parse.urlparse(begin["auth_url"])
        q = urllib.parse.parse_qs(parsed.query)
        assert parsed.path == "/signin"
        assert q["code_challenge_method"] == ["S256"]
        assert q["redirect_uri"] == [f"http://localhost:{begin['port']}"]
        assert q["redirect_from"] == ["kirocli"]
        assert begin["auth_url"] == begin["verification_uri_complete"]
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    finally:
        await service.cancel(begin["login_id"])


@pytest.mark.asyncio
async def test_loopback_callback_exchanges_code_and_persists(tmp_path, loopback_shape):
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(
                200,
                {
                    "accessToken": "at-lb",
                    "refreshToken": "rt-lb",
                    "expiresIn": 3600,
                    "profileArn": "arn:aws:kiro::1:profile/social",
                },
            )
        ],
    )
    begin = await service.begin_loopback("github")
    page = await _hit_callback(
        begin["port"],
        {"login_option": "github", "code": "code-1", "state": _state_from(begin["auth_url"])},
    )
    assert "Login complete" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Github"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.identity == "social"
    # The exchange carried the code, the PKCE verifier, and the rebuilt redirect URI.
    url, body = session.calls[-1]
    assert url.endswith("/oauth/token")
    assert body["code"] == "code-1"
    assert body["code_verifier"]
    assert body["redirect_uri"] == (
        f"http://localhost:{begin['port']}/oauth/callback?login_option=github"
    )
    # Terminal: the entry is gone.
    with pytest.raises(UnknownLoginError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_loopback_callback_without_state_is_error_and_saves_nothing(tmp_path, loopback_shape):
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    page = await _hit_callback(begin["port"], {"login_option": "google", "code": "c"})
    assert "Login failed" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "error"
    assert _port_is_closed(begin["port"])
    assert result["code"] == "loopback_failed"
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_loopback_tab_of_a_replaced_sign_in_changes_nothing(tmp_path, loopback_shape):
    """Start over re-binds the same port, so the replaced sign-in's tab comes back to it."""
    ok = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}
    service, session = _service(tmp_path, responses=[_FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    for older_tab in (
        {"login_option": "google", "code": "older", "state": "older-sign-in"},
        {"error": "access_denied", "state": "older-sign-in"},
    ):
        assert "replaced by a newer one" in await _hit_callback(begin["port"], older_tab)
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    page = await _hit_callback(
        begin["port"],
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    assert "Login complete" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "authorized"
    assert [body["code"] for _, body in session.calls] == ["c"]


@pytest.mark.asyncio
async def test_loopback_second_tab_after_sign_in_gets_a_page(tmp_path, loopback_shape):
    """A later tab of a finished sign-in gets a page from the listener, not a closed port."""
    ok = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}
    service, session = _service(tmp_path, responses=[_FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    query = {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])}
    assert "Login complete" in await _hit_callback(begin["port"], query)
    assert "already finished" in await _hit_callback(begin["port"], query)
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "authorized"
    # Still answering once the sign-in landed and its entry is gone.
    assert "already finished" in await _hit_callback(begin["port"], query)
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_a_new_sign_in_retires_a_signed_in_listener(tmp_path, loopback_shape, monkeypatch):
    """The next sign-in takes the port back, as a container maps only a few."""
    held: list[socket.socket] = []

    def _bind_and_hold():
        sock, port = _bind_ephemeral()
        held.append(sock)
        return sock, port

    monkeypatch.setattr(portal, "bind_allowed_port", _bind_and_hold)
    ok = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}
    service, _ = _service(tmp_path, responses=[_FakeResp(200, ok)])
    first = await service.begin_loopback("google")
    query = {"login_option": "google", "code": "c", "state": _state_from(first["auth_url"])}
    assert "Login complete" in await _hit_callback(first["port"], query)
    assert (await _poll_until_terminal(service, first["login_id"]))["status"] == "authorized"
    second = await service.begin_loopback("google")
    try:
        # The first listener's own socket, not its port number: the second listener
        # (or another test worker) can be handed that ephemeral port again.
        assert held[0].fileno() == -1
    finally:
        await service.cancel(second["login_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["/oauth/callback/", "//oauth/callback", "/oauth//callback", "/OAuth/Callback"]
)
async def test_loopback_near_miss_callback_path_fails_fast(tmp_path, loopback_shape, path):
    service, session = _service(tmp_path)
    begin = await service.begin_loopback("google")
    query = urllib.parse.urlencode(
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])}
    )
    async with aiohttp.ClientSession() as s:
        async with s.get(f"http://127.0.0.1:{begin['port']}{path}?{query}") as resp:
            assert resp.status == 404
            assert "Sign-in could not finish" in await resp.text()
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "error"
    assert result["code"] == "loopback_wrong_address"
    assert "not a callback address" in result["error"]
    assert session.calls == []
    assert TokenStore(tmp_path).resolve() is None


class _RaisingResp:
    """A token request that fails before the auth service answers."""

    def __init__(self, err: BaseException):
        self._err = err

    async def __aenter__(self):
        raise self._err

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response, error",
    [
        (_FakeResp(500, "boom"), "token exchange failed: HTTP 500 boom"),
        (_RaisingResp(aiohttp.ClientConnectionError("connection refused")), "connection refused"),
        (_RaisingResp(asyncio.TimeoutError()), ""),
    ],
)
async def test_loopback_failed_code_exchange_is_its_own_code(
    tmp_path, loopback_shape, response, error
):
    """The browser came back with a good code; the exchange, not the return, failed."""
    service, _ = _service(tmp_path, responses=[response])
    begin = await service.begin_loopback("google")
    page = await _hit_callback(
        begin["port"],
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    # The tab is answered after the exchange, so it names the failure, in fixed
    # words that leave the auth service's response body off the page.
    assert "Login complete" not in page
    assert "Sign-in could not finish" in page
    assert "boom" not in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "error", "code": "loopback_exchange_failed", "error": error}
    assert TokenStore(tmp_path).resolve() is None


class _GatedResp(_FakeResp):
    """A token answer held back until the test releases it."""

    def __init__(self, status: int, payload):
        super().__init__(status, payload)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        await self.release.wait()
        return self


@pytest.mark.asyncio
async def test_loopback_tab_says_login_complete_only_after_the_exchange(tmp_path, loopback_shape):
    ok = {"accessToken": "a", "expiresIn": 3600, "profileArn": "arn:p"}
    gated = _GatedResp(200, ok)
    service, _ = _service(tmp_path, responses=[gated])
    begin = await service.begin_loopback("google")
    page = asyncio.create_task(
        _hit_callback(
            begin["port"],
            {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
        )
    )
    await await_until(gated.entered, what="the token request")
    # The exchange is in flight: the tab has no answer yet.
    assert not page.done()
    gated.release.set()
    assert "Login complete" in await await_until(page, what="the tab's page")
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Google"}


@pytest.mark.asyncio
async def test_loopback_cancelled_mid_exchange_tells_the_tab(tmp_path, loopback_shape):
    gated = _GatedResp(200, {"accessToken": "a", "expiresIn": 3600, "profileArn": "arn:p"})
    service, _ = _service(tmp_path, responses=[gated])
    begin = await service.begin_loopback("google")
    page = asyncio.create_task(
        _hit_callback(
            begin["port"],
            {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
        )
    )
    await await_until(gated.entered, what="the token request")
    await service.cancel(begin["login_id"])
    text = await await_until(page, what="the tab's page")
    assert "Login complete" not in text
    assert "Sign-in could not finish" in text
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_loopback_stray_hits_without_our_state_change_nothing(tmp_path, loopback_shape):
    ok = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}
    service, session = _service(tmp_path, responses=[_FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    async with aiohttp.ClientSession() as s:
        for stray in ("/favicon.ico", "/oauth/callback/?state=not-ours&code=c"):
            async with s.get(f"http://127.0.0.1:{begin['port']}{stray}") as resp:
                assert resp.status == 404
                assert "Sign-in could not finish" not in await resp.text()
    # The real callback still completes, so the stray hits did not end the login.
    page = await _hit_callback(
        begin["port"],
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    assert "Login complete" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "authorized"
    assert len(session.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, page_says",
    [
        ("access_denied", "Login failed: the sign-in was cancelled or not approved. You can"),
        ("server_error", "Login failed: the sign-in service ran into a problem. You can"),
        (
            "temporarily_unavailable",
            "Login failed: the sign-in service is temporarily unavailable.",
        ),
        ("invalid_scope", "Login failed: the sign-in service did not accept the request. You"),
        ("not_an_rfc_code", "Login failed. You can close this window"),
    ],
)
async def test_loopback_portal_error_is_error(tmp_path, loopback_shape, error, page_says):
    """The tab names an RFC 6749 error code's reason in fixed words, never the provider's text."""
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    page = await _hit_callback(
        begin["port"], {"error": error, "error_description": "<b>provider text</b>"}
    )
    assert page_says in page
    assert "provider text" not in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {
        "status": "error",
        "code": "loopback_failed",
        "error": f"portal returned error: {error}",
    }


_OK = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "landing, responses, path, status, says",
    [
        ("signed in", [_FakeResp(200, _OK)], "/oauth/callback", 200, "Login complete"),
        ("exchange failed", [_FakeResp(500, "boom")], "/oauth/callback", 200, "could not finish"),
        ("login failed", [], "/oauth/callback", 200, "Login failed"),
        ("already finished", [_FakeResp(200, _OK)], "/oauth/callback", 200, "already finished"),
        ("replaced", [], "/oauth/callback", 200, "replaced by a newer one"),
        ("wrong address", [], "/oauth/callback/", 404, "could not finish here"),
    ],
)
async def test_every_page_the_tab_lands_on_is_titled_and_names_the_dashboard(
    tmp_path, loopback_shape, landing, responses, path, status, says
):
    service, _ = _service(tmp_path, responses=responses)
    begin = await service.begin_loopback("google")
    query = {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])}
    if landing == "login failed":
        query = {"error": "access_denied"}
    elif landing == "replaced":
        query["state"] = "older-sign-in"
    url = f"http://127.0.0.1:{begin['port']}{path}?{urllib.parse.urlencode(query)}"
    try:
        async with aiohttp.ClientSession() as s:
            if landing == "already finished":
                async with s.get(url) as first_tab:
                    assert first_tab.status == 200
            async with s.get(url) as resp:
                assert (resp.status, resp.content_type) == (status, "text/html")
                page = await resp.text()
    finally:
        await service.cancel(begin["login_id"])
    assert says in page
    assert "<title>Kiro Crew sign-in</title>" in page
    assert "the Kiro Crew dashboard" in page


@pytest.mark.asyncio
async def test_loopback_timeout_reports_expired_with_fallback_code(
    tmp_path, loopback_shape, monkeypatch
):
    """A listener nobody reaches (browser on another machine) must degrade, not hang."""
    monkeypatch.setattr("kiro_crew.auth.service.LOOPBACK_TIMEOUT_SECS", 0.05)
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "expired", "code": "loopback_timeout"}
    assert LOOPBACK_TIMEOUT_SECS == 300.0  # the module default is untouched


@pytest.mark.asyncio
async def test_cancel_releases_the_port_for_reuse(tmp_path, loopback_shape):
    service, _ = _service(tmp_path)
    first = await service.begin_loopback("google")
    assert not _port_is_closed(first["port"])
    await service.cancel(first["login_id"])
    # cancel() returns only once the listener has closed its socket.
    assert _port_is_closed(first["port"])
    with pytest.raises(UnknownLoginError):
        await service.poll_device(first["login_id"])
    # A fresh login binds again without tripping over the released listener.
    second = await service.begin_loopback("google")
    try:
        assert not _port_is_closed(second["port"])
    finally:
        await service.cancel(second["login_id"])
    # Cancelling an unknown id is a no-op, not an error.
    await service.cancel("nope")


@pytest.mark.asyncio
async def test_close_releases_pending_loopback_logins(tmp_path, loopback_shape):
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    await service.close()
    # The listener is gone as soon as close() returns, and a fresh service can bind again.
    assert _port_is_closed(begin["port"])
    other, _ = _service(tmp_path)
    again = await other.begin_loopback("google")
    try:
        assert not _port_is_closed(again["port"])
    finally:
        await other.cancel(again["login_id"])


@pytest.mark.asyncio
async def test_a_listener_cancelled_before_its_first_step_closes_its_socket(
    tmp_path, loopback_shape, monkeypatch
):
    # Hold every bound socket, as a reference cycle under load can, so the port
    # is released by the service and not by the garbage collector.
    held: list[socket.socket] = []

    def _bind_and_hold():
        sock, port = _bind_ephemeral()
        held.append(sock)
        return sock, port

    monkeypatch.setattr(portal, "bind_allowed_port", _bind_and_hold)
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google")
    await service.close()
    assert held[0].fileno() == -1
    assert _port_is_closed(begin["port"])


@pytest.mark.asyncio
async def test_all_ports_busy_is_loopback_unavailable(tmp_path, loopback_shape, monkeypatch):
    def _no_ports():
        raise portal.PortalAuthError("all callback ports in use")

    monkeypatch.setattr(portal, "bind_allowed_port", _no_ports)
    service, _ = _service(tmp_path)
    with pytest.raises(LoopbackUnavailableError):
        await service.begin_loopback("google")


@pytest.mark.asyncio
async def test_loopback_provider_follows_the_portal_choice_not_the_button(tmp_path, loopback_shape):
    """The Kiro portal is where Google vs GitHub is actually picked.

    Clicking Google here only opened the portal; if the user picks GitHub on it,
    the stored credential must say GitHub — KAS classifies the account by it.
    """
    ok = {"accessToken": "a", "expiresIn": 3600, "profileArn": "arn:p"}
    service, _ = _service(tmp_path, responses=[_FakeResp(200, ok), _FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    await _hit_callback(
        begin["port"],
        {"login_option": "github", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Github"}

    # An unrecognised/empty login_option falls back to the clicked provider.
    begin2 = await service.begin_loopback("google")
    await _hit_callback(begin2["port"], {"code": "c2", "state": _state_from(begin2["auth_url"])})
    result2 = await _poll_until_terminal(service, begin2["login_id"])
    assert result2 == {"status": "authorized", "provider": "Google"}


@pytest.mark.asyncio
async def test_cancelled_loopback_never_persists_even_after_callback(tmp_path, loopback_shape):
    """Persistence happens in the poll, not the listener task.

    The callback can land (and the exchange succeed) after the user has already
    clicked "use a code instead": the credential must not appear behind their back.
    """
    ok = {"accessToken": "a", "expiresIn": 3600, "profileArn": "arn:p"}
    service, _ = _service(tmp_path, responses=[_FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    await _hit_callback(
        begin["port"],
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    # Let the task finish the exchange before anyone polls, then cancel the login.
    await asyncio.sleep(0.1)
    await service.cancel(begin["login_id"])
    assert TokenStore(tmp_path).resolve() is None
    with pytest.raises(UnknownLoginError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_cancel_cannot_interleave_with_an_in_flight_save(tmp_path, loopback_shape):
    """A cancel issued while the poll is persisting waits for the write to land.

    The poll holds the pending lock across the store write, so cancel either runs
    before it (nothing is ever written) or after it (the poll has already answered
    ``authorized``). It must never return in between, with the abandoned
    credential still on its way to disk.
    """
    ok = {"accessToken": "a", "expiresIn": 3600, "profileArn": "arn:p"}
    service, _ = _service(tmp_path, responses=[_FakeResp(200, ok)])
    begin = await service.begin_loopback("google")
    await _hit_callback(
        begin["port"],
        {"login_option": "google", "code": "c", "state": _state_from(begin["auth_url"])},
    )
    await asyncio.sleep(0.1)  # let the listener finish the exchange

    save_started = threading.Event()
    release_save = threading.Event()
    real_save = service._store.save
    saves: list[str] = []

    def slow_save(token):
        save_started.set()
        assert release_save.wait(5), "test never released the save"
        saves.append(token.identity)
        real_save(token)

    service._store.save = slow_save  # type: ignore[method-assign]

    poll = asyncio.create_task(service.poll_device(begin["login_id"]))
    await asyncio.to_thread(save_started.wait, 5)
    cancel = asyncio.create_task(service.cancel(begin["login_id"]))
    await asyncio.sleep(0.1)
    # The write is still blocked, so cancel must still be waiting on the lock.
    assert not cancel.done()
    release_save.set()
    result = await poll
    await cancel
    assert result == {"status": "authorized", "provider": "Google"}
    assert saves == ["social"]  # written exactly once, after which cancel was a no-op
    assert TokenStore(tmp_path).resolve() is not None


# ── bind_allowed_port (the production binder, driven against ephemeral ports) ──


def _free_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_bind_allowed_port_skips_a_busy_port_and_listens_on_the_next(monkeypatch):
    # A squatter on the first candidate must be skipped, not fatal; the port
    # actually bound must already be listening when the binder returns (a
    # redirect can arrive before the serving task starts).
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    try:
        # The binder takes a fixed list of ports, so the free one is picked and released
        # first; another process can take it meanwhile, and then every candidate is busy.
        # That is a lost race, not the subject, so a fresh port is picked (D9).
        for attempt in range(5):
            free = _free_port()
            monkeypatch.setattr(portal, "CALLBACK_PORTS", (busy.getsockname()[1], free))
            try:
                sock, port = portal.bind_allowed_port()
            except portal.PortalAuthError:
                if attempt == 4:
                    raise
                continue
            break
        try:
            assert port == free
            assert not _port_is_closed(port)
        finally:
            sock.close()
    finally:
        busy.close()


def test_bind_allowed_port_reports_when_every_port_is_taken(monkeypatch):
    holders = []
    for _ in range(2):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        holders.append(s)
    monkeypatch.setattr(portal, "CALLBACK_PORTS", tuple(s.getsockname()[1] for s in holders))
    try:
        with pytest.raises(portal.PortalAuthError, match="all callback ports in use"):
            portal.bind_allowed_port()
    finally:
        for s in holders:
            s.close()


@pytest.mark.parametrize("posix", [True, False], ids=["posix", "windows"])
def test_bind_allowed_port_sets_the_platform_exclusivity_option(monkeypatch, posix):
    """POSIX sets SO_REUSEADDR (a TIME_WAIT rebind); Windows sets SO_EXCLUSIVEADDRUSE alone.

    On Windows two listeners that both set SO_REUSEADDR share one address, so the
    busy-port skip does not see a port held by another SO_REUSEADDR listener as busy.
    """
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", -5)
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", exclusive, raising=False)
    monkeypatch.setattr(platform_compat, "IS_POSIX", posix)
    # Only the IPv4 listener's options are pinned here; the [::1] hold sets its own.
    monkeypatch.setattr(portal.ssm, "hold_loopback_port", lambda port: None)
    # Port 0: the OS picks the port at bind time, so no other listener can take it first.
    monkeypatch.setattr(portal, "CALLBACK_PORTS", (0,))
    options: list[int] = []
    real_setsockopt = socket.socket.setsockopt

    def spy(self, level, opt, value, *rest):
        options.append(opt)
        # The Windows-only option is recorded, never applied: other platforms may not define it.
        if opt == socket.SO_REUSEADDR:
            real_setsockopt(self, level, opt, value, *rest)

    monkeypatch.setattr(socket.socket, "setsockopt", spy)
    sock, _port = portal.bind_allowed_port()
    sock.close()
    assert options == ([socket.SO_REUSEADDR] if posix else [exclusive])


def _shares_the_port_with_a_reuseaddr_listener(port: int) -> bool:
    """Whether a second SO_REUSEADDR socket can bind *port* beside a live listener."""
    twin = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    twin.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        twin.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        twin.close()
    return True


def test_a_sign_in_skips_a_port_another_reuseaddr_listener_holds(monkeypatch):
    """Real sockets: the held port is skipped on every platform, including Windows.

    The control states what the option does: a second SO_REUSEADDR socket shares the
    address on Windows and is refused on POSIX. Without the Windows branch in
    ``bind_allowed_port`` the Windows run takes the held port, so the returned candidate
    is ``taken`` instead of 0 and the assertion fails there.
    """
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    taken = held.getsockname()[1]
    try:
        assert _shares_the_port_with_a_reuseaddr_listener(taken) is platform_compat.IS_WINDOWS
        # Port 0 as the next candidate: the OS picks the port at bind time, so no other
        # listener can take it first.
        monkeypatch.setattr(portal, "CALLBACK_PORTS", (taken, 0))
        sock, port = portal.bind_allowed_port()
        try:
            # The binder returns the candidate it bound, not the port the OS assigned.
            assert port == 0
            assert sock.getsockname()[1] not in (0, taken)
        finally:
            sock.close()
    finally:
        held.close()


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


needs_ipv6 = pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback")


def _v6_listener(port: int) -> socket.socket:
    stranger = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    stranger.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    stranger.bind(("::1", port))
    stranger.listen(1)
    return stranger


@needs_ipv6
def test_a_sign_in_listener_keeps_a_stranger_off_ipv6_localhost(monkeypatch):
    """The redirect says ``localhost``: ``[::1]`` at the port is held while the listener lives."""
    # Several fresh ephemeral candidates: another worker may already hold [::1] at the
    # port the OS picks, and then the loop's skip moves on instead of failing the test.
    monkeypatch.setattr(portal, "CALLBACK_PORTS", (0,) * 8)
    sock, _port = portal.bind_allowed_port()
    bound = sock.getsockname()[1]
    hold = getattr(sock, "_hold", None)
    try:
        with pytest.raises(OSError):
            _v6_listener(bound).close()
    finally:
        sock.close()
    assert hold is not None
    # Closing the listener closes the hold with it. Checked on the socket, not by
    # rebinding the port, which another worker may take in between.
    assert hold.fileno() == -1


@needs_ipv6
def test_a_sign_in_skips_a_port_whose_ipv6_localhost_is_taken(monkeypatch):
    """A candidate whose ``[::1]`` hold is refused is closed, and the next one is tried.

    The refusal is made at the hold seam so the OS's choice of ports cannot decide the
    outcome; the real ``[::1]`` reservation is checked by the listener-lifetime test.
    """
    held: list[int] = []

    def hold(port: int) -> None:
        held.append(port)
        if len(held) == 1:
            raise OSError(errno.EADDRINUSE, "address already in use")
        return None

    listeners: list[socket.socket] = []

    class Recorded(portal._HeldListener):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            listeners.append(self)

    monkeypatch.setattr(portal.ssm, "hold_loopback_port", hold)
    monkeypatch.setattr(portal, "_HeldListener", Recorded)
    # Port 0: the OS picks each port at bind time, so no other listener can take it first.
    monkeypatch.setattr(portal, "CALLBACK_PORTS", (0, 0))
    sock, port = portal.bind_allowed_port()
    try:
        assert port == 0
        assert len(held) == 2
        assert sock.getsockname()[1] == held[1]
        assert not _port_is_closed(held[1])
        # The skipped candidate's IPv4 socket was closed. Checked on the socket, not
        # by rebinding its port, which another worker may take in between.
        assert len(listeners) == 2 and listeners[1] is sock
        assert listeners[0].fileno() == -1
    finally:
        sock.close()


def test_a_host_without_ipv6_loopback_still_signs_in(monkeypatch):
    monkeypatch.setattr(portal.ssm, "hold_loopback_port", lambda port: None)
    monkeypatch.setattr(portal, "CALLBACK_PORTS", (0,))
    sock, port = portal.bind_allowed_port()
    try:
        assert port == 0
        assert not _port_is_closed(sock.getsockname()[1])
    finally:
        sock.close()

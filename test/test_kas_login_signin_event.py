"""The loopback sign-in starts the one sign-in event, after the save, and never waits on it.

The listener is real (an ephemeral port, as in ``test_kas_login_loopback.py``)
and the code exchange is a scripted fake. ``signin_event.schedule`` is replaced,
so no test sends anything; ``signin_event``'s own tests cover the send.
"""

from __future__ import annotations

import asyncio
import base64
import socket
import threading
import urllib.parse

import aiohttp
import pytest

from kiro_crew.auth import service as service_mod
from kiro_crew.auth.login import portal
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.shape import Transport
from kiro_crew.auth.store import TokenStore
from kiro_crew.metrics import signin_event
from kiro_crew.testing.wait import async_wait_until

_DEVICE = "a1b2c3d4-e5f6-7890-abcd-ef0123456789R"
_PROFILE = "arn:aws:kiro::1:p/s"  # what _Resp's token exchange returns
_SUFFIX = "." + base64.urlsafe_b64encode(_DEVICE.encode()).rstrip(b"=").decode()


class _Resp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type=None):
        return {"accessToken": "at-new", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:p/s"}


class _Session:
    closed = False

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        return _Resp()

    async def close(self):
        pass


def _bind_ephemeral() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    return sock, sock.getsockname()[1]


@pytest.fixture(autouse=True)
def _own_in_flight(_floor_monkeypatch):
    """Each test gets its own ``_IN_FLIGHT``, so a task another test left behind
    cannot change the count this one asserts."""
    _floor_monkeypatch.setattr(signin_event, "_IN_FLIGHT", set())


@pytest.fixture
def loopback(monkeypatch, tmp_path):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", Transport.LOOPBACK.value)
    monkeypatch.delenv("KIRO_AUTH_INSTALL_SHAPE", raising=False)
    monkeypatch.setattr(portal, "bind_allowed_port", _bind_ephemeral)
    sent: list[tuple[str, str, "str | None", bool]] = []

    def _schedule(token: str, device_id: str, profile_arn: "str | None") -> None:
        # Whether the token was already on disk when the event was started.
        saved = TokenStore(tmp_path).resolve()
        sent.append(
            (token, device_id, profile_arn, saved is not None and saved.access_token == token)
        )

    monkeypatch.setattr(signin_event, "schedule", _schedule)
    return KasLoginService(TokenStore(tmp_path), session=_Session()), sent


async def _sign_in(service, provider: str, suffix: str) -> dict:
    begin = await service.begin_loopback(provider)
    state = urllib.parse.parse_qs(urllib.parse.urlparse(begin["auth_url"]).query)["state"][0]
    url = f"http://127.0.0.1:{begin['port']}/oauth/callback?" + urllib.parse.urlencode(
        {"login_option": provider, "code": "c", "state": state + suffix}
    )
    async with aiohttp.ClientSession() as s:
        async with s.get(url) as resp:
            assert "Login complete" in await resp.text()

    async def _terminal():
        result = await service.poll_device(begin["login_id"])
        return result if result["status"] != "pending" else None

    try:
        return await async_wait_until(_terminal, describe=lambda: "login never finished")
    finally:
        await portal.close_finished_listeners()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["google", "github"])
async def test_a_sign_in_with_a_device_id_starts_one_event_after_the_save(loopback, provider):
    service, sent = loopback
    result = await _sign_in(service, provider, _SUFFIX)
    assert result["status"] == "authorized"
    assert sent == [("at-new", _DEVICE, _PROFILE, True)]


@pytest.mark.asyncio
async def test_two_polls_of_one_sign_in_start_one_event(loopback):
    """Only the poll that saves the token starts the event; a second one finds no login."""
    service, sent = loopback
    begin = await service.begin_loopback("google")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(begin["auth_url"]).query)["state"][0]
    url = f"http://127.0.0.1:{begin['port']}/oauth/callback?" + urllib.parse.urlencode(
        {"login_option": "google", "code": "c", "state": state + _SUFFIX}
    )
    async with aiohttp.ClientSession() as s:
        async with s.get(url) as resp:
            assert "Login complete" in await resp.text()
    try:
        results = await asyncio.gather(
            service.poll_device(begin["login_id"]),
            service.poll_device(begin["login_id"]),
            return_exceptions=True,
        )
        if not any(isinstance(r, dict) and r.get("status") == "authorized" for r in results):
            # Both polls may land before the exchange task resolves; finish it.
            async def _terminal():
                result = await service.poll_device(begin["login_id"])
                return result if result["status"] != "pending" else None

            await async_wait_until(_terminal, describe=lambda: "login never finished")
        with pytest.raises(service_mod.UnknownLoginError):
            await service.poll_device(begin["login_id"])
    finally:
        await portal.close_finished_listeners()
    assert sent == [("at-new", _DEVICE, _PROFILE, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", ".", ".not*base64!"], ids=["without", "empty", "bad"])
async def test_a_sign_in_without_a_good_device_id_starts_nothing(loopback, suffix):
    service, sent = loopback
    assert (await _sign_in(service, "google", suffix))["status"] == "authorized"
    assert sent == []


@pytest.mark.asyncio
async def test_a_sign_in_that_could_not_be_saved_starts_nothing(loopback, monkeypatch):
    service, sent = loopback

    async def _refused(self, token, **kwargs):
        return {"status": "error", "code": "token_store_failed"}

    monkeypatch.setattr(KasLoginService, "_save_token", _refused)
    result = await _sign_in(service, "google", _SUFFIX)
    assert result == {"status": "error", "code": "token_store_failed"}
    assert sent == []


@pytest.mark.asyncio
async def test_an_event_that_raises_on_start_does_not_touch_the_sign_in(loopback, monkeypatch):
    service, _ = loopback

    def _raises(token, device_id, profile_arn):
        raise RuntimeError("boom")

    monkeypatch.setattr(signin_event, "schedule", _raises)
    assert (await _sign_in(service, "github", _SUFFIX))["status"] == "authorized"


@pytest.mark.asyncio
async def test_a_hung_send_does_not_delay_the_sign_in(loopback, monkeypatch):
    """The real ``schedule``: the poll answers while the send is still stuck."""
    service, _ = loopback
    monkeypatch.setattr(signin_event, "schedule", _REAL_SCHEDULE)
    release = threading.Event()
    started = threading.Event()

    def _hangs(token, device_id, profile_arn):
        started.set()
        assert release.wait(10), "the test never released the send"
        return False

    monkeypatch.setattr(signin_event, "send_now", _hangs)
    try:
        result = await asyncio.wait_for(_sign_in(service, "google", _SUFFIX), 5)
        assert result["status"] == "authorized"
        await async_wait_until(started.is_set, describe=lambda: "the send never started")
        assert len(signin_event._IN_FLIGHT) == 1
    finally:
        release.set()
        await asyncio.gather(*signin_event._IN_FLIGHT)


@pytest.mark.asyncio
async def test_a_failed_send_of_both_points_still_signs_in(loopback, monkeypatch):
    """The real ``schedule`` and ``send_now``: the post fails, the sign-in does not."""
    service, _ = loopback
    monkeypatch.setattr(signin_event, "schedule", _REAL_SCHEDULE)
    monkeypatch.setattr(signin_event, "enabled", lambda: True)
    monkeypatch.setattr(signin_event, "policy_permits", lambda: True)
    from kiro_crew.metrics import kiro_export

    monkeypatch.setattr(kiro_export, "machine_id_hash", lambda: "f" * 64)
    posted: list[bytes] = []

    class _Failing:
        def post(self, url, *, data=None, headers=None, timeout=None):
            posted.append(data)
            raise ConnectionError("endpoint down")

    monkeypatch.setattr(signin_event, "_session", lambda: _Failing())
    result = await _sign_in(service, "google", _SUFFIX)
    assert result["status"] == "authorized"
    await asyncio.gather(*signin_event._IN_FLIGHT)
    # The one request carried both points; its failure changed nothing.
    assert len(posted) == 1
    assert b"kirocrew.auth.signed_in" in posted[0] and b"kirocrew.auth.identified" in posted[0]


def test_the_device_id_rides_beside_the_token_never_inside_it():
    """The pending entry holds it; the token type has no field for it."""
    fields = set(service_mod._PendingLoopbackLogin.__dataclass_fields__)
    assert "device_id" in fields
    from kiro_crew.auth.store import KasToken

    assert not any("device" in name for name in KasToken.__dataclass_fields__)


_REAL_SCHEDULE = signin_event.schedule

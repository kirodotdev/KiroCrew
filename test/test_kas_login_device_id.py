"""The portal's analytics device ID on the Google / GitHub loopback callback.

The sign-in URL opts in with ``state_ext=amp1``; a portal that supports it answers
with ``state=<state>.<base64url(device id)>``, and one that does not (or a browser
with no analytics consent) answers with ``state`` alone. These tests pin both
halves together, because the opt-in alone would fail every suffixed callback.

The four shared cases (with, without, empty and bad suffix) run against the pure
split and against a real listener. A mismatched first part must still be refused:
the suffix never loosens the CSRF check.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import socket
import urllib.parse

import aiohttp
import pytest

from kiro_crew.auth.login import portal
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.shape import Transport
from kiro_crew.auth.store import TokenStore
from kiro_crew.testing.wait import async_wait_until

_DEVICE_ID = "a1b2c3d4-e5f6-7890-abcd-ef0123456789R"
_ENCODED = base64.urlsafe_b64encode(_DEVICE_ID.encode()).rstrip(b"=").decode()

# (callback state suffix, device ID the caller gets). The four shared cases.
_SHARED_CASES = [
    pytest.param("." + _ENCODED, _DEVICE_ID, id="with-suffix"),
    pytest.param("", None, id="without-suffix"),
    pytest.param(".", None, id="empty-suffix"),
    pytest.param(".not*base64!", None, id="bad-suffix"),
]


# ---- the split ---------------------------------------------------------------


@pytest.mark.parametrize(("suffix", "device_id"), _SHARED_CASES)
def test_split_keeps_the_sent_state_and_decodes_only_a_good_suffix(suffix, device_id):
    assert portal.split_callback_state("S1x" + suffix) == ("S1x", device_id)


@pytest.mark.parametrize(
    "suffix",
    [
        # Decodes, but to bytes that are not UTF-8.
        base64.urlsafe_b64encode(b"\xff\xfe\xfd").decode(),
        # A length no base64 text can have.
        "A",
        # Standard base64's own characters are not base64url.
        "ab+/",
        # Decodes to text with a space or a control character.
        base64.urlsafe_b64encode(b"dev id").decode(),
        base64.urlsafe_b64encode(b"dev\nid").decode(),
        # Longer than any device ID.
        base64.urlsafe_b64encode(b"x" * 300).decode(),
    ],
)
def test_split_drops_any_suffix_that_is_not_a_plain_device_id(suffix):
    assert portal.split_callback_state("S1x." + suffix) == ("S1x", None)


def test_split_accepts_a_padded_suffix():
    padded = base64.urlsafe_b64encode(b"dev-1").decode()
    assert padded.endswith("=")
    assert portal.split_callback_state("S1x." + padded) == ("S1x", "dev-1")


def test_split_is_at_the_last_dot():
    # The first part is everything before the LAST dot, so a forged extra segment
    # stays in the part that must equal the sent state.
    assert portal.split_callback_state("S1x.extra." + _ENCODED) == ("S1x.extra", _DEVICE_ID)


def test_a_state_with_nothing_before_the_dot_is_kept_whole():
    assert portal.split_callback_state("." + _ENCODED) == ("." + _ENCODED, None)


def test_the_sign_in_url_opts_in():
    q = urllib.parse.parse_qs(urllib.parse.urlparse(portal.build_auth_url(3128, "S", "C")).query)
    assert q["state_ext"] == ["amp1"]
    assert q["state"] == ["S"]


# ---- a real listener ---------------------------------------------------------


def _bind_ephemeral() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    return sock, sock.getsockname()[1]


async def _get(port: int, path: str, query: dict[str, str]) -> tuple[int, str]:
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    async with aiohttp.ClientSession() as s:
        async with s.get(url, allow_redirects=False) as resp:
            return resp.status, await resp.text()


class _Listener:
    """``wait_for_callback`` on an ephemeral port with a finish that records its input."""

    def __init__(self, state: str = "S1x") -> None:
        self.state = state
        self.callbacks: list[dict] = []
        self.sock, self.port = _bind_ephemeral()

    async def _finish(self, callback: dict) -> str:
        self.callbacks.append(callback)
        return "token"

    def start(self) -> "asyncio.Task[str]":
        return asyncio.ensure_future(
            portal.wait_for_callback(self.sock, self.port, self.state, self._finish, 30)
        )


async def _settle(task: "asyncio.Task[str]") -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await portal.close_finished_listeners()


@pytest.mark.asyncio
@pytest.mark.parametrize(("suffix", "device_id"), _SHARED_CASES)
async def test_every_shared_case_signs_in_and_hands_over_only_a_good_device_id(suffix, device_id):
    listener = _Listener()
    task = listener.start()
    try:
        status, page = await _get(
            listener.port,
            "/oauth/callback",
            {"login_option": "google", "code": "c", "state": listener.state + suffix},
        )
        assert status == 200 and "Login complete" in page
        assert await task == "token"
        [callback] = listener.callbacks
        assert callback["amplitude_device_id"] == device_id
        # The exchange sees the state it sent, never the suffix.
        assert callback["state"] == listener.state
    finally:
        await _settle(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "returned",
    [
        pytest.param("OTHER." + _ENCODED, id="another-state-with-a-good-suffix"),
        pytest.param("S1xx." + _ENCODED, id="sent-state-plus-a-character"),
        pytest.param("S1." + _ENCODED, id="sent-state-less-a-character"),
        pytest.param("S1x.extra." + _ENCODED, id="sent-state-plus-a-forged-segment"),
    ],
)
async def test_a_mismatched_first_part_is_still_refused(returned):
    """The suffix never loosens the CSRF check: nothing is exchanged, the sign-in waits."""
    listener = _Listener()
    task = listener.start()
    try:
        status, page = await _get(
            listener.port,
            "/oauth/callback",
            {"login_option": "google", "code": "forged", "state": returned},
        )
        assert status == 200 and "replaced by a newer one" in page
        assert listener.callbacks == []
        assert not task.done()
        # Its own tab still finishes it afterwards.
        status, page = await _get(
            listener.port,
            "/oauth/callback",
            {"login_option": "google", "code": "c", "state": f"{listener.state}.{_ENCODED}"},
        )
        assert "Login complete" in page
        assert await task == "token"
        assert [cb["code"] for cb in listener.callbacks] == ["c"]
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_a_suffixed_state_on_a_wrong_path_still_names_the_wrong_address():
    listener = _Listener()
    task = listener.start()
    try:
        status, page = await _get(
            listener.port, "/oauth/callback/", {"state": f"{listener.state}.{_ENCODED}"}
        )
        assert status == 404 and "does not handle" in page
        with pytest.raises(portal.PortalAddressError):
            await task
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_the_listener_writes_no_access_log_line(caplog):
    """The callback query carries the code, the state and the device ID: none is logged."""
    listener = _Listener()
    task = listener.start()
    try:
        with caplog.at_level(logging.DEBUG):
            await _get(
                listener.port,
                "/oauth/callback",
                {"login_option": "google", "code": "code-xyz", "state": f"S1x.{_ENCODED}"},
            )
            assert await task == "token"
        for secret in ("code-xyz", _ENCODED, _DEVICE_ID):
            assert secret not in caplog.text
    finally:
        await _settle(task)


async def _org_listener(listener: "_Listener") -> "asyncio.Task[str]":
    async def _handoff(query):
        return "https://idp.example.test/authorize?state=IDPSTATE", "IDPSTATE"

    return asyncio.ensure_future(
        portal.wait_for_callback(
            listener.sock,
            listener.port,
            listener.state,
            listener._finish,
            30,
            on_idp_handoff=_handoff,
        )
    )


async def _status(port: int, path: str, query: dict[str, str]) -> int:
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    async with aiohttp.ClientSession() as s:
        async with s.get(url, allow_redirects=False) as resp:
            return resp.status


@pytest.mark.asyncio
async def test_after_the_hand_off_a_suffixed_portal_state_replays_or_fails_as_a_plain_one():
    """The replay gets the same 302; a code on the portal state fails the sign-in."""
    listener = _Listener()
    task = await _org_listener(listener)
    leg = {"login_option": "external_idp", "state": listener.state}
    suffixed = {"login_option": "external_idp", "state": f"{listener.state}.{_ENCODED}"}
    try:
        assert await _status(listener.port, "/signin/callback", leg) == 302
        assert await _status(listener.port, "/signin/callback", suffixed) == 302
        assert not task.done()
        await _get(
            listener.port,
            "/oauth/callback",
            {"code": "c", "state": f"{listener.state}.{_ENCODED}"},
        )
        with pytest.raises(portal.PortalAuthError, match="state mismatch"):
            await task
        assert listener.callbacks == []
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_the_organization_sign_in_takes_a_suffixed_portal_leg_and_hands_over_no_id():
    """A suffixed state on the organization portal leg is still accepted.

    The organization URL does not ask for the device ID
    (``test_the_organization_sign_in_url_does_not_ask_for_the_device_id``), but a
    portal that added one anyway must not fail the sign-in. The code arrives on the
    IdP's own state, matched whole, so no device ID is handed over and a suffix on
    the IdP leg is not stripped.
    """
    listener = _Listener()

    async def _handoff(query):
        return "https://idp.example.test/authorize?state=IDPSTATE", "IDPSTATE"

    task = asyncio.ensure_future(
        portal.wait_for_callback(
            listener.sock,
            listener.port,
            listener.state,
            listener._finish,
            30,
            on_idp_handoff=_handoff,
        )
    )
    try:
        url = f"http://127.0.0.1:{listener.port}/signin/callback?" + urllib.parse.urlencode(
            {"login_option": "external_idp", "state": f"{listener.state}.{_ENCODED}"}
        )
        async with aiohttp.ClientSession() as s:
            async with s.get(url, allow_redirects=False) as resp:
                assert resp.status == 302
        # The IdP's state with a suffix is not the IdP's state.
        status, page = await _get(
            listener.port, "/oauth/callback", {"code": "c", "state": f"IDPSTATE.{_ENCODED}"}
        )
        assert "replaced by a newer one" in page
        assert listener.callbacks == []
        status, page = await _get(
            listener.port, "/oauth/callback", {"code": "c", "state": "IDPSTATE"}
        )
        assert await task == "token"
        [callback] = listener.callbacks
        assert callback["amplitude_device_id"] is None
        assert callback["state"] == "IDPSTATE"
    finally:
        await _settle(task)


# ---- through the service ------------------------------------------------------


class _FakeResp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type=None):
        return {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}


class _FakeSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.closed = False

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        self.calls.append(json or {})
        return _FakeResp()

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_a_suffixed_callback_signs_in_through_the_service(tmp_path, monkeypatch):
    """The opt-in and the split ship together: the service's own URL, a suffixed answer."""
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", Transport.LOOPBACK.value)
    monkeypatch.delenv("KIRO_AUTH_INSTALL_SHAPE", raising=False)
    monkeypatch.setattr(portal, "bind_allowed_port", _bind_ephemeral)
    session = _FakeSession()
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await service.begin_loopback("github")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(begin["auth_url"]).query)
    assert q["state_ext"] == ["amp1"]
    state = q["state"][0]
    status, page = await _get(
        begin["port"],
        "/oauth/callback",
        {"login_option": "github", "code": "code-1", "state": f"{state}.{_ENCODED}"},
    )
    assert status == 200 and "Login complete" in page

    async def _terminal():
        result = await service.poll_device(begin["login_id"])
        return result if result["status"] != "pending" else None

    result = await async_wait_until(_terminal, describe=lambda: "login never finished")
    assert result == {"status": "authorized", "provider": "Github"}
    assert [call["code"] for call in session.calls] == ["code-1"]
    # The device ID is never written: the stored credential does not carry it.
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert _DEVICE_ID.encode() not in path.read_bytes(), path
            assert _ENCODED.encode() not in path.read_bytes(), path
    await portal.close_finished_listeners()

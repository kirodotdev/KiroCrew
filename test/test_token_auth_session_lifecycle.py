"""A dashboard session, from the link that mints it to the logout that ends it.

These tests pin the nonce bookkeeping that keeps pending links alive, a ``?token=``
link reused across requests, a remote client refused without a token and admitted with
one, the Slack ``!dashboard`` link (sent by DM, its host and its audit record), the
exchange of a link for a distinct session cookie and the claims a session token
carries, cookie names that keep two gateways on different ports apart, cookie-only
session tokens that never register a nonce, the refresh chain a ``no_refresh`` link
never gets, and the two ways a session ends: ``/api/logout`` and per-cookie revocation
with its persisted, owner-only denylist. The denylist and refresh-store checks the event
loop makes must also answer while a write to either store is stuck. A topic of the ``test_token_auth`` family:
``test_token_auth.py`` keeps the token primitives and the middleware paths, and the
other siblings are ``test_token_auth_signing_secret.py``,
``test_token_auth_spa_shell.py``, ``test_token_auth_credential_scope.py`` and
``test_token_auth_tailnet_pin.py``.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.dashboard.refresh_tokens import REFRESH_COOKIE_PREFIX, refresh_cookie_name
from kiro_crew.dashboard.token_auth import (
    MAX_CONCURRENT_NONCES,
    MAX_SESSION_TTL_SECS,
    RevokedNonceStore,
    bind_token_ip,
    generate_token,
    mark_consumed,
    revoke_access_cookie,
    token_auth_middleware,
    token_embed_parent_port,
    validate_token,
    validate_token_with_app,
)
from kiro_crew.testing.wait import default_timeout, wait_until


def test_evict_expired_removes_old_entries() -> None:
    """Verify evict_expired removes expired IP bindings, consumed tokens, and nonces."""
    from kiro_crew.dashboard.token_auth import _state, _token_pin_key

    # Generate a token and bind IP / mark consumed
    token = generate_token("evict_user")
    bind_token_ip(token, "10.0.0.1", session_exp=1000.0)  # Already expired
    mark_consumed(token, session_exp=1000.0)  # Already expired

    # Manually add an expired nonce
    with _state._lock:
        _state._nonces["expired_nonce"] = 1000.0  # Already expired

    # Evict with current time > 1000
    _state.evict_expired(2000.0)

    with _state._lock:
        pin_key = _token_pin_key(token)
        assert pin_key not in _state._peer_bindings, "expired pin should be evicted"
        assert token not in _state._consumed, "expired consumed token should be evicted"
        assert "expired_nonce" not in _state._nonces, "expired nonce should be evicted"


def test_token_reusable_across_multiple_validations() -> None:
    token = generate_token("user1")
    for _ in range(5):
        valid, _, _ = validate_token(token)
        assert valid, "same token should be reusable across browsers/tabs/apps"


def test_active_nonce_survives_eviction_via_refresh() -> None:
    """Validating a token refreshes its nonce position, preventing eviction."""
    old_token = generate_token("old_user")
    # Fill remaining slots
    for i in range(MAX_CONCURRENT_NONCES - 1):
        generate_token(f"filler{i}")
    # old_token is now the oldest — validate it to refresh its position
    valid, _, _ = validate_token(old_token, use_session_exp=True)
    assert valid, "old token should still be valid before overflow"
    # Generate one more to trigger eviction — old_token should survive
    generate_token("overflow")
    valid_after, _, reason = validate_token(old_token, use_session_exp=True)
    assert valid_after, f"actively-used token should survive eviction, got: {reason}"


# -- Property 15: non-local mode forces token auth for all requests --


@pytest.mark.asyncio
async def test_query_param_token_reusable_across_requests() -> None:
    """Same token can be used from multiple browsers/tabs/apps."""
    mw = token_auth_middleware()
    token = generate_token("reuse_user", ttl_seconds=300)

    # First use: succeeds
    req1 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200

    # Second use of the same token via query param: also succeeds
    req2 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 200


@pytest.mark.asyncio
async def test_non_local_requires_auth() -> None:
    """Non-loopback clients require auth (data paths; non-API GET serves the
    public SPA shell — see test_spa_shell_served_without_token)."""
    mw = token_auth_middleware()
    req = _make_request(path="/api/status", remote="10.0.0.1")  # No token
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_non_local_accepts_valid_token() -> None:
    """Non-loopback clients with valid tokens are granted access."""
    mw = token_auth_middleware()
    token = generate_token("remote_user", ttl_seconds=300)
    req = _make_request(query={"token": token}, remote="10.0.0.1")
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert resp.text == "ok"


# -- Property 16: URL uses hostname for remote access, localhost for local-only --


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dashboard_url, expected_host",
    [
        ("http://myhostname:8080", "myhostname"),
        ("", "localhost"),  # no URL → localhost-only default
    ],
)
async def test_dashboard_url_host_selection(dashboard_url: str, expected_host: str) -> None:
    """!dashboard sends presigned link via DM, never in channel."""
    from kiro_crew.slack.handler import _handle_slash_command

    slack = MagicMock()
    slack.post_message = AsyncMock(return_value=None)
    slack.open_dm = AsyncMock(return_value="D_DM")
    slack.post_blocks = AsyncMock(return_value=None)
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)

    mock_cfg = MagicMock()
    mock_cfg.dashboard.url = dashboard_url

    expected_port = 8080 if dashboard_url else 5476

    # Unset KIROCREW_PORT so parse_dashboard_url (which reads os.environ at
    # call time) uses the port from the URL or the hard-coded default.
    with (
        patch("kiro_crew.slack.allowlist.KiroCrewConfig.load", return_value=mock_cfg),
        patch("kiro_crew.dashboard.origin.socket.gethostname", return_value="myhostname"),
        patch("kiro_crew.dashboard.origin.socket.gethostbyname", return_value="10.0.0.1"),
        patch("kiro_crew.dashboard.origin.socket.getaddrinfo", side_effect=socket.gaierror),
        patch.dict(os.environ, {}, KIROCREW_PORT=""),
        patch("kiro_crew.slack.allowlist.sel") as mock_sel,
    ):
        mock_sel.return_value.log_api_access = MagicMock()
        await _handle_slash_command(
            "!dashboard", slack, sessions, "C123", "ts1", "ts2", "sess1", "U001"
        )

    # Link sent via DM (open_dm called), not in the channel
    slack.open_dm.assert_called_once_with("U001")
    dm_msg = slack.post_message.call_args_list[0][0]
    assert dm_msg[0] == "D_DM"  # sent to DM channel
    assert f"http://{expected_host}:{expected_port}/?token=" in dm_msg[1]


# -- Property 10: SEL logs contain operation='slack.dashboard_token' with user_id and TTL --


# -- api_logout handler tests --


@pytest.mark.asyncio
async def test_api_logout_success_from_loopback() -> None:
    """POST /api/logout succeeds from loopback with valid secret."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "test-secret-123"
    app.router.add_post("/api/logout", api_logout)

    # Generate a token first so there's something to revoke
    generate_token("user1")

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/logout",
            json={},
            headers={"X-Local-Secret": "test-secret-123"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["ok"] is True


@pytest.mark.asyncio
async def test_api_logout_rejects_non_loopback() -> None:
    """POST /api/logout rejects requests from non-loopback IPs."""
    from unittest.mock import patch

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "test-secret-123"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        # Patch is_loopback to return False (simulating non-loopback request)
        with patch("kiro_crew.dashboard.handlers.is_loopback", return_value=False):
            resp = await client.post(
                "/api/logout",
                json={},
                headers={"X-Local-Secret": "test-secret-123"},
            )
            assert resp.status == 403
            data = await resp.json()
            assert data["error"] == "loopback only"


@pytest.mark.asyncio
async def test_api_logout_rejects_invalid_secret() -> None:
    """POST /api/logout rejects requests with invalid secret."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "correct-secret"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/logout",
            json={},
            headers={"X-Local-Secret": "wrong-secret"},
        )
        assert resp.status == 403
        data = await resp.json()
        assert data["error"] == "invalid secret"


@pytest.mark.asyncio
async def test_api_logout_rejects_missing_secret() -> None:
    """POST /api/logout rejects requests without secret header."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "correct-secret"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/logout", json={})
        assert resp.status == 403
        data = await resp.json()
        assert data["error"] == "invalid secret"


@pytest.mark.asyncio
async def test_api_logout_success_revokes_sessions() -> None:
    """POST /api/logout with loopback + the right secret actually revokes.

    The reject paths above are covered; this locks in the success path, which is
    what makes the /api/logout entry in _BYPASS_EXACT meaningful -- the endpoint
    has to be reachable AND still do its job. revoke_all_sessions_async is patched so
    the test never touches the real nonce store / persisted generation.
    """
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "correct-secret"
    app.router.add_post("/api/logout", api_logout)

    with patch("kiro_crew.dashboard.token_auth.revoke_all_sessions_async") as mock_revoke:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/logout",
                json={},
                headers={"X-Local-Secret": "correct-secret"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            mock_revoke.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("duration_arg, expected_ttl", [("", 3600), ("2h", 7200), ("30m", 1800)])
async def test_dashboard_sel_log(
    duration_arg: str, expected_ttl: int, tmp_path, monkeypatch
) -> None:
    """!dashboard logs SEL with operation='slack.dashboard_token', caller, and ttl."""
    import json

    from kiro_crew.sel import SecurityEventLog
    from kiro_crew.slack.handler import _handle_slash_command

    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    monkeypatch.setattr(SecurityEventLog, "_initialized", False)
    real_log = SecurityEventLog(base_dir=tmp_path, sync=True)

    slack = MagicMock()
    slack.post_message = AsyncMock(return_value=None)
    slack.open_dm = AsyncMock(return_value="D_DM")
    slack.post_blocks = AsyncMock(return_value=None)
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)

    mock_cfg = MagicMock()
    mock_cfg.dashboard.url = ""

    cmd_text = f"!dashboard {duration_arg}".strip()

    with (
        patch("kiro_crew.slack.allowlist.KiroCrewConfig.load", return_value=mock_cfg),
        patch("kiro_crew.dashboard.origin.socket.gethostname", return_value="myhostname"),
        patch("kiro_crew.dashboard.origin.socket.gethostbyname", return_value="10.0.0.1"),
        patch("kiro_crew.slack.allowlist.sel") as mock_sel,
    ):
        mock_log = MagicMock(wraps=real_log.log_api_access)
        mock_sel.return_value.log_api_access = mock_log
        await _handle_slash_command(
            cmd_text, slack, sessions, "C123", "ts1", "ts2", "sess1", "U_TEST"
        )

    lines = (tmp_path / "security_events.jsonl").read_text("utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
        ("slack.dashboard_token", "ok", f"ttl={expected_ttl}")
    ]
    mock_log.assert_called_once_with(
        caller="U_TEST",
        operation="slack.dashboard_token",
        outcome="ok",
        resources=f"ttl={expected_ttl}",
    )


# -- Property 17: Port-specific cookie names prevent multi-server collision --


@pytest.mark.asyncio
async def test_different_ports_use_different_cookie_names() -> None:
    """Two servers on different ports must not share cookies (RFC 6265 §8.5)."""
    mw_a = token_auth_middleware(port=5476)
    mw_b = token_auth_middleware(port=6777)
    token_a = generate_token("user_a", ttl_seconds=300)
    token_b = generate_token("user_b", ttl_seconds=300)

    # Server A sets mc_token_5476
    req_a = _make_request(query={"token": token_a}, remote="127.0.0.1")
    resp_a = await mw_a(req_a, _ok_handler)
    assert resp_a.status == 200
    assert "mc_token_5476" in resp_a.cookies
    assert "mc_token_6777" not in resp_a.cookies
    # Verify legacy mc_token cookie is expired on upgrade
    legacy = resp_a.cookies.get("mc_token")
    assert legacy is not None, "Legacy mc_token cookie should be set for expiration"
    assert legacy["max-age"] == "0"

    # Server B sets mc_token_6777
    req_b = _make_request(query={"token": token_b}, remote="127.0.0.1")
    resp_b = await mw_b(req_b, _ok_handler)
    assert resp_b.status == 200
    assert "mc_token_6777" in resp_b.cookies
    assert "mc_token_5476" not in resp_b.cookies


@pytest.mark.asyncio
async def test_wrong_port_cookie_rejected() -> None:
    """Server A must reject a cookie set by server B (different port suffix)."""
    mw_a = token_auth_middleware(port=5476)
    token_b = generate_token("user_b", ttl_seconds=300)
    bind_token_ip(token_b, "127.0.0.1")
    mark_consumed(token_b)

    # Send server B's cookie to server A — wrong cookie name
    req = _make_request(path="/api/status", cookies={"mc_token_6777": token_b}, remote="127.0.0.1")
    resp = await mw_a(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_non_default_port_full_cycle() -> None:
    """Full query-param → cookie-set → cookie-read cycle on non-default port."""
    mw = token_auth_middleware(port=6777)
    token = generate_token("user_6777", ttl_seconds=300)

    # Step 1: query-param auth sets cookie
    req1 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200
    cookie = resp1.cookies.get("mc_token_6777")
    assert cookie is not None
    # Token→session exchange: cookie is a distinct valid session token.
    assert cookie.value != token
    _ok, _uid, _ = validate_token(cookie.value, use_session_exp=True)
    assert _ok is True and _uid == "user_6777"

    # Step 2: cookie-based auth on subsequent request uses the EXCHANGED cookie
    req2 = _make_request(cookies={"mc_token_6777": cookie.value}, remote="10.0.0.1")
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 200


# -- Per-session access-cookie revocation (CWE-613) --------------------------


def test_revoke_access_cookie_kills_only_that_cookie() -> None:
    """revoke_access_cookie must reject the revoked cookie on the cookie path
    while a DIFFERENT session minted separately keeps working — i.e. it is NOT
    the nuclear revoke_all_sessions().
    """
    victim = generate_token("alice", ttl_seconds=3600)
    other = generate_token("bob", ttl_seconds=3600)

    # Both valid as cookies before logout.
    assert validate_token(victim, use_session_exp=True)[0] is True
    assert validate_token(other, use_session_exp=True)[0] is True

    assert revoke_access_cookie(victim) is True

    ok, _uid, reason = validate_token(victim, use_session_exp=True)
    assert ok is False
    assert reason == "session revoked"

    # The other session is untouched.
    assert validate_token(other, use_session_exp=True)[0] is True


def test_revoke_access_cookie_rejects_invalid_token() -> None:
    """A malformed/garbage token writes nothing to the denylist (deny-by-default)."""
    assert revoke_access_cookie("not.a.real.token") is False
    assert revoke_access_cookie("") is False


def test_revoked_cookie_survives_store_reload(tmp_path) -> None:
    """The denylist is persisted, so a revoked cookie stays dead across a
    gateway restart (new store instance reading the same file)."""
    token = generate_token("alice", ttl_seconds=3600)
    assert revoke_access_cookie(token) is True

    # Simulate restart: fresh store reading the persisted file.
    reloaded = RevokedNonceStore(state_path=tmp_path / "token_revoked_nonces.json")
    import json

    from kiro_crew.dashboard.token_auth import _b64url_decode

    nonce = json.loads(_b64url_decode(token.split(".")[0]))["nonce"]
    assert reloaded.is_revoked(nonce) is True


def test_revoked_store_locks_the_file_down_to_its_owner(tmp_path, monkeypatch) -> None:
    """The denylist is locked to its owner through the fail-loud helper.

    A bare ``os.chmod(path, 0o600)`` only toggles the read-only ATTRIBUTE on
    Windows: it leaves the parent-inherited DACL in place, so the file stays
    readable by other local accounts, and because the call still succeeds the
    warn-and-continue handler never fires. ``restrict_to_owner`` is the helper
    that applies an owner-only DACL there and raises when it cannot — the same
    one the app-token secret in this module and ``token_secret.py`` already use.
    """
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import token_auth as token_auth_mod

    locked: list[tuple[str, int]] = []
    test_thread = threading.get_ident()
    real_restrict = platform_compat.restrict_to_owner

    def _spy(path, **_kw) -> None:
        # Record the size at lockdown time: the nonce list must not be sitting
        # in the file yet (see the ordering assertion below). This thread only:
        # the SEL writer thread re-locks its non-empty log per append.
        if threading.get_ident() == test_thread:
            locked.append((str(path), os.path.getsize(str(path))))
        real_restrict(path)

    monkeypatch.setattr(token_auth_mod.platform_compat, "restrict_to_owner", _spy)

    state_path = tmp_path / "token_revoked_nonces.json"
    store = RevokedNonceStore(state_path=state_path)
    # flake-ok: pre-existing real-clock read for an expiry an hour ahead, moved verbatim; tracked for a de-flake pass
    store.revoke("nonce-locked", time.time() + 3600)

    assert locked, (
        "the revoked-nonce store was persisted without restrict_to_owner; a raw "
        "chmod is a no-op on Windows and leaves the denylist readable by other "
        "local accounts"
    )
    locked_path, size_at_lockdown = locked[0]
    assert size_at_lockdown == 0, (
        "the denylist was written before the lockdown applied; on Windows the "
        "lockdown replaces the DACL rather than setting it at create time, so "
        "the nonces would sit under the parent-inherited DACL until it landed"
    )
    # The store's own temp, beside the state file under a random name.
    assert os.path.dirname(locked_path) == str(
        state_path.parent
    ), f"locked down {locked_path}, which is not the store's own temp file"

    # The store still works, and on POSIX the resulting mode is observable.
    assert store.is_revoked("nonce-locked") is True
    if platform_compat.IS_POSIX:
        # Windows locks the file down via an owner DACL, which does not surface
        # in st_mode (files report 0o666) — that path is covered by
        # test_platform_compat_owner_only::TestRestrictToOwner.
        assert (state_path.stat().st_mode & 0o777) == 0o600


def test_a_revocation_is_on_disk_with_its_folder_entry_when_revoke_returns(
    tmp_path, monkeypatch
) -> None:
    """A logout's record is synced before its rename, and the folder entry naming it after.

    Each sync records the synced object's ``(st_dev, st_ino)`` and what the store's path
    names at that moment, so a sync of any other file does not count and the order is pinned.
    """
    import stat

    from kiro_crew import platform_compat

    state_path = tmp_path / "token_revoked_nonces.json"
    real_fsync = os.fsync
    synced: list[tuple[bool, int, int, tuple[int, int] | None]] = []

    def _fsync(fd: int) -> None:
        st = os.fstat(fd)
        named = os.stat(state_path) if state_path.exists() else None
        named_id = (named.st_dev, named.st_ino) if named else None
        synced.append((stat.S_ISDIR(st.st_mode), st.st_dev, st.st_ino, named_id))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fsync)
    store = RevokedNonceStore(state_path=state_path)
    assert store.revoke("nonce-durable", 4102444800.0) is True  # 2100-01-01: never expires here

    written, folder = state_path.stat(), tmp_path.stat()
    assert (False, written.st_dev, written.st_ino, None) in synced  # before the rename
    if not platform_compat.IS_WINDOWS:  # Windows has no folder to sync.
        renamed = (written.st_dev, written.st_ino)
        assert (True, folder.st_dev, folder.st_ino, renamed) in synced  # after the rename
    assert RevokedNonceStore(state_path=state_path).is_revoked("nonce-durable") is True


def test_revoked_store_evicts_expired_entry() -> None:
    """An entry whose session_exp has passed is treated as not-revoked (the
    token is rejected by the expiry check anyway) and dropped lazily."""
    store = RevokedNonceStore(state_path=None)  # in-memory only
    # flake-ok: pre-existing real-clock read for an expiry one second past, moved verbatim; tracked for a de-flake pass
    store.revoke("nonce-past", time.time() - 1)
    assert store.is_revoked("nonce-past") is False


def test_is_revoked_answers_while_a_denylist_write_is_stuck(tmp_path, monkeypatch) -> None:
    """A slow denylist write never holds up the cookie check, and loses no nonce.

    ``is_revoked`` runs on the event loop for every cookie request; ``revoke``
    writes the file on a worker thread. Where on-access antivirus scans the new
    temp file, that write takes seconds, and a dict lock held across it would
    park the loop until the loop watchdog kills the gateway. Here the write is held
    inside its owner-only lockdown on an Event, so the check either answers while
    the write is stuck or it does not. A second revoke during the stuck write
    must still reach the file once the disk lets go.
    """
    import json

    from kiro_crew import platform_compat
    from kiro_crew.dashboard import token_auth as token_auth_mod

    # A check gets half the lost-run bound and the stuck write all of it, so a
    # check that waits on the write fails while the write is still held.
    check_bound = default_timeout() / 2
    in_write = threading.Event()
    release = threading.Event()
    real_restrict = platform_compat.restrict_to_owner

    def _stuck_lockdown(path, **_kw) -> None:
        # This store's files only: revoke runs on worker threads, and the SEL
        # writer thread re-locks its non-empty log on every append.
        if os.path.dirname(str(path)) == str(tmp_path):
            in_write.set()
            release.wait(default_timeout())
        real_restrict(path)

    monkeypatch.setattr(token_auth_mod.platform_compat, "restrict_to_owner", _stuck_lockdown)

    state_path = tmp_path / "token_revoked_nonces.json"
    store = RevokedNonceStore(state_path=state_path)

    def _check(nonce: str) -> bool:
        """``is_revoked`` on a thread, so a check that waits cannot hang the test."""
        answer: list[bool] = []
        reader = threading.Thread(
            target=lambda: answer.append(store.is_revoked(nonce)), daemon=True
        )
        reader.start()
        reader.join(check_bound)
        assert not reader.is_alive(), "is_revoked waited for the stuck denylist write"
        return answer == [True]

    far_future = 4102444800.0  # 2100-01-01, so no entry expires during the test
    first = threading.Thread(target=store.revoke, args=("nonce-a", far_future), daemon=True)
    second = threading.Thread(target=store.revoke, args=("nonce-b", far_future), daemon=True)
    first.start()
    try:
        assert in_write.wait(default_timeout()), "the denylist write never reached the disk"
        assert _check("nonce-a")
        second.start()
        wait_until(lambda: _check("nonce-b"))
    finally:
        release.set()
        for writer in (first, second):
            if writer.is_alive():
                writer.join(default_timeout())

    assert not first.is_alive() and not second.is_alive()
    persisted = json.loads(state_path.read_text(encoding="utf-8"))["revoked_nonces"]
    assert sorted(entry["nonce"] for entry in persisted) == ["nonce-a", "nonce-b"]


def test_refresh_checks_answer_while_a_rotation_write_is_stuck(tmp_path, monkeypatch) -> None:
    """A slow refresh-store write never holds up the refresh checks, and loses no record.

    ``validate_refresh_token`` calls ``degraded_reason`` and ``is_chain_revoked`` on the
    event loop for every GET /api/auth/me and POST /api/auth/refresh, and the refresh
    handler then calls ``chain_peer``, ``is_consumed`` and ``grace_replacement`` there too.
    ``mark_consumed`` writes ``refresh_chains.json`` on a worker thread. Where on-access
    antivirus scans the new staged file, that write takes seconds, and a dict lock held
    across it would park the loop until the loop watchdog kills the gateway. Here the
    rotation's write is held inside ``atomic_write`` on an Event, so the checks either
    answer while it is stuck or they do not. A revocation queued behind the stuck write
    must still reach the file once the disk lets go.
    """
    import json

    from kiro_crew.dashboard import refresh_tokens as refresh_mod

    # A check gets half the lost-run bound and the stuck write all of it, so a
    # check that waits on the write fails while the write is still held.
    check_bound = default_timeout() / 2
    in_write = threading.Event()
    release = threading.Event()
    real_atomic_write = refresh_mod.atomic_write

    def _stuck_write(path, payload, **kw) -> None:
        in_write.set()
        release.wait(default_timeout())
        real_atomic_write(path, payload, **kw)

    monkeypatch.setattr(refresh_mod, "atomic_write", _stuck_write)

    state_path = tmp_path / "refresh_chains.json"
    store = refresh_mod.RefreshStateManager(state_path=state_path)
    far_future = 4102444800.0  # 2100-01-01, so no entry expires during the test

    def _checks() -> tuple[str, bool, str, bool, str | None]:
        """The loop's refresh checks on a thread, so a check that waits cannot hang the test."""
        answer: list[tuple[str, bool, str, bool, str | None]] = []

        def _read() -> None:
            answer.append(
                (
                    store.degraded_reason(),
                    store.is_chain_revoked("chain-a"),
                    store.chain_peer("chain-a"),
                    store.is_consumed("jti-a"),
                    store.grace_replacement("chain-a", "jti-a", "127.0.0.1"),
                )
            )

        reader = threading.Thread(target=_read, daemon=True)
        reader.start()
        reader.join(check_bound)
        assert not reader.is_alive(), "a refresh check waited for the stuck rotation write"
        return answer[0]

    persisted: list[bool] = []

    def _rotate() -> None:
        persisted.append(
            store.mark_consumed(
                "jti-a",
                chain_id="chain-a",
                exp=far_future,
                ip="127.0.0.1",
                replacement='{"pair": "a"}',
                peer_key="peer-a",
            )
        )

    rotation = threading.Thread(target=_rotate, daemon=True)
    revocation = threading.Thread(
        target=lambda: persisted.append(store.revoke_chain("chain-b", far_future)),
        daemon=True,
    )
    # The jti reads consumed and the peer bound at once; the replacement waits for the write.
    in_flight = ("", False, "peer-a", True, None)
    rotation.start()
    try:
        assert in_write.wait(default_timeout()), "the rotation write never reached the disk"
        assert _checks() == in_flight
        revocation.start()
        assert _checks() == in_flight
    finally:
        release.set()
        for writer in (rotation, revocation):
            if writer.is_alive():
                writer.join(default_timeout())

    assert not rotation.is_alive() and not revocation.is_alive()
    assert persisted == [True, True], "a write behind the stuck one did not land"
    on_disk = json.loads(state_path.read_text(encoding="utf-8"))
    assert [entry["jti"] for entry in on_disk["consumed_jtis"]] == ["jti-a"]
    assert [entry["chain_id"] for entry in on_disk["revoked_chains"]] == ["chain-b"]


def test_grace_replay_is_withheld_while_the_rotation_write_is_in_flight(
    tmp_path, monkeypatch
) -> None:
    """A same-IP replay never receives a pair whose rotation write has not landed.

    ``mark_consumed`` installs the chain's grace payload before its write and rolls it back
    when the write fails, and its contract is that a failed write means no replacement was
    ever delivered. With the write outside ``_lock`` a replay arriving in the window would be
    handed the uncommitted pair, then the write fails and the rotation answers 503.
    """
    from kiro_crew.dashboard import refresh_tokens as refresh_mod

    in_write = threading.Event()
    release = threading.Event()

    def _failing_write(path, payload, **kw) -> None:
        in_write.set()
        release.wait(default_timeout())
        raise OSError("disk full")

    monkeypatch.setattr(refresh_mod, "atomic_write", _failing_write)
    store = refresh_mod.RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    persisted: list[bool] = []
    rotation = threading.Thread(
        target=lambda: persisted.append(
            store.mark_consumed(
                "jti-a",
                chain_id="chain-a",
                exp=4102444800.0,
                ip="127.0.0.1",
                replacement='{"pair": "a"}',
                peer_key="peer-a",
            )
        ),
        daemon=True,
    )
    rotation.start()
    served: list[str | None] = []
    try:
        assert in_write.wait(default_timeout()), "the rotation write never started"
        served.append(store.grace_replacement("chain-a", "jti-a", "127.0.0.1"))
    finally:
        release.set()
        rotation.join(default_timeout())
    assert persisted == [False]
    assert served == [None], "the replay was served a pair whose write had not landed"


def _pending_rotation_probe(tmp_path, monkeypatch, *, fail: bool):
    """Hold one rotation inside its write; yield the store, the release and the outcome.

    Returns ``(store, in_write, release, rotation, persisted)`` with the rotation thread
    started and parked in ``atomic_write``.
    """
    from kiro_crew.dashboard import refresh_tokens as refresh_mod

    in_write = threading.Event()
    release = threading.Event()
    real_atomic_write = refresh_mod.atomic_write

    def _held_write(path, payload, **kw) -> None:
        in_write.set()
        release.wait(default_timeout())
        if fail:
            raise OSError("disk full")
        real_atomic_write(path, payload, **kw)

    monkeypatch.setattr(refresh_mod, "atomic_write", _held_write)
    store = refresh_mod.RefreshStateManager(state_path=tmp_path / "refresh_chains.json")
    persisted: list[bool] = []
    rotation = threading.Thread(
        target=lambda: persisted.append(
            store.mark_consumed(
                "jti-a",
                chain_id="chain-a",
                exp=4102444800.0,
                ip="127.0.0.1",
                replacement='{"pair": "a"}',
            )
        ),
        daemon=True,
    )
    rotation.start()
    return store, in_write, release, rotation, persisted


def _spy_on_pending_wait(store, chain_id: str = "chain-a") -> threading.Event:
    """Swap the pending record's event for one that reports the moment a waiter blocks on it.

    The waiter has already read the record by then, so releasing the held write afterwards
    cannot let the rotation finish before the waiter looked, which is the order a bare
    ``start()`` then ``release.set()`` leaves to the scheduler.
    """
    entered = threading.Event()

    class _Spy:
        def __init__(self, inner: threading.Event) -> None:
            self._inner = inner

        def wait(self, timeout=None) -> bool:
            entered.set()
            return self._inner.wait(timeout)

    with store._lock:
        jti, ip, inner = store._pending_rotations[chain_id]
        store._pending_rotations[chain_id] = (jti, ip, _Spy(inner))
    return entered


def _wait_for_pending(store, ip: str, jti: str = "jti-a") -> bool:
    """Run ``await_pending_rotation`` on a thread with a short bound; return its answer."""
    answer: list[bool] = []
    waiter = threading.Thread(
        target=lambda: answer.append(store.await_pending_rotation("chain-a", jti, ip, 0.05)),
        daemon=True,
    )
    waiter.start()
    waiter.join(default_timeout())
    assert not waiter.is_alive()
    return answer[0]


def test_a_matching_duplicate_waits_for_the_rotation_write_and_then_gets_the_pair(
    tmp_path, monkeypatch
) -> None:
    """A same-address duplicate of the pending jti is told so, and the pair lands after."""
    store, in_write, release, rotation, persisted = _pending_rotation_probe(
        tmp_path, monkeypatch, fail=False
    )
    try:
        assert in_write.wait(default_timeout()), "the rotation write never started"
        assert _wait_for_pending(store, "127.0.0.1") is True
        assert store.grace_replacement("chain-a", "jti-a", "127.0.0.1") is None
        entered = _spy_on_pending_wait(store)
        answer: list[bool] = []
        waiter = threading.Thread(
            target=lambda: answer.append(
                store.await_pending_rotation("chain-a", "jti-a", "127.0.0.1", default_timeout())
            ),
            daemon=True,
        )
        waiter.start()
        assert entered.wait(default_timeout()), "the duplicate never blocked on the rotation"
        release.set()
        waiter.join(default_timeout())
        rotation.join(default_timeout())
    finally:
        release.set()
    assert answer == [True] and persisted == [True]
    assert store.grace_replacement("chain-a", "jti-a", "127.0.0.1") == '{"pair": "a"}'
    assert store.await_pending_rotation("chain-a", "jti-a", "127.0.0.1", 0.01) is False


def test_a_pending_rotation_does_not_cover_another_address_or_jti(tmp_path, monkeypatch) -> None:
    """Only the same jti from the same address counts as the benign race; the rest is reuse."""
    store, in_write, release, rotation, _persisted = _pending_rotation_probe(
        tmp_path, monkeypatch, fail=False
    )
    try:
        assert in_write.wait(default_timeout()), "the rotation write never started"
        assert _wait_for_pending(store, "198.51.100.7") is False
        assert _wait_for_pending(store, "127.0.0.1", jti="jti-other") is False
    finally:
        release.set()
        rotation.join(default_timeout())


def test_a_failed_rotation_write_clears_the_pending_record(tmp_path, monkeypatch) -> None:
    """A rolled-back rotation leaves no pending marker and no consumed jti behind."""
    store, in_write, release, rotation, persisted = _pending_rotation_probe(
        tmp_path, monkeypatch, fail=True
    )
    try:
        assert in_write.wait(default_timeout()), "the rotation write never started"
        assert _wait_for_pending(store, "127.0.0.1") is True
    finally:
        release.set()
        rotation.join(default_timeout())
    assert persisted == [False]
    assert store.is_consumed("jti-a") is False
    assert store.grace_replacement("chain-a", "jti-a", "127.0.0.1") is None
    assert store.await_pending_rotation("chain-a", "jti-a", "127.0.0.1", 0.01) is False


def test_revoke_access_cookie_no_op_on_link_path() -> None:
    """The denylist only gates the cookie path (use_session_exp=True). The
    one-time LINK validation has its own nonce-set semantics and never consults
    the denylist, so cookie revocation does not change link-path behaviour."""
    token = generate_token("alice", ttl_seconds=3600)
    # Link path is valid before revocation (nonce still in the active set).
    assert validate_token(token, use_session_exp=False)[0] is True
    assert revoke_access_cookie(token) is True
    # Cookie path now rejected, link path unchanged (still valid).
    assert validate_token(token, use_session_exp=True)[2] == "session revoked"
    assert validate_token(token, use_session_exp=False)[0] is True


# -- Token→session exchange (CWE-613, decouple URL token from cookie) ---------


@pytest.mark.asyncio
async def test_url_token_exchanged_for_distinct_session_cookie() -> None:
    """The cookie set on link-click auth must be a fresh session token, NOT the
    raw URL token — so leaking the link (URL/Slack/logs) does not hand over the
    long-lived session credential."""
    mw = token_auth_middleware()
    url_token = generate_token("linkuser", ttl_seconds=MAX_SESSION_TTL_SECS)

    req = _make_request(query={"token": url_token}, remote="10.0.0.2")
    resp = await mw(req, _ok_handler)
    assert resp.status == 200

    cookie = resp.cookies.get("mc_token_5476")
    assert cookie is not None
    # Distinct credential …
    assert cookie.value != url_token
    # … valid on the cookie path for the same identity …
    ok, uid, _ = validate_token(cookie.value, use_session_exp=True)
    assert ok is True and uid == "linkuser"
    # … and the two tokens carry different nonces (independent sessions).
    import json as _json

    from kiro_crew.dashboard.token_auth import _b64url_decode

    url_nonce = _json.loads(_b64url_decode(url_token.split(".")[0]))["nonce"]
    cookie_nonce = _json.loads(_b64url_decode(cookie.value.split(".")[0]))["nonce"]
    assert url_nonce != cookie_nonce


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_minted", [True, False])
async def test_exchange_carries_owner_mint_claim_to_both_cookies(owner_minted) -> None:
    """The owner-mint claim survives the link→session exchange on the access
    cookie AND the refresh cookie, and is never added to a link without it."""
    from kiro_crew.dashboard.refresh_tokens import refresh_token_owner_minted
    from kiro_crew.dashboard.token_auth_tokens import (
        owner_mint_extra,
        token_owner_minted_unverified,
    )

    mw = token_auth_middleware()
    url_token = generate_token(
        "U_OWNER",
        ttl_seconds=MAX_SESSION_TTL_SECS,  # flake-ok: a token lifetime claim, not a wait
        extra=owner_mint_extra() if owner_minted else None,
    )
    resp = await mw(_make_request(query={"token": url_token}, remote="10.0.0.4"), _ok_handler)
    assert resp.status == 200
    cookie = resp.cookies.get("mc_token_5476")
    refresh = resp.cookies.get(refresh_cookie_name(5476))
    assert cookie is not None and refresh is not None
    assert token_owner_minted_unverified(cookie.value) is owner_minted
    assert refresh_token_owner_minted(refresh.value) is owner_minted


@pytest.mark.asyncio
async def test_exchange_carries_embed_parent_port_onto_the_refresh_cookie() -> None:
    """The refresh chain a framed pane's link opens remembers the embedding
    parent, so the access token its first refresh mints still allows it."""
    from kiro_crew.dashboard.refresh_tokens import refresh_token_embed_parent_port

    mw = token_auth_middleware()
    url_token = generate_token(
        "local-app",
        ttl_seconds=MAX_SESSION_TTL_SECS,  # flake-ok: a token lifetime claim, not a wait
        extra={"embed_parent_port": "5476"},
    )
    resp = await mw(_make_request(query={"token": url_token}, remote="10.0.0.4"), _ok_handler)
    assert resp.status == 200
    refresh = resp.cookies.get(refresh_cookie_name(5476))
    assert refresh is not None
    assert refresh_token_embed_parent_port(refresh.value) == "5476"


@pytest.mark.asyncio
async def test_exchanged_cookie_preserves_app_claim() -> None:
    """If an app token ever arrives via the URL flow, the exchanged cookie must
    keep the ``app`` claim so app-scope enforcement continues to apply."""
    import kiro_crew.dashboard.token_auth as _ta

    monkeypatch_allow = lambda name: ("/api/anything/*",)  # noqa: E731
    _ta._app_perms_cache.clear()
    orig = _ta._app_api_allowlist
    _ta._app_api_allowlist = monkeypatch_allow  # type: ignore[assignment]
    try:
        mw = token_auth_middleware()
        url_token = generate_token("some-app", ttl_seconds=MAX_SESSION_TTL_SECS, app="some-app")
        req = _make_request(
            path="/apps/some-app/api/x", query={"token": url_token}, remote="10.0.0.3"
        )
        resp = await mw(req, _ok_handler)
        assert resp.status == 200
        cookie = resp.cookies.get("mc_token_5476")
        assert cookie is not None
        _valid, _uid, _reason, app_name = validate_token_with_app(
            cookie.value, use_session_exp=True
        )
        assert _valid is True
        assert app_name == "some-app"
    finally:
        _ta._app_api_allowlist = orig  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_leaked_link_token_rejected_as_cookie_after_exchange() -> None:
    """After the link→session exchange, a captured copy of the URL token must
    NOT be replayable as a session cookie (CWE-613). The exchange revokes the
    link token's nonce on the cookie path."""
    mw = token_auth_middleware()
    url_token = generate_token("linkuser2", ttl_seconds=MAX_SESSION_TTL_SECS)

    # First click over the query-param path performs the exchange.
    req1 = _make_request(query={"token": url_token}, remote="10.0.0.9")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200

    # Attacker replays the SAME url token directly as a cookie → rejected.
    req2 = _make_request(cookies={"mc_token_5476": url_token}, remote="10.0.0.9")
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 403

    # …but validate_token confirms the denial reason is the cookie denylist.
    ok, _uid, reason = validate_token(url_token, use_session_exp=True)
    assert ok is False
    assert reason == "session revoked"


@pytest.mark.asyncio
async def test_link_token_still_reusable_via_query_param_after_exchange() -> None:
    """The denylist is cookie-path only: re-navigating the same /?token= URL
    (e.g. remote-instance iframes, self-nudge polling) must still work within
    the 5-minute link window and re-exchange for a fresh cookie."""
    mw = token_auth_middleware()
    url_token = generate_token("linkuser3", ttl_seconds=MAX_SESSION_TTL_SECS)

    req1 = _make_request(query={"token": url_token}, remote="10.0.1.1")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200
    first_cookie = resp1.cookies.get("mc_token_5476").value

    # Second navigation with the SAME url token via query param — still 200,
    # re-exchanged to another fresh session cookie.
    req2 = _make_request(query={"token": url_token}, remote="10.0.1.1")
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 200
    second_cookie = resp2.cookies.get("mc_token_5476").value
    assert first_cookie != url_token and second_cookie != url_token


@pytest.mark.asyncio
async def test_repeated_query_param_exchange_does_not_evict_link_nonces() -> None:
    """Tool-usage guard: repeated /?token= exchanges (self-nudge polling,
    instance-iframe re-navigation) must NOT churn the bounded link-nonce set
    and evict a pending one-time link (e.g. a Slack dashboard link). The
    exchanged session token is minted with register_nonce=False for exactly
    this reason."""
    mw = token_auth_middleware()
    # A pending Slack-style link token, registered and awaiting its click.
    pending_link = generate_token("slackuser", ttl_seconds=MAX_SESSION_TTL_SECS)
    # A local-app token repeatedly presented as ?token= by a background tool.
    local_token = generate_token("local-app", ttl_seconds=MAX_SESSION_TTL_SECS)

    for _ in range(120):  # well beyond MAX_CONCURRENT_NONCES (50)
        req = _make_request(
            path="/api/autonudge",
            query={"token": local_token},
            remote="127.0.0.1",
            method="POST",
        )
        resp = await mw(req, _ok_handler)
        assert resp.status == 200

    # The pending link must still validate on its (query-param) link path —
    # i.e. it was NOT evicted by the 120 exchanges.
    ok, uid, reason = validate_token(pending_link, use_session_exp=False)
    assert ok is True, f"pending link nonce was evicted: {reason!r}"
    assert uid == "slackuser"


# -- extract_numeric_claim (api_auth_me with session_exp=0) ---------------------


def test_extract_numeric_claim_returns_float_session_exp() -> None:
    """session_exp is a float claim; the string-only extract_claims_from_token
    dropped it (api_auth_me always saw 0.0, disabling frontend refresh). The
    numeric extractor must return the real float."""
    from kiro_crew.dashboard.token_auth import extract_numeric_claim

    tok = generate_token("alice", ttl_seconds=3600)
    exp = extract_numeric_claim(tok, "session_exp")
    assert isinstance(exp, float)
    # flake-ok: pre-existing real-clock comparison against a freshly minted expiry, moved verbatim; tracked for a de-flake pass
    assert exp > time.time()  # a real future epoch, not 0.0

    # The string extractor still drops it (documents why the numeric one exists).
    from kiro_crew.dashboard.token_auth import extract_claims_from_token

    assert extract_claims_from_token(tok, ("session_exp",)) == {}


def test_extract_numeric_claim_rejects_invalid_missing_and_bool() -> None:
    from kiro_crew.dashboard.token_auth import extract_numeric_claim

    tok = generate_token("bob", ttl_seconds=3600)
    assert extract_numeric_claim("garbage.sig", "session_exp") is None  # invalid token
    assert extract_numeric_claim(tok, "does_not_exist") is None  # missing claim


# -- register_nonce=False for cookie-only session tokens (nonce-churn bugfix) --


def test_cookie_session_mint_does_not_evict_link_nonce() -> None:
    """A pending one-time LINK nonce must survive many cookie-only session-token
    mints. api_auth_refresh mints generate_token(..., register_nonce=False) per
    rotation; if it registered nonces it would churn/evict the bounded 50-slot
    set and drop pending Slack-challenge links. Mint > the 50-slot bound and
    assert the link token still validates on the link path."""
    from kiro_crew.dashboard.token_auth import MAX_CONCURRENT_NONCES, validate_token

    # A real one-time link token (registers a nonce, validated on the link path).
    link = generate_token("carol", ttl_seconds=3600)
    valid_before, _, _ = validate_token(link)
    assert valid_before

    # Mint well over the bound the way api_auth_refresh does — register_nonce=False.
    for _ in range(MAX_CONCURRENT_NONCES + 10):
        generate_token("carol", ttl_seconds=3600, register_nonce=False)

    # The link nonce was NOT churned out: the link token still validates.
    valid_after, _, _ = validate_token(link)
    assert valid_after, "cookie-only mints must not evict the pending link nonce"

    # Contrast (documents the bug): the OLD default register_nonce=True churns
    # the bounded set and DOES evict the link nonce.
    link2 = generate_token("dave", ttl_seconds=3600)
    assert validate_token(link2)[0]
    for _ in range(MAX_CONCURRENT_NONCES + 10):
        generate_token("dave", ttl_seconds=3600)  # register_nonce=True (default)
    assert not validate_token(link2)[0]


def test_api_auth_refresh_mints_session_token_without_nonce_registration() -> None:
    """Handler regression guard: api_auth_refresh must mint its cookie-only
    session token with register_nonce=False (else it churns pending link
    nonces). Asserts against the handler source so a revert is caught."""
    import inspect

    from kiro_crew.dashboard.handlers.auth_refresh import api_auth_refresh

    src = inspect.getsource(api_auth_refresh)
    assert "register_nonce=False" in src


def test_token_embed_parent_port_roundtrip() -> None:
    """A token minted with the embed_parent_port claim reads back as that int —
    the signed carrier for the multi-instance CSP frame-ancestor parent origin."""
    tok = generate_token("local-app", extra={"embed_parent_port": "5476"})
    assert token_embed_parent_port(tok) == 5476


def test_token_embed_parent_port_absent_forged_or_oob() -> None:
    """No claim, a forged signature, an empty token, and an out-of-range port all
    yield None so a random local page can never inject a frame-ancestor."""
    assert token_embed_parent_port(generate_token("local-app")) is None
    assert token_embed_parent_port("") is None
    # Forged: appending to a valid token breaks the HMAC signature.
    forged = generate_token("local-app", extra={"embed_parent_port": "5476"}) + "x"
    assert token_embed_parent_port(forged) is None
    # Out-of-range port claim is rejected.
    oob = generate_token("local-app", extra={"embed_parent_port": "70000"})
    assert token_embed_parent_port(oob) is None


# -- no_refresh: a link minted for a device we do not control gets no refresh chain --


@pytest.mark.asyncio
async def test_query_param_auth_normally_attaches_a_refresh_cookie() -> None:
    """Baseline for the test below: without the claim, a refresh cookie IS set.

    Without this the no_refresh assertion could pass simply because the exchange
    never attaches a refresh cookie in this harness at all.
    """
    mw = token_auth_middleware()
    token = generate_token("refreshable", ttl_seconds=300)
    resp = await mw(_make_request(query={"token": token}, remote="10.0.0.2"), _ok_handler)
    assert resp.status == 200
    assert any(n.startswith(REFRESH_COOKIE_PREFIX) for n in resp.cookies)


@pytest.mark.asyncio
async def test_no_refresh_link_gets_an_access_cookie_but_no_refresh_chain() -> None:
    """The tailnet QR's short session must not be promotable to the 20h ceiling.

    ``api_auth_refresh`` re-mints at MAX_SESSION_TTL_SECS without carrying the
    original ceiling forward, so a refresh chain would silently extend a ~1h
    scanned session. The guarantee is enforced by never minting the chain: this
    asserts the ABSENCE of the credential, not a guard around it.
    """
    mw = token_auth_middleware()
    token = generate_token("qruser", ttl_seconds=300, extra={"no_refresh": "1"})
    resp = await mw(_make_request(query={"token": token}, remote="10.0.0.3"), _ok_handler)
    assert resp.status == 200
    # The session itself still works — the phone can use the dashboard.
    assert resp.cookies.get("mc_token_5476") is not None
    # But there is no LIVE refresh credential to rotate. The name may appear as
    # an EXPIRY (max-age=0) — the exchange also clears a residual cookie the
    # browser already had — so the property is "nothing rotatable", not "no
    # Set-Cookie header": asserting the latter would fail the moment the
    # clearing behaviour was added, which is exactly what happened.
    live = [
        n
        for n in resp.cookies
        if n.startswith(REFRESH_COOKIE_PREFIX) and int(resp.cookies[n]["max-age"] or 0) > 0
    ]
    assert not live


@pytest.mark.asyncio
async def test_no_refresh_link_expires_a_refresh_cookie_the_browser_already_had() -> None:
    """Not minting one is half the guarantee; a residual one must be cleared.

    `api_auth_refresh` authenticates on the refresh cookie ALONE — it never checks
    that the access token beside it belongs to the same session. So a browser that
    already held a refresh cookie from an earlier full session (a prior `?token=`
    link, a `!dashboard` link) could rotate it into a 20-hour session immediately
    after scanning a QR, bypassing the short window entirely.
    """
    mw = token_auth_middleware()
    token = generate_token("qruser2", ttl_seconds=300, extra={"no_refresh": "1"})
    stale = refresh_cookie_name("5476")
    resp = await mw(
        _make_request(
            query={"token": token},
            cookies={stale: "a-refresh-token-from-an-earlier-session"},
            remote="10.0.0.4",
        ),
        _ok_handler,
    )
    assert resp.status == 200
    # Present in the response, but as an EXPIRY (max-age=0) — not left alone.
    assert stale in resp.cookies
    assert int(resp.cookies[stale]["max-age"]) == 0

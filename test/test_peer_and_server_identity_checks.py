"""Two identity checks that must not fall open when the evidence is partial.

* The peer ancestry walk (``peer_resolve.resolve_peer_tenancy``) carries the
  ``unverifiable`` flag even when an ANCESTOR answers, and the dashboard's
  unix-peer check (``dashboard.token_auth_callers._verify_unix_peer``) then asks
  for the declared session's token instead of admitting it as a 1:1 runtime.
* The gateway client (``mcp_gateway.transport.connect``) reads the listener's
  uid on POSIX before the caller writes, so a socket another account bound at a
  configured ``socket_path`` is refused.
"""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

import kiro_crew.dashboard.token_auth as ta
from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import socketsec, transport
from kiro_crew.mcp_gateway.socketsec import PeerCredResult
from kiro_crew.peer_resolve import PeerTenancy, resolve_peer_tenancy

_posix_only = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="AF_UNIX transport is POSIX-only"
)
# The client reads the listener's uid only where its credential layout is known.
_uid_readable = pytest.mark.skipif(
    not (platform_compat.IS_LINUX or platform_compat.IS_MACOS)
    or not socketsec.PEER_IDENTITY_SUPPORTED,
    reason="needs a known peer-credential layout to read the uid",
)

CHILD_PID = 100
PARENT_PID = 50
CHILD_KEY = "dashboard:chat-2-child"
PARENT_KEY = "dashboard:chat-1-parent"
SECRET = "test-internal-secret"
INTERNAL = frozenset({"/api/spawn"})


def _ppid(pid: int) -> int:
    return {CHILD_PID: PARENT_PID, PARENT_PID: 1}.get(pid, 0)


def _signed_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, child_sig_ok: bool) -> None:
    """A child runtime pid under a parent runtime pid, each with its own mapping."""
    from kiro_crew import session_pid_sig as sps

    key = b"K" * 32
    monkeypatch.setattr(sps, "_load_hmac_key", lambda: key)
    (tmp_path / f"session_pid_{PARENT_PID}.txt").write_text(PARENT_KEY, encoding="utf-8")
    (tmp_path / f"session_pid_{PARENT_PID}.sig").write_text(
        sps._compute_sig(key, PARENT_PID, PARENT_KEY), encoding="utf-8"
    )
    (tmp_path / f"session_pid_{CHILD_PID}.txt").write_text(CHILD_KEY, encoding="utf-8")
    child_sig = sps._compute_sig(key, CHILD_PID, CHILD_KEY) if child_sig_ok else "0" * 64
    (tmp_path / f"session_pid_{CHILD_PID}.sig").write_text(child_sig, encoding="utf-8")


def test_walk_keeps_unverifiable_when_an_ancestor_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child's mapping fails its MAC (the republication window), so the walk
    climbs to the parent's valid mapping. The answer names the parent, and the
    flag that a closer record would not verify must come with it."""
    _signed_tree(tmp_path, monkeypatch, child_sig_ok=False)
    tenancy = resolve_peer_tenancy(
        CHILD_PID, config_dir_fn=lambda: tmp_path, ppid_fn=_ppid, signed_only=True
    )
    assert tenancy.session_key == PARENT_KEY
    assert tenancy.chain == [CHILD_PID, PARENT_PID]
    assert tenancy.unverifiable is True


def test_walk_stays_verified_when_the_closer_mapping_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a child mapping that verifies answers for itself, flag clear."""
    _signed_tree(tmp_path, monkeypatch, child_sig_ok=True)
    tenancy = resolve_peer_tenancy(
        CHILD_PID, config_dir_fn=lambda: tmp_path, ppid_fn=_ppid, signed_only=True
    )
    assert tenancy.session_key == CHILD_KEY
    assert tenancy.unverifiable is False


class _FakeUnixSock:
    family = getattr(socket, "AF_UNIX", None)


def _request(headers: dict) -> tuple[MagicMock, dict]:
    req = MagicMock(spec=web.Request)
    req.path = "/api/spawn"
    req.query = {}
    req.cookies = {}
    req.remote = ""
    req.headers = headers
    req.method = "POST"
    store: dict = {}
    req.__setitem__.side_effect = store.__setitem__
    req.__getitem__.side_effect = store.__getitem__
    req.transport = MagicMock()
    req.transport.get_extra_info = lambda name: _FakeUnixSock() if name == "socket" else None
    return req, store


async def _ok(request: web.Request) -> web.Response:
    return web.Response(text="ok")


def _wire(monkeypatch: pytest.MonkeyPatch, *, unverifiable: bool, attests: str = "") -> list:
    """Peer pid resolves to the PARENT's 1:1 mapping, with or without the flag."""
    calls: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw: Any) -> None:
            calls.append(kw)

    tenancy = PeerTenancy(
        session_key=PARENT_KEY,
        tenant_count=1,
        chain=[CHILD_PID, PARENT_PID],
        unverifiable=unverifiable,
    )
    monkeypatch.setattr(ta, "_sel_fn", lambda: _Sel())
    monkeypatch.setattr(ta, "check_peer_is_self", lambda sock: PeerCredResult.MATCH)
    monkeypatch.setattr(ta, "get_peer_pid", lambda sock: CHILD_PID)
    monkeypatch.setattr(ta, "resolve_peer_tenancy", lambda pid, **kw: tenancy)
    monkeypatch.setattr(ta, "verify_session_token", lambda token: attests if token else "")
    monkeypatch.setattr(ta, "_bound_session_keys_on_chain", lambda chain: frozenset())
    return calls


@_posix_only
@pytest.mark.asyncio
async def test_ancestor_key_past_an_unverifiable_mapping_needs_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller in the child's tree declares the parent's key with no token. The
    parent's 1:1 mapping admits that key, but the child's record did not verify,
    so the 1:1 answer does not say who is speaking: refused."""
    calls = _wire(monkeypatch, unverifiable=True)
    mw = ta.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    req, store = _request({"X-Internal-Secret": SECRET, "X-Session-Key": PARENT_KEY})
    resp = await mw(req, _ok)
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "peer_session_unattested"
    assert "peer_verified" not in store
    denied = [c for c in calls if c.get("outcome") == "denied"]
    assert denied and "unverifiable" in denied[0]["error"]


@_posix_only
@pytest.mark.asyncio
async def test_ancestor_key_past_an_unverifiable_mapping_admits_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parent itself holds a token naming its key, so it is not taken down
    while a child's record is mid-republication."""
    _wire(monkeypatch, unverifiable=True, attests=PARENT_KEY)
    mw = ta.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    req, store = _request(
        {"X-Internal-Secret": SECRET, "X-Session-Key": PARENT_KEY, "X-Session-Token": "t"}
    )
    resp = await mw(req, _ok)
    assert resp.status == 200
    assert store.get("peer_verified") is True


@_posix_only
@pytest.mark.asyncio
async def test_clean_one_to_one_answer_still_needs_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: with no unverifiable record on the walk, the 1:1 arm is unchanged."""
    _wire(monkeypatch, unverifiable=False)
    mw = ta.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    req, store = _request({"X-Internal-Secret": SECRET, "X-Session-Key": PARENT_KEY})
    resp = await mw(req, _ok)
    assert resp.status == 200
    assert store.get("peer_verified") is True


# --- gateway client: the listener's uid ---------------------------------------


@pytest.fixture
def sock_path() -> Any:
    # Short base: an AF_UNIX sun_path is capped at 104 bytes on macOS.
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX + "srv-", dir=short_tmp_base()) as d:
        yield Path(d) / "gw.sock"


async def _connect_to_listener(sock: Path) -> tuple[list[bytes], Exception | None]:
    """Bind a real listener at *sock*, connect through ``transport.connect``,
    write one frame if allowed, and return what the listener read."""
    received: list[bytes] = []
    got = asyncio.Event()

    async def on_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            received.append(await asyncio.wait_for(reader.read(256), timeout=60))
        except asyncio.TimeoutError:
            pass
        finally:
            got.set()
            writer.close()

    server = await asyncio.start_unix_server(on_conn, path=str(sock))
    error: Exception | None = None
    try:
        try:
            _r, w = await transport.connect(sock)
        except ConnectionRefusedError as exc:
            error = exc
        else:
            w.write(b'{"type":"register"}\n')
            await w.drain()
            w.close()
        await asyncio.wait_for(got.wait(), timeout=60)
    finally:
        server.close()
        await server.wait_closed()
    return [r for r in received if r], error


@_posix_only
@_uid_readable
@pytest.mark.asyncio
async def test_connect_refuses_a_listener_of_another_uid(
    monkeypatch: pytest.MonkeyPatch, sock_path: Path
) -> None:
    """The listener's uid is read from the kernel and does not match ours, so no
    frame reaches it. ``os.getuid`` is moved instead of the credential read, so
    the real ``SO_PEERCRED`` / ``LOCAL_PEERCRED`` path runs."""
    real_uid = socketsec.os.getuid()
    monkeypatch.setattr(socketsec.os, "getuid", lambda: real_uid + 1)
    received, error = await _connect_to_listener(sock_path)
    assert isinstance(error, ConnectionRefusedError)
    assert "server principal not confirmed (mismatch)" in str(error)
    assert received == []


@_posix_only
@_uid_readable
@pytest.mark.asyncio
async def test_connect_admits_our_own_listener(sock_path: Path) -> None:
    """Control: the same real round trip with our own uid connects and writes."""
    received, error = await _connect_to_listener(sock_path)
    assert error is None
    assert received == [b'{"type":"register"}\n']


@_posix_only
@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.asyncio
async def test_connect_refuses_an_unreadable_server(
    monkeypatch: pytest.MonkeyPatch, sock_path: Path, supported: bool
) -> None:
    """A lookup that failed is not a match, on any platform: the register and
    claim frames leave before any reply, so nothing later protects them. Where
    no peer-credential call exists, sessions keep per-session servers."""
    monkeypatch.setattr(socketsec, "PEER_IDENTITY_SUPPORTED", supported)
    monkeypatch.setattr(socketsec, "check_server_is_self", lambda _w: PeerCredResult.UNVERIFIABLE)
    received, error = await _connect_to_listener(sock_path)
    assert isinstance(error, ConnectionRefusedError)
    assert "(unverifiable)" in str(error)
    assert received == []


def test_server_check_reads_no_uid_without_a_known_credential_layout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A POSIX system other than Linux or macOS may define SO_PEERCRED with
    another field order (OpenBSD puts the gid second), so its answer is not
    decoded as a uid at all."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)

    def _never(_obj: object) -> PeerCredResult:
        raise AssertionError("the Linux decoder must not run here")

    monkeypatch.setattr(socketsec, "check_peer_is_self", _never)
    assert socketsec.check_server_is_self(object()) is PeerCredResult.UNVERIFIABLE


@pytest.mark.parametrize(("principal", "outcome"), [(True, "refused_principal"), (False, "absent")])
@pytest.mark.asyncio
async def test_daemon_probe_tells_a_refused_listener_from_no_listener(
    monkeypatch: pytest.MonkeyPatch, principal: bool, outcome: str
) -> None:
    """Doctor, the debug view and recycle read this probe. A listener the client
    refused is not "daemon not running", on any platform."""
    from kiro_crew.mcp_gateway import daemon_control

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)

    async def _connect(*_a: Any, **_k: Any) -> Any:
        if principal:
            raise transport.ServerPrincipalRefused("not ours")
        raise ConnectionRefusedError("no listener")

    monkeypatch.setattr(daemon_control.transport, "connect", _connect)
    assert (await daemon_control._ping_async(Path("gw.sock")))[0] == outcome
    assert (await daemon_control._recycle_async(Path("gw.sock"), "srv")).outcome == outcome

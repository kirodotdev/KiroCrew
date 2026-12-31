"""Behavioural coverage for ``mcp_gateway.gatewayd``'s connection handler.

The existing gatewayd suites cover the supporting machinery (sweepers, codec,
audit emitters) and the happy-path register/claim/recaller flows over a real
socket. What stays untested is the decision tree inside
:func:`gatewayd._handle_connection`: the control-frame short-circuits, the
peer-identity degradation paths, the bridge-frame hygiene checks, every
backend-acquire rejection arm (ensure_backend pre-flight vs the legacy lazy
path -- they differ in whether the reply is tagged fallback-eligible), the
transparent-respawn arms, and the disconnect-time cancel/recycle block.

Everything is driven with in-memory doubles: the reader is a scripted frame
source, the writer records bytes, and the backend-acquire seam
(``gatewayd._acquire_backend``) is replaced, so no subprocess is spawned and
no sandbox is touched. The two ``run_gatewayd`` tests bind a real local
endpoint under ``tmp_path`` and are POSIX-only for that reason.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.backend import (
    _RECYCLE_EXEMPT_METHODS,
    Backend,
    BackendGone,
    _PendingRequest,
    has_recyclable_in_flight,
)
from kiro_crew.mcp_gateway.pool import BackendUnavailable, PoolAtCapacity, PoolKey
from kiro_crew.mcp_gateway.prewarm import HotKeyStore
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="binds an AF_UNIX endpoint under tmp_path; Windows uses a named pipe "
    "whose name is not a filesystem path",
)

_STUB = "stub-cov-1"


# --- doubles -----------------------------------------------------------------


class _FakeWriter:
    """``asyncio.StreamWriter`` double recording every written frame."""

    def __init__(self) -> None:
        self.writes: list[bytes] = []

    def write(self, payload: bytes) -> None:
        self.writes.append(payload)

    async def drain(self) -> None:
        return None

    def frames(self) -> list[Any]:
        return [json.loads(p.decode("utf-8")) for p in self.writes]


class _ScriptedReader:
    """Hands out queued frames, then EOFs like a closed stub transport.

    A queued ``bytes`` is returned verbatim (so malformed / oversize frames can
    be exercised), a ``dict`` is serialised as one JSON line, and a queued
    exception is raised on that read.
    """

    def __init__(self, *items: Any) -> None:
        self._items = list(items)

    @property
    def remaining(self) -> int:
        return len(self._items)

    async def readuntil(self, sep: bytes = b"\n") -> bytes:
        if not self._items:
            raise asyncio.IncompleteReadError(b"", None)
        item = self._items.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, bytes):
            return item
        return json.dumps(item).encode("utf-8") + b"\n"


def _register_frame(**overrides: Any) -> dict[str, Any]:
    """A complete Register payload: every PoolKey field plus stub identity."""
    frame: dict[str, Any] = {
        "type": "register",
        "stub_uuid": _STUB,
        "poolable": True,
        "server_name": "demo-mcp",
        "agent_name": "cov-agent",
        "command_args_hash": "a" * 8,
        "effective_env_hash": "e" * 8,
        "work_dir": "/tmp/cov",
        "binary_version": "1.0",
        "os_uid": 1000,
        "sandbox_mode": "none",
        "autoapprove_set_hash": "b" * 8,
        "approval_mode": "reads",
        "trust_all_tools": False,
        "config_snapshot_hash": "c" * 8,
        "session_key": "sess-cov",
        "session_type": "dashboard",
        "ancestor_pids": [4242],
    }
    frame.update(overrides)
    return frame


def _pool_label(**overrides: Any) -> str:
    """The human-readable pool label gatewayd puts on audit records."""
    return PoolKey.from_register(_register_frame(**overrides)).human_readable()


def _fake_pool(**overrides: Any) -> MagicMock:
    pool = MagicMock()
    pool.unreserve = MagicMock()
    pool.reserve = MagicMock()
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.get = AsyncMock(return_value=None)
    pool.all_backends = MagicMock(return_value=[])
    pool.metrics_snapshot_async = AsyncMock(return_value={"backends": 0})
    for name, value in overrides.items():
        setattr(pool, name, value)
    return pool


def _resolver(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
    return "demo-mcp-server", [], {}, pool_key.work_dir


async def _noop_pump() -> None:
    return None


def _fake_backend(pid: int = 4242) -> Backend:
    """A real ``Backend`` over mock pipes: alive, with an inert stdout pump."""
    proc = MagicMock()
    proc.returncode = None
    proc.pid = pid
    stdin = MagicMock()
    stdin.write = MagicMock()
    stdin.drain = AsyncMock()
    now = time.monotonic()
    backend = Backend(
        pool_key=PoolKey.from_register(_register_frame()),
        process=proc,
        stdin=stdin,
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )
    backend.run_stdout_pump = _noop_pump  # type: ignore[method-assign]
    return backend


def _initialize_then_dead(backend: Backend) -> Any:
    """A forward that answers ``initialize``, then finds its backend dead:
    the process exited before the next frame, so that frame was never written."""

    async def _forward(_stub: str, msg: dict[str, Any], **_kwargs: Any) -> None:
        if msg.get("method") == "initialize":
            backend.process.returncode = -9
            return
        raise BackendGone("stdout EOF")

    return _forward


async def _handle(
    reader: Any,
    writer: Any,
    pool: Any,
    *,
    socket_path: Path = Path("/tmp/cov-gatewayd.sock"),
    hot_keys: Any = None,
) -> None:
    await gw._handle_connection(reader, writer, pool, _resolver, socket_path, hot_keys)


@pytest.fixture(autouse=True)
def _isolate_module_globals():
    """The conn index and probe registry are process-global; keep tests clean."""
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()
    yield
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()


@pytest.fixture
def peer_ok(monkeypatch):
    """Peer principal positively confirmed, with no SO_PEERCRED pid available."""
    monkeypatch.setattr(gw.socketsec, "PEER_IDENTITY_SUPPORTED", True)
    monkeypatch.setattr(
        gw.socketsec, "check_peer_is_self", lambda w: gw.socketsec.PeerCredResult.MATCH
    )
    monkeypatch.setattr(gw.socketsec, "get_peer_pid", lambda w: None)


# --- peer gate ---------------------------------------------------------------


class TestPeerGate:
    @pytest.mark.asyncio
    async def test_mismatched_peer_is_refused_before_the_first_frame_is_read(self, monkeypatch):
        """On a platform with no identity mechanism a positively-parsed foreign
        principal is still refused -- and refused before any frame is read."""
        monkeypatch.setattr(gw.socketsec, "PEER_IDENTITY_SUPPORTED", False)
        monkeypatch.setattr(
            gw.socketsec,
            "check_peer_is_self",
            lambda w: gw.socketsec.PeerCredResult.MISMATCH,
        )
        owner_only = MagicMock(return_value=True)
        monkeypatch.setattr(gw.socketsec, "socket_owner_only", owner_only)
        denials: list[str] = []
        monkeypatch.setattr(gw, "_audit_peer_denied", denials.append)

        reader = _ScriptedReader(_register_frame())
        writer = _FakeWriter()
        await _handle(reader, writer, _fake_pool())

        assert writer.writes == []
        assert reader.remaining == 1, "the register frame must never be read"
        assert denials and "mismatch" in denials[0]
        owner_only.assert_not_called()

    @pytest.mark.asyncio
    async def test_supported_platform_refuses_an_unverifiable_peer(self, monkeypatch):
        monkeypatch.setattr(gw.socketsec, "PEER_IDENTITY_SUPPORTED", True)
        monkeypatch.setattr(
            gw.socketsec,
            "check_peer_is_self",
            lambda w: gw.socketsec.PeerCredResult.UNVERIFIABLE,
        )
        denials: list[str] = []
        monkeypatch.setattr(gw, "_audit_peer_denied", denials.append)

        writer = _FakeWriter()
        await _handle(_ScriptedReader(_register_frame()), writer, _fake_pool())

        assert writer.writes == []
        assert denials and "unverifiable" in denials[0]


# --- first-frame short circuits ---------------------------------------------


class TestControlFrames:
    @pytest.mark.asyncio
    async def test_eof_before_the_first_frame_closes_without_a_reply(self, peer_ok):
        writer = _FakeWriter()
        await _handle(_ScriptedReader(), writer, _fake_pool())
        assert writer.writes == []

    @pytest.mark.asyncio
    async def test_ping_is_answered_with_pong_and_closes(self, peer_ok):
        writer = _FakeWriter()
        await _handle(_ScriptedReader({"type": "ping"}, {"type": "ping"}), writer, _fake_pool())
        frames = writer.frames()
        assert len(frames) == 1
        assert frames[0]["type"] == "pong"

    @pytest.mark.asyncio
    async def test_pong_reports_the_target_map_so_an_adopter_can_check_it(
        self, peer_ok, monkeypatch
    ):
        """``GatewayManager`` adopts any process answering ``pong`` without a
        version handshake, and adoption is the one path that never applies the
        spec's ``mcp_target_env``. Without this field the adopter cannot tell a
        daemon that predates a ``stub_servers`` change from a current one, which
        is how a stale daemon silently removed a whole server's tools."""
        monkeypatch.setenv("KIROCREW_MCP_TARGET_KIROCREW_CORE", "kirocrew mcp-core")
        writer = _FakeWriter()
        await _handle(_ScriptedReader({"type": "ping"}), writer, _fake_pool())
        assert "KIROCREW_CORE" in writer.frames()[0]["targets"]

    @pytest.mark.asyncio
    async def test_stats_merges_the_warm_pool_hit_tally(self, peer_ok, monkeypatch):
        hot_keys = MagicMock()
        hot_keys.hit_stats = MagicMock(return_value={"warm_hits": 7, "warm_misses": 2})
        pool = _fake_pool(
            metrics_snapshot_async=AsyncMock(return_value={"backends": 3, "sessions": 5})
        )
        _fb = {"window_secs": 1, "total": 0, "by_server": {}, "by_reason": {}}
        monkeypatch.setattr(gw, "stub_fallback_counts", lambda: _fb)
        writer = _FakeWriter()

        await _handle(_ScriptedReader({"type": "stats"}), writer, pool, hot_keys=hot_keys)

        assert writer.frames() == [
            {
                "type": "stats",
                "backends": 3,
                "sessions": 5,
                "warm_hits": 7,
                "warm_misses": 2,
                "stub_fallbacks": _fb,
            }
        ]

    @pytest.mark.asyncio
    async def test_stats_omits_warm_keys_when_prewarming_is_disabled(self, peer_ok, monkeypatch):
        _fb = {"window_secs": 1, "total": 0, "by_server": {}, "by_reason": {}}
        monkeypatch.setattr(gw, "stub_fallback_counts", lambda: _fb)
        writer = _FakeWriter()
        await _handle(_ScriptedReader({"type": "stats"}), writer, _fake_pool())
        assert writer.frames() == [{"type": "stats", "backends": 0, "stub_fallbacks": _fb}]

    @pytest.mark.asyncio
    async def test_stats_skips_the_fallback_log_read_when_the_caller_opts_out(
        self, peer_ok, monkeypatch
    ):
        """A ``fallbacks: false`` stats request leaves the stub-fallback counts out
        and never reads the log. The adaptive controller samples this frame every
        few seconds and reads only ``admission``; computing the counts opened and
        parsed the whole stub fallback log on every sample for a value it
        drops."""
        calls = 0

        def _counts() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {"window_secs": 1, "total": 0, "by_server": {}, "by_reason": {}}

        monkeypatch.setattr(gw, "stub_fallback_counts", _counts)
        writer = _FakeWriter()

        await _handle(_ScriptedReader({"type": "stats", "fallbacks": False}), writer, _fake_pool())

        frame = writer.frames()[0]
        assert "stub_fallbacks" not in frame
        assert calls == 0
        assert frame == {"type": "stats", "backends": 0}

    @pytest.mark.asyncio
    async def test_stats_keeps_the_fallback_counts_for_a_default_caller(self, peer_ok, monkeypatch):
        """Absent the ``fallbacks`` key the reply still carries the counts and reads
        the log, so every caller but the controller keeps it."""
        calls = 0
        _fb = {"window_secs": 1, "total": 0, "by_server": {}, "by_reason": {}}

        def _counts() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return _fb

        monkeypatch.setattr(gw, "stub_fallback_counts", _counts)
        writer = _FakeWriter()

        await _handle(_ScriptedReader({"type": "stats"}), writer, _fake_pool())

        assert calls == 1
        assert writer.frames()[0] == {"type": "stats", "backends": 0, "stub_fallbacks": _fb}

    @pytest.mark.asyncio
    async def test_stats_skips_the_backend_rss_walk_when_the_caller_opts_out(self, peer_ok):
        """A ``backends: false`` stats request skips the per-backend /proc RSS walk.

        ``metrics_snapshot_async`` walks ``/proc`` for each pooled backend's RSS off
        the loop. The adaptive controller samples this frame every few seconds and
        reads only ``admission``, so it opts out of that walk (and the fallback read)."""
        pool = _fake_pool()
        writer = _FakeWriter()

        await _handle(
            _ScriptedReader({"type": "stats", "backends": False, "fallbacks": False}), writer, pool
        )

        pool.metrics_snapshot_async.assert_not_awaited()
        assert writer.frames()[0] == {"type": "stats"}

    @pytest.mark.asyncio
    async def test_stats_keeps_the_backend_snapshot_for_a_default_caller(
        self, peer_ok, monkeypatch
    ):
        """Absent the ``backends`` key the reply still carries the backend snapshot, so
        every caller but the controller is unchanged."""
        _fb = {"window_secs": 1, "total": 0, "by_server": {}, "by_reason": {}}
        monkeypatch.setattr(gw, "stub_fallback_counts", lambda: _fb)
        pool = _fake_pool()
        writer = _FakeWriter()

        await _handle(_ScriptedReader({"type": "stats"}), writer, pool)

        pool.metrics_snapshot_async.assert_awaited()
        assert writer.frames()[0] == {"type": "stats", "backends": 0, "stub_fallbacks": _fb}

    @pytest.mark.asyncio
    async def test_abort_frame_cancels_in_flight_work_for_the_named_runtime(self, peer_ok):
        conn = gw._StubConn("stub-abort", [7777], "demo-mcp", None)
        gw._conn_index_add(conn)
        backend = MagicMock()
        backend.cancel_in_flight_for_stub = AsyncMock(return_value=["f1", "f2"])
        pool = _fake_pool(all_backends=MagicMock(return_value=[backend]))
        writer = _FakeWriter()

        await _handle(
            _ScriptedReader({"type": "abort", "pids": [7777], "reason": "hard stop"}),
            writer,
            pool,
        )

        assert writer.frames() == [{"type": "aborted", "cancelled": 2, "stubs": 1}]
        backend.cancel_in_flight_for_stub.assert_awaited_once_with("stub-abort")

    @pytest.mark.asyncio
    async def test_app_call_is_refused_and_audited_when_the_feature_is_off(
        self, peer_ok, monkeypatch
    ):
        from kiro_crew.mcp_gateway import app_call as app_call_mod
        from kiro_crew.mcp_gateway import backend as backend_mod

        monkeypatch.setattr(backend_mod, "_mcp_apps_enabled", lambda: False)
        audits: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        monkeypatch.setattr(app_call_mod, "_audit", lambda *a, **k: audits.append((a, k)))
        forwarded = AsyncMock()
        monkeypatch.setattr(app_call_mod, "handle_app_call", forwarded)
        writer = _FakeWriter()

        await _handle(
            _ScriptedReader({"type": "app-call", "spool_id": "sp-1", "tool": "do_thing"}),
            writer,
            _fake_pool(),
        )

        assert writer.frames() == [
            {"type": "app-call-rejected", "reason": "mcp-apps feature disabled"}
        ]
        forwarded.assert_not_awaited()
        assert audits == [
            (
                ("denied", "mcp-apps feature disabled"),
                {"spool_id": "sp-1", "tool": "do_thing"},
            )
        ]

    @pytest.mark.asyncio
    async def test_app_call_is_forwarded_when_the_feature_is_on(self, peer_ok, monkeypatch):
        from kiro_crew.mcp_gateway import app_call as app_call_mod
        from kiro_crew.mcp_gateway import backend as backend_mod

        monkeypatch.setattr(backend_mod, "_mcp_apps_enabled", lambda: True)
        handled = AsyncMock(return_value={"type": "app-call-result", "ok": True})
        monkeypatch.setattr(app_call_mod, "handle_app_call", handled)
        pool = _fake_pool()
        frame = {"type": "app-call", "spool_id": "sp-2", "tool": "render"}
        writer = _FakeWriter()

        await _handle(_ScriptedReader(frame), writer, pool)

        assert writer.frames() == [{"type": "app-call-result", "ok": True}]
        assert handled.await_args.args[0] is pool
        assert handled.await_args.args[1]["spool_id"] == "sp-2"

    @pytest.mark.asyncio
    async def test_unknown_first_frame_type_is_dropped_silently(self, peer_ok):
        writer = _FakeWriter()
        await _handle(_ScriptedReader({"type": "not-a-thing"}), writer, _fake_pool())
        assert writer.writes == []

    @pytest.mark.asyncio
    async def test_malformed_register_is_rejected_with_the_missing_field_list(self, peer_ok):
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader({"type": "register", "stub_uuid": _STUB}), writer, _fake_pool()
        )

        frames = writer.frames()
        assert len(frames) == 1
        assert frames[0]["type"] == "rejected"
        assert frames[0]["reason"].startswith("malformed Register:")
        assert "server_name" in frames[0]["reason"]

    @pytest.mark.asyncio
    async def test_register_without_a_stub_uuid_is_rejected(self, peer_ok):
        writer = _FakeWriter()
        await _handle(_ScriptedReader(_register_frame(stub_uuid="")), writer, _fake_pool())
        assert writer.frames() == [{"type": "rejected", "reason": "missing stub_uuid"}]

    @pytest.mark.asyncio
    async def test_register_naming_a_reserved_stub_prefix_is_rejected(self, peer_ok):
        """`Backend` exempts an internally-prefixed stub uuid from the MCP Apps
        render path AND the model-visibility filter, so a stub that merely NAMES
        itself with the prefix would inherit both exemptions and be served tools
        the model is meant not to see. The prefix is the gateway's own; refuse it
        at registration."""
        from kiro_crew.mcp_gateway.backend import INTERNAL_STUB_PREFIXES

        assert INTERNAL_STUB_PREFIXES  # a silently empty tuple would pass vacuously
        for prefix in INTERNAL_STUB_PREFIXES:
            writer = _FakeWriter()
            await _handle(
                _ScriptedReader(_register_frame(stub_uuid=f"{prefix}deadbeef")),
                writer,
                _fake_pool(),
            )
            assert writer.frames() == [
                {"type": "rejected", "reason": "reserved stub_uuid prefix"}
            ], prefix

    @pytest.mark.asyncio
    async def test_reserved_stub_prefix_rejection_is_audited(self, peer_ok, monkeypatch):
        """The refusal is an access decision, so it belongs in the SEL and not
        only in the WARNING log.

        Without this, the one connection someone tried to sneak an internal
        exemption through is the one connection the security event log has no
        record of -- the operator sees a denial that never happened rather than
        one that did.
        """
        from kiro_crew.mcp_gateway.backend import INTERNAL_STUB_PREFIXES

        audited: list[str] = []
        monkeypatch.setattr(gw, "_audit_reserved_stub_prefix_denied", audited.append)
        await _handle(
            _ScriptedReader(_register_frame(stub_uuid=f"{INTERNAL_STUB_PREFIXES[0]}deadbeef")),
            _FakeWriter(),
            _fake_pool(),
        )
        assert audited == [f"{INTERNAL_STUB_PREFIXES[0]}deadbeef"]


# --- registration bookkeeping ------------------------------------------------


class TestRegisterBookkeeping:
    @pytest.mark.asyncio
    async def test_registered_reply_advertises_the_negotiated_capabilities(self, peer_ok):
        writer = _FakeWriter()
        register = _register_frame()
        await _handle(_ScriptedReader(register), writer, _fake_pool())

        frames = writer.frames()
        assert len(frames) == 1
        expected_prefix = "pending-" + PoolKey.from_register(register).stable_hash()[:12]
        assert frames[0]["type"] == "registered"
        assert frames[0]["backend_id"] == expected_prefix
        assert frames[0]["capabilities"] == list(gw.REGISTERED_CAPABILITIES)

    @pytest.mark.asyncio
    async def test_peer_identity_resolution_failure_leaves_the_stub_unidentified(self, monkeypatch):
        monkeypatch.setattr(gw.socketsec, "PEER_IDENTITY_SUPPORTED", True)
        monkeypatch.setattr(
            gw.socketsec, "check_peer_is_self", lambda w: gw.socketsec.PeerCredResult.MATCH
        )
        monkeypatch.setattr(gw.socketsec, "get_peer_pid", lambda w: 4321)

        def _boom(peer_pid: int) -> tuple[str, list[int]]:
            raise RuntimeError("/proc read failed")

        monkeypatch.setattr(gw, "_resolve_peer_identity", _boom)
        allowed: list[tuple[str, str]] = []
        monkeypatch.setattr(
            gw, "_audit_peer_allowed", lambda caller, label: allowed.append((caller, label))
        )

        register = _register_frame()
        register.pop("session_key")
        writer = _FakeWriter()
        await _handle(_ScriptedReader(register), writer, _fake_pool())

        assert writer.frames()[0]["type"] == "registered"
        assert allowed == [("", _pool_label())]

    @pytest.mark.asyncio
    async def test_pid_start_id_snapshot_failure_registers_with_unknown_tokens(
        self, peer_ok, monkeypatch
    ):
        """A failed start-token snapshot must degrade to 'unknown', not fail
        the register: the stub still registers with an empty map."""

        def _boom(pid: int) -> str | None:
            raise OSError("procfs unreadable")

        monkeypatch.setattr(gw, "_get_process_start_id", _boom)
        seen: list[gw._StubConn] = []
        real_add = gw._conn_index_add

        def _spy(conn: gw._StubConn) -> None:
            seen.append(conn)
            real_add(conn)

        monkeypatch.setattr(gw, "_conn_index_add", _spy)

        writer = _FakeWriter()
        await _handle(_ScriptedReader(_register_frame()), writer, _fake_pool())

        assert len(seen) == 1
        assert seen[0].ancestor_pids == [4242]
        assert seen[0].pid_start_ids == {}

    @pytest.mark.asyncio
    async def test_hot_key_observation_records_the_pool_hit_outcome(self, peer_ok, tmp_path):
        hot_keys = HotKeyStore(tmp_path / "hot-keys.json")
        pool = _fake_pool(get=AsyncMock(return_value=MagicMock()))
        register = _register_frame()

        await _handle(_ScriptedReader(register), _FakeWriter(), pool, hot_keys=hot_keys)

        assert hot_keys.top_register_payloads(5) == [register]
        assert hot_keys.hit_stats() == {
            "warm_pool_hits": 1,
            "warm_pool_misses": 0,
            "warm_pool_hit_rate_pct": 100,
        }

    @pytest.mark.asyncio
    async def test_a_privately_served_register_is_not_a_hot_key(self, peer_ok, tmp_path):
        """A private connection never takes a pooled backend, so a backend warmed
        for its register would sit unused in a prewarm slot."""
        hot_keys = HotKeyStore(tmp_path / "hot-keys.json")
        await _handle(
            _ScriptedReader(_register_frame(poolable=False)),
            _FakeWriter(),
            _fake_pool(),
            hot_keys=hot_keys,
        )
        assert hot_keys.flush() is True
        assert json.loads((tmp_path / "hot-keys.json").read_text(encoding="utf-8"))["keys"] == []
        assert hot_keys.hit_stats()["warm_pool_misses"] == 1

    @pytest.mark.asyncio
    async def test_hot_key_observation_records_a_miss_on_a_cold_key(self, peer_ok, tmp_path):
        hot_keys = HotKeyStore(tmp_path / "hot-keys.json")
        await _handle(
            _ScriptedReader(_register_frame()), _FakeWriter(), _fake_pool(), hot_keys=hot_keys
        )
        assert hot_keys.hit_stats() == {
            "warm_pool_hits": 0,
            "warm_pool_misses": 1,
            "warm_pool_hit_rate_pct": 0,
        }


# --- bridge-phase frame hygiene ---------------------------------------------


#: Stands in for the oversize frame, which the test body materializes.
#: ``_MAX_FRAME_BYTES`` is 64 MiB, and a bytes literal that size inside
#: ``parametrize`` is allocated while the module is IMPORTED -- so every xdist
#: worker pays it during collection and holds it for the whole session, because
#: the mark keeps its argvalues alive on the function object. One test needs the
#: payload; all of them were paying for it.
_OVERSIZE_FRAME = "oversize-frame"
#: Stands in for a frame nested past the decoder's ceiling, built in the body
#: for the same reason: probing the decoder depth is not free at import.
_DEEP_FRAME = "deep-frame"


class TestBridgeFrameHygiene:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_frame,is_fatal",
        [
            (asyncio.LimitOverrunError("no separator found", 64), True),
            (b"", True),
            (_OVERSIZE_FRAME, True),
            (b"not json at all\n", False),
            (b"[1, 2, 3]\n", False),
            (b"\x80\xff{}\n", False),
            (_DEEP_FRAME, False),
        ],
        ids=[
            "limit-overrun",
            "empty-line",
            "oversize",
            "non-json",
            "non-object",
            "undecodable",
            "nested-past-the-decoder",
        ],
    )
    async def test_bad_bridge_frames_never_reach_the_backend(
        self, peer_ok, monkeypatch, bad_frame, is_fatal
    ):
        """A malformed frame is dropped and the session continues; a frame that
        breaks the framing itself (overrun, empty read, oversize) drops the
        connection. Neither may ever acquire a backend."""
        acquire = AsyncMock()
        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        if bad_frame is _OVERSIZE_FRAME:
            bad_frame = b"x" * (gw._MAX_FRAME_BYTES + 2)
        if bad_frame is _DEEP_FRAME:
            # ``RecursionError`` is not a ``JSONDecodeError``, so a catch set
            # that names only the latter lets it end the bridge loop.
            from stray_line_helpers import too_deep_line

            bad_frame = too_deep_line()
        # The trailing ping is the probe: it is answered only if the connection
        # survived the bad frame.
        reader = _ScriptedReader(_register_frame(), bad_frame, {"type": "ping"})
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        acquire.assert_not_awaited()
        if is_fatal:
            assert [f["type"] for f in writer.frames()] == ["registered"]
            assert reader.remaining == 1, "the connection must end at the bad frame"
        else:
            assert [f["type"] for f in writer.frames()] == ["registered", "pong"]
            assert reader.remaining == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_frame",
        [
            b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"n":' + b"9" * 5000 + b"}}\n",
            b'{"jsonrpc":"2.0","id":7,"method":"tools/list","params":{"s":"\xff"}}\n',
            b'{"method":"tools/list","params":{"s":"\xff"},"jsonrpc":"2.0","id":7}\n',
        ],
        ids=["over-digit-limit", "undecodable", "undecodable-id-last"],
    )
    async def test_an_unparseable_request_is_answered_not_stranded(
        self, peer_ok, monkeypatch, bad_frame
    ):
        """Answered, so kiro-cli does not wait for its own timeout while the
        ping-gated wedge check sees a healthy connection."""
        acquire = AsyncMock()
        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        reader = _ScriptedReader(_register_frame(), bad_frame, {"type": "ping"})
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        acquire.assert_not_awaited()
        registered, answer, pong = writer.frames()
        assert registered["type"] == "registered" and pong["type"] == "pong"
        assert answer["id"] == 7 and answer["error"]["code"] == -32700

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_frame",
        [
            b'{"jsonrpc":"2.0","id":3,"result":{"roots":[{"uri":"\xff"}]}}\n',
            b'{"jsonrpc":"2.0","id":3,"error":{"code":1,"message":"\xff"}}\n',
            b'{"result":{"roots":[{"uri":"\xff"}]},"jsonrpc":"2.0","id":3}\n',
        ],
        ids=["result", "error", "result-id-last"],
    )
    async def test_an_unparseable_response_is_dropped_unanswered(
        self, peer_ok, monkeypatch, bad_frame
    ):
        """kiro-cli answering a backend's own request uses the backend's id,
        which kiro-cli's own requests may share: an error under it would fail
        whichever kiro-cli call has that number."""
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock())
        reader = _ScriptedReader(_register_frame(), bad_frame, {"type": "ping"})
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        assert [f.get("type") for f in writer.frames()] == ["registered", "pong"]

    @pytest.mark.asyncio
    async def test_bridge_ping_is_answered_without_acquiring_a_backend(self, peer_ok, monkeypatch):
        acquire = AsyncMock()
        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        writer = _FakeWriter()

        await _handle(_ScriptedReader(_register_frame(), {"type": "ping"}), writer, _fake_pool())

        assert [f["type"] for f in writer.frames()] == ["registered", "pong"]
        acquire.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unregister_closes_the_connection(self, peer_ok, monkeypatch):
        acquire = AsyncMock()
        monkeypatch.setattr(gw, "_acquire_backend", acquire)
        reader = _ScriptedReader(
            _register_frame(), {"type": "unregister"}, {"jsonrpc": "2.0", "id": 1}
        )
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        assert [f["type"] for f in writer.frames()] == ["registered"]
        assert reader.remaining == 1, "frames after unregister must not be read"
        acquire.assert_not_awaited()


# --- backend acquire rejection arms -----------------------------------------


class TestEnsureBackendRejections:
    """The pre-flight arm: a TARGET-shaped rejection is tagged ``fallback: True``
    so the stub runs an unpooled per-session exec, and a HOST-shaped one is not,
    because that exec would be one more process on the host that just refused
    one. The daemon here carries no ``admission``, which every real daemon does
    (``run_gatewayd`` builds one unconditionally) -- so this arm also pins that
    the CLASS of a refusal does not depend on the budget object's presence."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc,expected_reason,fallback,audit",
        [
            (
                # Fallback-ELIGIBLE: at the pre-flight no real MCP frame has
                # been forwarded, and an unknown target here can only be map
                # drift (a stub exists only because the rewriter wrapped that
                # server, and it holds the real --target-command on its argv).
                # Tagging it terminal is what killed the server outright instead
                # of degrading it to a per-session exec.
                gw._TargetUnknown("no target mapping for server 'demo-mcp'"),
                "no target mapping for server 'demo-mcp'",
                True,
                "_audit_pool_fallback",
            ),
            (
                # Host-shaped, so no exec authorisation: the breaker is OPEN for
                # this host's benefit and the stub's own fork would ignore it.
                BackendUnavailable("circuit breaker OPEN"),
                "circuit breaker OPEN",
                False,
                "_audit_pool_rejected",
            ),
            (
                PoolAtCapacity("pool full"),
                "pool full",
                False,
                "_audit_pool_rejected",
            ),
            (
                # errno-less, so NOT one of ``_PRESSURE_ERRNOS``: this is the
                # daemon's own launch environment, which the stub's exec need
                # not share, so it stays target-shaped.
                OSError("ENOMEM"),
                "backend spawn failed: ENOMEM",
                True,
                "_audit_pool_fallback",
            ),
            (
                RuntimeError("gateway bug"),
                "internal error: gateway bug",
                False,
                "_audit_pool_rejected",
            ),
        ],
        ids=["target-unknown", "breaker-open", "at-capacity", "spawn-oserror", "internal"],
    )
    async def test_each_failure_mode_produces_its_own_rejection_shape(
        self, peer_ok, monkeypatch, exc, expected_reason, fallback, audit
    ):
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(side_effect=exc))
        # The session the audit names is the one gatewayd's own peer walk attests.
        monkeypatch.setattr(gw.socketsec, "get_peer_pid", lambda w: 4242)
        monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: ("sess-cov", [4242]))
        audited: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            gw, audit, lambda caller, label, reason: audited.append((caller, label, reason))
        )
        reader = _ScriptedReader(_register_frame(), {"type": "ensure_backend"}, {"type": "ping"})
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        frames = writer.frames()
        assert [f["type"] for f in frames] == ["registered", "rejected"]
        assert frames[1]["reason"] == expected_reason
        assert frames[1].get("fallback", False) is fallback
        assert reader.remaining == 1, "the connection must end at the rejection"
        assert audited and audited[0][0] == "sess-cov"
        assert audited[0][1] == _pool_label()

    @pytest.mark.asyncio
    async def test_ready_is_sent_after_the_stub_is_attached(self, peer_ok, monkeypatch):
        backend = _fake_backend()
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        pool = _fake_pool()
        writer = _FakeWriter()

        await _handle(_ScriptedReader(_register_frame(), {"type": "ensure_backend"}), writer, pool)

        assert [f["type"] for f in writer.frames()] == ["registered", "ready"]
        # Reservation released once the attach made refcount>0 protect the key,
        # and the stub detached again when the connection ended.
        pool.unreserve.assert_called_once()
        assert backend.refcount == 0

    @pytest.mark.asyncio
    async def test_a_private_backend_never_releases_a_pooled_reservation(
        self, peer_ok, monkeypatch
    ):
        """``poolable`` absent => connection-private backend, which took no
        reservation; releasing one would decrement a co-digest pooled stub."""
        backend = _fake_backend()
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        register = _register_frame()
        register.pop("poolable")
        pool = _fake_pool()

        await _handle(_ScriptedReader(register, {"type": "ensure_backend"}), _FakeWriter(), pool)

        pool.unreserve.assert_not_called()
        pool.release_exclusive.assert_awaited_once_with(_STUB)


class TestLazySpawnRejections:
    """The legacy arm: the stub already forwarded a real frame, so a fallback
    exec would lose it -- no rejection here may be tagged fallback-eligible."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc,expected_reason,audit_reason",
        [
            (gw._TargetUnknown("no target mapping"), "no target mapping", "no target mapping"),
            (PoolAtCapacity("pool full"), "pool full", "pool full"),
            (
                BackendUnavailable("circuit breaker OPEN"),
                "circuit breaker OPEN",
                "circuit breaker OPEN",
            ),
            (RuntimeError("boom"), "backend spawn failed: boom", "spawn failed: boom"),
        ],
        ids=["target-unknown", "at-capacity", "breaker-open", "internal"],
    )
    async def test_rejections_are_terminal_and_never_fallback_eligible(
        self, peer_ok, monkeypatch, exc, expected_reason, audit_reason
    ):
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(side_effect=exc))
        rejected: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            gw,
            "_audit_pool_rejected",
            lambda caller, label, reason: rejected.append((caller, label, reason)),
        )
        writer = _FakeWriter()

        await _handle(
            _ScriptedReader(_register_frame(), {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}),
            writer,
            _fake_pool(),
        )

        frames = writer.frames()
        assert [f["type"] for f in frames] == ["registered", "rejected"]
        assert frames[1]["reason"] == expected_reason
        assert "fallback" not in frames[1]
        assert rejected and rejected[0][2] == audit_reason


# --- transparent respawn -----------------------------------------------------


class TestBackendGoneHandling:
    @pytest.mark.asyncio
    async def test_unrecoverable_backend_death_ends_with_a_jsonrpc_error(
        self, peer_ok, monkeypatch
    ):
        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=BackendGone("stdin closed")
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        monkeypatch.setattr(gw, "_respawn_backend_for_stub", AsyncMock(return_value=None))
        reader = _ScriptedReader(
            _register_frame(),
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
            {"type": "ping"},
        )
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        frames = writer.frames()
        assert frames[-1] == {
            "jsonrpc": "2.0",
            "id": 9,
            "error": {"code": -32000, "message": "backend gone: stdin closed"},
        }
        assert reader.remaining == 1, "a terminal error must close the connection"

    @pytest.mark.asyncio
    async def test_a_refused_replacement_tells_the_session_why(self, peer_ok, monkeypatch):
        """A validated-and-rejected replacement is not the same event as an
        unrecoverable spawn, and the client is the only party that could act on
        knowing the tool set moved — the log and the audit trail are not visible
        to it."""
        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=BackendGone("stdin closed")
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        monkeypatch.setattr(
            gw,
            "_respawn_backend_for_stub",
            AsyncMock(
                side_effect=gw._ReplacementRefused(
                    "the MCP server was replaced and its tool set changed "
                    "(gone=read_file); this session's tools are stale"
                )
            ),
        )
        reader = _ScriptedReader(
            _register_frame(),
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
            {"type": "ping"},
        )
        writer = _FakeWriter()

        await _handle(reader, writer, _fake_pool())

        last = writer.frames()[-1]
        assert last["id"] == 9
        assert "tool set changed" in last["error"]["message"]
        assert "gone=read_file" in last["error"]["message"]
        assert reader.remaining == 1, "a terminal error must close the connection"

    @pytest.mark.asyncio
    async def test_successful_respawn_sends_the_request_to_the_replacement(
        self, peer_ok, monkeypatch
    ):
        """The dead backend never got the request, so the replacement runs it.
        An error reply instead was shown to the model by clients that do not
        retry (KAS: ``backend restarted mid-call, retry: stdout EOF``)."""
        backend = _fake_backend()
        backend.forward_from_stub = _initialize_then_dead(backend)  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        inbox: asyncio.Queue[bytes] = asyncio.Queue()
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")
        monkeypatch.setattr(
            gw, "_respawn_backend_for_stub", AsyncMock(return_value=(fresh, inbox, replacement))
        )
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call"}
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(
                _register_frame(),
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                call,
            ),
            writer,
            _fake_pool(),
        )

        assert fresh.forward_from_stub.await_args.args[1] == call
        assert not any(f.get("id") == 2 for f in writer.frames())
        replacement.cancel()

    @pytest.mark.asyncio
    async def test_a_replacement_with_a_moved_tool_serves_the_tools_that_did_not_move(
        self, peer_ok, monkeypatch
    ):
        """A server rebuilt with a renamed tool keeps the connection serving: a
        call naming a tool that did not move runs on the replacement, and a call
        built against a tool that moved is answered with an error naming it, never
        forwarded, while the connection stays open. The first moved call is the
        one in flight across the respawn; the second goes through the ordinary
        forward, and a notification naming a moved tool is dropped unanswered."""
        backend = _fake_backend()
        backend.forward_from_stub = _initialize_then_dead(backend)  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        fresh = _fake_backend(pid=5152)
        fresh.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        inbox: asyncio.Queue[bytes] = asyncio.Queue()
        drain = asyncio.create_task(asyncio.Event().wait(), name="cov-drain-moved")

        async def _respawn(*_args: Any, **_kwargs: Any) -> Any:
            fresh.mark_stale_tools(
                _STUB,
                {"read_file": "s1", "list_dir": "s2"},
                {"readFile": "s1", "list_dir": "s2"},
            )
            return fresh, inbox, drain

        monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)
        moved = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_file"}}
        kept = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_dir"}}
        moved_again = {**moved, "id": 4}
        moved_note = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "read_file"}}
        reader = _ScriptedReader(
            _register_frame(),
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            moved,
            kept,
            moved_again,
            moved_note,
        )
        writer = _FakeWriter()
        await _handle(reader, writer, _fake_pool())

        forwarded = [c.args[1] for c in fresh.forward_from_stub.await_args_list]
        assert forwarded == [kept]
        for call_id in (2, 4):
            errors = [f for f in writer.frames() if f.get("id") == call_id]
            assert len(errors) == 1
            assert "read_file" in errors[0]["error"]["message"]
            # The replacement's whole set is not narrowed to the session's grant.
            assert "readFile" not in errors[0]["error"]["message"]
        assert not any("id" in f and f["id"] is None for f in writer.frames())
        assert reader.remaining == 0, "the connection must stay open after a moved tool"
        drain.cancel()

    @pytest.mark.asyncio
    async def test_a_request_whose_write_failed_is_not_replayed(self, peer_ok, monkeypatch):
        """A write that failed on a live backend may have delivered the call,
        so sending it again could run a mutation twice: it gets the retryable
        error and the replacement never sees it."""
        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=[None, BackendGone("stdin closed: broken pipe")]
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")
        monkeypatch.setattr(
            gw,
            "_respawn_backend_for_stub",
            AsyncMock(return_value=(fresh, asyncio.Queue(), replacement)),
        )
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(
                _register_frame(),
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call"},
            ),
            writer,
            _fake_pool(),
        )

        fresh.forward_from_stub.assert_not_awaited()
        assert writer.frames()[-1]["error"]["message"] == (
            "backend restarted mid-call, retry: stdin closed: broken pipe"
        )
        replacement.cancel()

    @pytest.mark.asyncio
    async def test_a_second_death_on_the_replacement_still_fails_the_request(
        self, peer_ok, monkeypatch
    ):
        backend = _fake_backend()
        backend.forward_from_stub = _initialize_then_dead(backend)  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=BackendGone("died again")
        )
        inbox: asyncio.Queue[bytes] = asyncio.Queue()
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")
        respawn_args: list[tuple[Any, ...]] = []

        async def _respawn(*args: Any, **kwargs: Any):
            # Mirror the real helper's contract: it stops the old inbox drain
            # before handing back a fresh backend, so the two writer tasks
            # never race onto the same socket.
            respawn_args.append(args)
            old_writer_task = args[8]
            if old_writer_task is not None:
                old_writer_task.cancel()
            return fresh, inbox, replacement

        monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)

        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(
                _register_frame(),
                init,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call"},
            ),
            writer,
            _fake_pool(),
        )

        # The respawn helper is handed the initialize frame captured earlier on
        # this connection, so the fresh backend can be re-primed.
        assert respawn_args and respawn_args[0][5] == init
        assert writer.frames()[-1] == {
            "jsonrpc": "2.0",
            "id": 2,
            "error": {
                "code": -32000,
                "message": "backend restarted mid-call, retry: died again",
            },
        }
        assert replacement.done(), "the replacement writer task is cancelled on exit"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "in_flight",
        [
            False,
            True,
            "apps",
            "_lease_pending_riders",
            "_lease_release_waiters",
            "_lease_replacement_subscribes",
            "settling",
        ],
    )
    async def test_an_unshareable_backend_is_left_between_calls(
        self, peer_ok, monkeypatch, in_flight
    ):
        """A shared backend that sent a request no chat owns is left on the
        session's next request, and only when nothing of it is in flight
        there: leaving detaches the stub, which drops the old answer."""
        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        backend.unshareable_reason = "server-initiated request without relatedRequestId"
        apps_task = None
        if in_flight == "apps":
            # An MCP Apps interception holds a tool result it took off the
            # pending table; leaving now would drop that result.
            apps_task = asyncio.create_task(asyncio.Event().wait(), name="cov-apps")
            backend._apps_tasks.add(apps_task)
        elif in_flight == "settling":
            # A response off the pending table, still being settled.
            backend._settling = 1
        elif isinstance(in_flight, str):
            # A subscribe parked on a lease is answered only by this backend.
            getattr(backend, in_flight)["file:///a"] = [(_STUB, 9)]
        elif in_flight:
            backend._pending_requests["gw-1"] = _PendingRequest(
                stub_uuid=_STUB, original_id=7, method="tools/call"
            )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")
        respawn = AsyncMock(return_value=(fresh, asyncio.Queue(), replacement))
        monkeypatch.setattr(gw, "_respawn_backend_for_stub", respawn)
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call"}

        await _handle(_ScriptedReader(_register_frame(), call), _FakeWriter(), _fake_pool())

        if in_flight:
            assert respawn.await_count == 0
            assert backend.forward_from_stub.await_args.args[1] == call
        else:
            assert respawn.await_count == 1
            assert fresh.forward_from_stub.await_args.args[1] == call
        replacement.cancel()
        if apps_task is not None:
            apps_task.cancel()

    async def _run_unsent_call(
        self,
        monkeypatch,
        fresh_side_effect: Any,
        method: str = "tools/call",
        held: tuple[dict, ...] = (),
        last: Any = None,
    ) -> tuple[Any, Any]:
        """A request that reaches a dead backend before any byte is written.

        *held* are calls the dead backend kept for this stub (never written).
        """
        from kiro_crew.mcp_gateway import backend_caller_scope

        backend = _fake_backend()
        for frame in held:
            backend_caller_scope.keep_for_resend(backend, _STUB, frame)
        backend.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=[None, backend_caller_scope.gone_before_send("exit rc=-9")]
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=fresh_side_effect
        )
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")

        async def _respawn(*args: Any, **kwargs: Any):
            if args[8] is not None:
                args[8].cancel()
            return fresh, asyncio.Queue(), replacement

        monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)
        writer = _FakeWriter()
        await _handle(
            _ScriptedReader(
                _register_frame(),
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                last or {"jsonrpc": "2.0", "id": 2, "method": method},
            ),
            writer,
            _fake_pool(),
        )
        return fresh, writer

    @pytest.mark.asyncio
    async def test_a_call_that_never_reached_the_dead_server_runs_on_the_replacement(
        self, peer_ok, monkeypatch
    ):
        fresh, writer = await self._run_unsent_call(monkeypatch, [None])

        fresh.forward_from_stub.assert_awaited_once()
        assert fresh.forward_from_stub.await_args.args[1] == {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
        }
        assert not any(f.get("id") == 2 for f in writer.frames()), "no error is owed"

    @pytest.mark.asyncio
    async def test_calls_the_dead_backend_held_run_after_it_on_the_replacement(
        self, peer_ok, monkeypatch
    ):
        held = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "w"}}
        fresh, writer = await self._run_unsent_call(monkeypatch, [None, None], held=(held,))

        sent = [c.args[1]["id"] for c in fresh.forward_from_stub.await_args_list]
        assert sent == [2, 7]
        assert not any("error" in f for f in writer.frames())

    @pytest.mark.asyncio
    async def test_a_cancel_that_meets_the_dead_backend_drops_the_call_it_names(
        self, peer_ok, monkeypatch
    ):
        held = (
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "w"}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "w"}},
        )
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}
        fresh, writer = await self._run_unsent_call(monkeypatch, [None], held=held, last=cancel)

        sent = [c.args[1].get("id") for c in fresh.forward_from_stub.await_args_list]
        assert sent == [8], "the cancelled call never runs; the other one does"
        assert not any("error" in f for f in writer.frames())

    @pytest.mark.asyncio
    async def test_a_cancel_read_during_the_respawn_drops_the_unsent_calls_it_names(
        self, peer_ok, monkeypatch
    ):
        from kiro_crew.mcp_gateway import backend_caller_scope

        class _HoldingReader(_ScriptedReader):
            """Blocks once its frames are read, until released, then EOFs."""

            def __init__(self, *items: Any) -> None:
                super().__init__(*items)
                self.release = asyncio.Event()

            async def readuntil(self, sep: bytes = b"\n") -> bytes:
                if not self.remaining:
                    await self.release.wait()
                return await super().readuntil(sep)

        backend = _fake_backend()
        backend.forward_from_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=[None, backend_caller_scope.gone_before_send("exit rc=-9")]
        )
        held = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "w"}}
        backend_caller_scope.keep_for_resend(backend, _STUB, held)
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        fresh = _fake_backend(pid=5151)
        fresh.forward_from_stub = AsyncMock()  # type: ignore[method-assign]
        replacement = asyncio.create_task(asyncio.Event().wait(), name="cov-drain")
        reader = _HoldingReader(
            _register_frame(),
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}},
        )

        async def _respawn(*args: Any, **kwargs: Any):
            # The replacement takes a while: the stub's cancels are read meanwhile.
            await async_wait_until(lambda: reader.remaining == 0)
            if args[8] is not None:
                args[8].cancel()
            reader.release.set()
            return fresh, asyncio.Queue(), replacement

        monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)
        writer = _FakeWriter()
        await _handle(reader, writer, _fake_pool())

        sent = [c.args[1].get("method") for c in fresh.forward_from_stub.await_args_list]
        assert "tools/call" not in sent, "neither cancelled call reaches the replacement"
        assert not any("error" in f for f in writer.frames()), "a cancelled call is owed nothing"

    @pytest.mark.asyncio
    async def test_the_unsent_call_is_retried_once_and_then_fails_as_before(
        self, peer_ok, monkeypatch
    ):
        fresh, writer = await self._run_unsent_call(monkeypatch, [BackendGone("died again")])

        fresh.forward_from_stub.assert_awaited_once()
        assert writer.frames()[-1]["error"]["message"] == (
            "backend restarted mid-call, retry: died again"
        )

    @pytest.mark.asyncio
    async def test_an_unsent_ping_still_fails_so_a_holder_sees_the_gap(self, peer_ok, monkeypatch):
        fresh, writer = await self._run_unsent_call(monkeypatch, [None], method="ping")

        fresh.forward_from_stub.assert_not_awaited()
        assert writer.frames()[-1]["error"]["message"] == (
            "backend restarted mid-call, retry: exit rc=-9"
        )

    @pytest.mark.asyncio
    async def test_only_a_frame_refused_before_any_write_counts_as_never_sent(self):
        from kiro_crew.mcp_gateway import backend_caller_scope

        dead = _fake_backend()
        dead._dead_reason = "exit rc=-9"
        dead.process.returncode = -9
        frame = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "t"}}
        with pytest.raises(BackendGone) as refused:
            await dead.forward_from_stub(_STUB, frame)
        assert backend_caller_scope.never_sent(refused.value)

        broken = _fake_backend()
        broken.stdin.drain = AsyncMock(side_effect=BrokenPipeError("closed"))
        with pytest.raises(BackendGone) as written:
            await broken.forward_from_stub(_STUB, frame)
        assert not backend_caller_scope.never_sent(written.value)


class TestInboxDrainCancel:
    @pytest.mark.asyncio
    async def test_a_payload_taken_but_not_written_goes_back_first(self) -> None:
        """A respawn cancels the old drain while it waits for the socket's
        write lock (a keepalive holds it). The payload it already took off the
        inbox is written once the lock frees, before the cancel completes, so
        the answer is not dropped and comes before what the inbox still holds."""
        from kiro_crew.mcp_gateway.daemon.wire import _drain_inbox_to_stub

        writer = _FakeWriter()
        lock = asyncio.Lock()
        writer._mc_write_lock = lock  # type: ignore[attr-defined]
        inbox: asyncio.Queue[bytes] = asyncio.Queue()
        await lock.acquire()
        inbox.put_nowait(b"first\n")
        drain = asyncio.create_task(_drain_inbox_to_stub(inbox, writer, "s1"))  # type: ignore[arg-type]
        await async_wait_until(inbox.empty)
        inbox.put_nowait(b"second\n")

        drain.cancel()
        await asyncio.sleep(0)
        assert not drain.done(), "the cancel waits for the unwritten payload"
        lock.release()
        with pytest.raises(asyncio.CancelledError):
            await drain

        assert writer.writes == [b"first\n"]
        assert inbox.get_nowait() == b"second\n"


# --- disconnect-time cancel / recycle ---------------------------------------


class TestDisconnectTeardown:
    def _seed_in_flight(self, backend: Backend) -> None:
        backend._pending_requests["f1"] = _PendingRequest(
            stub_uuid=_STUB, original_id=7, method="tools/call"
        )

    @pytest.mark.asyncio
    async def test_in_flight_work_is_cancelled_then_the_drained_backend_recycles(
        self, peer_ok, monkeypatch
    ):
        backend = _fake_backend()
        self._seed_in_flight(backend)
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        sent = [call.args[0] for call in backend.stdin.write.call_args_list]
        assert any(b"notifications/cancelled" in payload for payload in sent)
        assert backend.refcount == 0
        recycle.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_forwarded_cancel_then_disconnect_still_recycles(self, peer_ok, monkeypatch):
        backend = _fake_backend()
        self._seed_in_flight(backend)
        entry = backend._pending_requests["f1"]
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(
                _register_frame(),
                {"type": "ensure_backend"},
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}},
            ),
            _FakeWriter(),
            _fake_pool(),
        )

        # The cancel marks the entry instead of dropping it, so the sole
        # stub's disconnect still sees its abandoned work and recycles.
        assert entry.cancelled
        assert backend.refcount == 0
        recycle.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", sorted(_RECYCLE_EXEMPT_METHODS))
    async def test_an_abandoned_listing_keeps_the_warm_backend(self, peer_ok, monkeypatch, method):
        """a stub that leaves with only a listing in flight must not cost
        the backend it just started."""
        backend = _fake_backend()
        backend._pending_requests["f1"] = _PendingRequest(
            stub_uuid=_STUB, original_id=7, method=method
        )
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        sent = [call.args[0] for call in backend.stdin.write.call_args_list]
        assert any(b"notifications/cancelled" in payload for payload in sent)
        assert backend.refcount == 0
        recycle.assert_not_awaited()

    def test_the_exempt_set_is_the_documented_one(self):
        assert _RECYCLE_EXEMPT_METHODS == {
            "ping",
            "tools/list",
            "prompts/list",
            "resources/list",
            "resources/templates/list",
            "server/discover",
            "subscriptions/listen",
            "events/stream",
        }

    def test_an_open_subscription_listen_does_not_count_as_tool_work(self):
        backend = _fake_backend()
        backend._pending_requests["f1"] = _PendingRequest(
            stub_uuid=_STUB, original_id=2, method="subscriptions/listen"
        )
        assert not has_recyclable_in_flight(backend._pending_requests, _STUB)

    @pytest.mark.asyncio
    async def test_a_session_left_with_its_listen_open_keeps_the_backend(
        self, peer_ok, monkeypatch
    ):
        """The reported shape: the session's discover was answered, its
        listen is still open when it disconnects. The listen is cancelled
        and the backend stays pooled for the next stub."""
        backend = _fake_backend()
        backend._pending_requests["gw-1-2"] = _PendingRequest(
            stub_uuid=_STUB, original_id=2, method="subscriptions/listen"
        )
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        sent = [call.args[0] for call in backend.stdin.write.call_args_list]
        assert any(
            b"notifications/cancelled" in payload and b"gw-1-2" in payload for payload in sent
        )
        assert backend.refcount == 0
        recycle.assert_not_awaited()

    def test_tool_work_alongside_a_listing_still_counts(self):
        backend = _fake_backend()
        backend._pending_requests["f1"] = _PendingRequest(
            stub_uuid=_STUB, original_id=1, method="tools/list"
        )
        assert not has_recyclable_in_flight(backend._pending_requests, _STUB)
        backend._pending_requests["f2"] = _PendingRequest(
            stub_uuid=_STUB, original_id=2, method="tools/call"
        )
        assert has_recyclable_in_flight(backend._pending_requests, _STUB)
        assert not has_recyclable_in_flight(backend._pending_requests, "another-stub")

    @pytest.mark.asyncio
    async def test_a_failing_cancel_still_detaches_the_stub(self, peer_ok, monkeypatch):
        backend = _fake_backend()
        self._seed_in_flight(backend)
        backend.cancel_in_flight_for_stub = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("stdin gone")
        )
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        assert backend.refcount == 0
        assert _STUB not in backend._stub_inboxes
        recycle.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_quarantined_backend_recycles_once_it_drains(self, peer_ok, monkeypatch):
        backend = _fake_backend()
        backend.quarantined = True
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        recycle.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_healthy_idle_backend_is_left_for_the_sweeper(self, peer_ok, monkeypatch):
        backend = _fake_backend()
        recycle = AsyncMock(return_value=True)
        backend.recycle_if_idle = recycle  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))

        await _handle(
            _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
            _FakeWriter(),
            _fake_pool(),
        )

        recycle.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failing_private_backend_release_never_masks_teardown(
        self, peer_ok, monkeypatch, caplog
    ):
        backend = _fake_backend()
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
        pool = _fake_pool(release_exclusive=AsyncMock(side_effect=RuntimeError("pool wedged")))
        from kiro_crew.mcp_gateway.daemon import connection as conn_mod

        name = conn_mod.logger.name
        # The handler must return normally: a teardown-time failure here would
        # otherwise skip the writer-task cancel and mask the real cause.
        with caplog.at_level(logging.WARNING, logger=name):
            await _handle(
                _ScriptedReader(_register_frame(), {"type": "ensure_backend"}),
                _FakeWriter(),
                pool,
            )

        pool.release_exclusive.assert_awaited_once_with(_STUB)
        logged = [r.getMessage() for r in caplog.records if r.name == name]
        assert f"releasing private backend for stub {_STUB} failed" in logged


# --- daemon lifecycle --------------------------------------------------------


@_POSIX_ONLY
class TestRunGatewaydLifecycle:
    @pytest.mark.asyncio
    async def test_prewarm_count_is_clamped_and_persisted_hot_keys_are_warmed(
        self, tmp_path, short_sock_dir, monkeypatch
    ):
        """``prewarm_count >= max_backends`` would pin the whole pool, so it is
        clamped to leave one reclaimable slot -- and only the clamped number of
        persisted hot keys is warmed."""
        # The endpoint must bind under a short root (sun_path cap). The daemon
        # derives its hot-keys store as a sibling of the socket
        # (``default_hot_keys_path``), so the seed file has to live in the same
        # short dir. The credential watch path is passed explicitly, so it can
        # stay on tmp_path.
        socket_path = short_sock_dir / "gw.sock"
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        hot_keys_path = short_sock_dir / "hot-keys.json"
        now = time.time()
        hot_keys_path.write_text(
            json.dumps(
                {
                    "keys": [
                        {
                            "register": _register_frame(server_name="hot-one"),
                            "hits": 9,
                            "last_seen": now,
                        },
                        {
                            "register": _register_frame(server_name="hot-two"),
                            "hits": 4,
                            "last_seen": now,
                        },
                    ],
                    "totals": {"hits": 3, "misses": 1},
                }
            ),
            encoding="utf-8",
        )
        credential_path = tmp_path / "creds.json"
        credential_path.write_text("{}", encoding="utf-8")

        warmed: list[str] = []
        first_warm = asyncio.Event()

        async def _fake_acquire(pool, pool_key, resolver, **kwargs):
            warmed.append(pool_key.server_name)
            first_warm.set()
            return _fake_backend(), True

        monkeypatch.setattr(gw, "_acquire_backend", _fake_acquire)
        audits: list[str] = []
        monkeypatch.setattr(gw, "_audit_prewarm_spawn", audits.append)

        stop_event = asyncio.Event()
        daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path,
                max_backends=2,
                idle_timeout_secs=300,
                stop_event=stop_event,
                target_resolver=_resolver,
                prewarm_count=5,
                credential_watch_paths=[credential_path],
            )
        )
        try:
            await await_until(first_warm)
            assert socket_path.exists(), "the endpoint must be bound before warming"
        finally:
            stop_event.set()
            await await_until(daemon)

        # max_backends=2 clamps prewarm_count 5 -> 1, so only the hottest key
        # is warmed and audited.
        assert warmed == ["hot-one"]
        assert audits == [_pool_label(server_name="hot-one")]
        # Clean shutdown unbinds the endpoint and flushes the hot-key tally.
        assert not socket_path.exists()
        assert hot_keys_path.exists()

    @pytest.mark.asyncio
    async def test_a_crashing_connection_handler_is_logged_and_the_daemon_keeps_serving(
        self, short_sock_dir, monkeypatch, caplog
    ):
        socket_path = short_sock_dir / "gw-crash.sock"
        handled = asyncio.Event()

        async def _explode(*args, **kwargs):
            handled.set()
            raise RuntimeError("handler blew up")

        monkeypatch.setattr(gw, "_handle_connection", _explode)

        stop_event = asyncio.Event()
        daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path,
                max_backends=2,
                idle_timeout_secs=300,
                stop_event=stop_event,
                target_resolver=_resolver,
            )
        )
        try:
            await async_wait_until(socket_path.exists)
            assert socket_path.exists(), "the daemon never bound its endpoint"
            with caplog.at_level(logging.ERROR, logger=gw.logger.name):
                _, writer = await asyncio.open_unix_connection(str(socket_path))
                writer.close()
                await await_until(handled)
                # The accept loop survives a crashing handler: a second
                # connection is still accepted.
                _, writer2 = await asyncio.open_unix_connection(str(socket_path))
                writer2.close()
                await asyncio.sleep(0.05)
        finally:
            stop_event.set()
            await await_until(daemon)

        assert any("connection handler crashed" in rec.message for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_an_abrupt_client_disconnect_is_not_logged_as_a_crash(
        self, short_sock_dir, monkeypatch, caplog
    ):
        socket_path = short_sock_dir / "gw-reset.sock"
        handled = asyncio.Event()

        async def _reset(*args, **kwargs):
            handled.set()
            raise ConnectionResetError(104, "Connection reset by peer")

        monkeypatch.setattr(gw, "_handle_connection", _reset)

        stop_event = asyncio.Event()
        daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path,
                max_backends=2,
                idle_timeout_secs=300,
                stop_event=stop_event,
                target_resolver=_resolver,
            )
        )
        try:
            await async_wait_until(socket_path.exists)
            assert socket_path.exists(), "the daemon never bound its endpoint"
            with caplog.at_level(logging.ERROR, logger=gw.logger.name):
                _, writer = await asyncio.open_unix_connection(str(socket_path))
                writer.close()
                await await_until(handled)
                # A reset peer is routine: the accept loop still serves.
                _, writer2 = await asyncio.open_unix_connection(str(socket_path))
                writer2.close()
                await asyncio.sleep(0.05)
        finally:
            stop_event.set()
            await await_until(daemon)

        assert not any("connection handler crashed" in rec.message for rec in caplog.records)

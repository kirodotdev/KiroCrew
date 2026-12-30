"""In-process functional tests for the warm-pool caller-repair recaller path.

Drives the real ``gatewayd._handle_connection`` loop with a fake backend that
records the caller passed to ``forward_from_stub`` (and a fake SEL capturing
audit events), so we verify actual loop behaviour AND the audit trail:

* a key-less register leaves forwarded calls caller-less, and a ``recaller``
  frame flips the injected caller to the real session (emitting an ``allowed``
  audit),
* a connection that already carries a session identity REJECTS a recaller
  claiming a different session (deny-by-default pivot; ``denied`` audit), and
* an empty/malformed recaller is ignored (``denied`` audit) — all recaller
  outcomes land on the SEL trail.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import socketsec
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def _register(session_key: str) -> dict[str, Any]:
    return {
        "type": "register",
        "stub_uuid": "rc-stub-0001",
        "server_name": "echo-mcp",
        "agent_name": "rc-agent",
        "command_args_hash": "0" * 64,
        "effective_env_hash": "1" * 64,
        "work_dir": "/tmp",
        "binary_version": "deadbeef",
        "os_uid": 1000,
        "sandbox_mode": "standard",
        "autoapprove_set_hash": "2" * 64,
        "approval_mode": "interactive",
        "trust_all_tools": False,
        "channel_id": "C_RC",
        "config_snapshot_hash": "3" * 64,
        "session_key": session_key,
        "session_type": "unknown" if not session_key else "dashboard",
        "principal_id": "",
    }


_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x"}}


class _FakeReader:
    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self._q = [(json.dumps(f) + "\n").encode() for f in frames]

    async def readuntil(self, sep: bytes = b"\n") -> bytes:
        if not self._q:
            raise asyncio.IncompleteReadError(b"", None)
        return self._q.pop(0)


class _FakeWriter:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def write(self, _b: bytes) -> None:
        self.frames.extend(json.loads(line) for line in _b.decode().splitlines() if line)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False

    def get_extra_info(self, _name: str, default: Any = None) -> Any:
        return default


class _FakeBackend:
    supports_caller_identity = True
    control_plane = False
    quarantined = False
    # What ``launch.bound_to_owner_port`` reads before each forward: a backend
    # bound to no owner port, which no announce in these tests replaces.
    pool_key = SimpleNamespace(server_name="")
    owner_port = 0

    def __init__(self) -> None:
        self.callers: list[Any] = []
        self._pending_requests: dict = {}

    async def attach_stub(self, _uuid: str, *, agent: str = "") -> "asyncio.Queue[bytes]":
        return asyncio.Queue()

    async def detach_stub(self, _uuid: str) -> int:
        return 0

    async def cancel_in_flight_for_stub(self, _stub_uuid: str) -> list[str]:
        return []

    async def recycle_if_idle(self) -> bool:
        return False

    async def forward_from_stub(
        self,
        _uuid: str,
        _msg: dict,
        caller: Any = None,
        tenant_nonce: str = "",
        admitted: Any = None,
    ) -> None:
        self.callers.append(caller)


class _FakePool:
    """Minimal pool double: the fork's lazy-spawn attach releases its hand-out
    reservation via ``pool.unreserve`` in a ``finally`` (absent upstream at this
    commit), so a bare ``object()`` would raise AttributeError. Nothing else on
    the pool is reached (hot_keys=None skips ``pool.get``)."""

    dropped_servers: frozenset[str] = frozenset()

    def unreserve(self, _key: object) -> None:
        pass


def _attest_walk(monkeypatch: pytest.MonkeyPatch, *keys: str) -> None:
    """The kernel reports a peer pid and gatewayd's own walk from it resolves
    *keys* in turn (the last one repeats): the register-time walk first, then
    the one a recaller frame triggers."""
    answers = list(keys)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _writer: 8001)
    monkeypatch.setattr(
        gw,
        "_resolve_peer_identity",
        lambda _pid: (answers.pop(0) if len(answers) > 1 else answers[0], [8001]),
    )


def _rekey_events(sel_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """SEL events for the caller-rekey permission decision (accept + reject),
    excluding the register-time ``mcp-gateway.connect`` accept."""
    return [e for e in sel_calls if e.get("operation") == "mcp-gateway.caller-rekey"]


async def _run(
    frames: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    writer: _FakeWriter | None = None,
) -> tuple[_FakeBackend, list[dict[str, Any]]]:
    monkeypatch.setattr(socketsec, "PEER_IDENTITY_SUPPORTED", True)
    monkeypatch.setattr(
        socketsec,
        "check_peer_is_self",
        lambda _w: socketsec.PeerCredResult.MATCH,
    )
    monkeypatch.setattr(socketsec, "socket_owner_only", lambda _path: True)
    fake_backend = _FakeBackend()
    sel_calls: list[dict[str, Any]] = []

    class _FakeSEL:
        def log_api_access(self, **kwargs: Any) -> None:
            sel_calls.append(kwargs)

    async def _fake_acquire(_pool: Any, _key: Any, _resolver: Any, **_kw: Any):
        return fake_backend, True

    async def _fake_drain(_inbox: Any, _writer: Any, _stub_uuid: str = "") -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(gw, "SecurityEventLog", _FakeSEL)
    monkeypatch.setattr(gw, "_acquire_backend", _fake_acquire)
    monkeypatch.setattr(gw, "_drain_inbox_to_stub", _fake_drain)

    await finished(
        gw._handle_connection(
            _FakeReader(frames),
            writer or _FakeWriter(),
            pool=_FakePool(),
            resolver=object(),
            socket_path=Path("/tmp/rc.sock"),
            hot_keys=None,
        ),
        "the gateway connection handler draining the fake reader",
    )
    return fake_backend, sel_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["tools/list", "tools/call"])
async def test_an_unowned_legacy_v1_caller_keeps_working_without_a_proof(monkeypatch, method):
    _attest_walk(monkeypatch, "dashboard:global")
    backend, _audit = await _run(
        [_register("dashboard:global"), {**_CALL, "method": method}], monkeypatch
    )
    assert backend.callers[0].session_key == "dashboard:global"


@pytest.mark.asyncio
async def test_recaller_flips_injected_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """Key-less register → forwarded call has caller=None; after a recaller the
    next forwarded call carries the real identity, emitting an 'allowed' audit.
    The recaller's key is adopted because gatewayd's own peer walk now resolves
    it (the mapping appeared after register)."""
    _attest_walk(monkeypatch, "", "dashboard:chat-RC-1")
    fb, sel = await _run(
        [
            _register(""),
            _CALL,
            {
                "type": "recaller",
                "session_key": "dashboard:chat-RC-1",
                "session_type": "dashboard",
                "principal_id": "rc",
                "channel_id": "C_RC",
            },
            _CALL,
            {"type": "unregister"},
        ],
        monkeypatch,
    )
    assert len(fb.callers) == 2, fb.callers
    before, after = fb.callers
    assert before is None
    assert after is not None and after.session_key == "dashboard:chat-RC-1"
    rekey = _rekey_events(sel)
    assert len(rekey) == 1 and rekey[0]["outcome"] == "allowed"
    assert rekey[0]["caller"] == "dashboard:chat-RC-1"


@pytest.mark.asyncio
async def test_recaller_denied_when_caller_already_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deny-by-default: a connection that already has a session identity rejects
    a recaller claiming a DIFFERENT session (no pivot). Every forward keeps the
    original identity and a 'denied' SEL event is emitted."""
    _attest_walk(monkeypatch, "dashboard:orig-1")
    fb, sel = await _run(
        [
            _register("dashboard:orig-1"),
            _CALL,
            {
                "type": "recaller",
                "session_key": "dashboard:evil-2",
                "session_type": "dashboard",
                "principal_id": "x",
                "channel_id": "C_RC",
            },
            _CALL,
            {"type": "unregister"},
        ],
        monkeypatch,
    )
    assert len(fb.callers) == 2, fb.callers
    for c in fb.callers:
        assert c is not None and c.session_key == "dashboard:orig-1", fb.callers
    rekey = _rekey_events(sel)
    assert len(rekey) == 1 and rekey[0]["outcome"] == "denied"
    assert "dashboard:evil-2" in rekey[0]["error"]


@pytest.mark.asyncio
async def test_recaller_malformed_key_ignored_and_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty/malformed recaller is ignored (caller stays key-less) and the
    rejection is audited — all recaller outcomes hit the SEL trail."""
    fb, sel = await _run(
        [
            _register(""),
            {"type": "recaller", "session_key": ""},
            _CALL,
            {"type": "unregister"},
        ],
        monkeypatch,
    )
    assert fb.callers == [None], fb.callers
    rekey = _rekey_events(sel)
    assert len(rekey) == 1 and rekey[0]["outcome"] == "denied"
    assert "empty/malformed" in rekey[0]["error"]


# --- Warm-pool recaller frame contract -------------------------------------


def test_caller_from_register_parses_recaller_frame() -> None:
    """The warm-pool ``recaller`` frame reuses the Register caller wire shape,
    so ``_caller_from_register`` must parse it in both the flat and nested
    forms and — critically — return ``None`` for an empty/missing session_key
    so a bogus recaller can never clobber a good caller in
    ``_handle_connection``."""
    from kiro_crew.mcp_gateway.gatewayd import _caller_from_register

    # Flat shape — exactly what stub._recaller_loop emits.
    flat = {
        "type": "recaller",
        "session_key": "dashboard:chat-5-9",
        "session_type": "dashboard",
        "principal_id": "alice",
        "channel_id": "C1",
    }
    ctx = _caller_from_register(flat)
    assert ctx is not None
    assert ctx.session_key == "dashboard:chat-5-9"
    assert ctx.channel_id == "C1"
    assert ctx.from_gateway is True

    # Nested caller dict is also accepted (parity with Register).
    nested = {
        "type": "recaller",
        "caller": {
            "session_key": "cron:job-7",
            "session_type": "cron",
            "principal_id": "",
            "channel_id": "",
        },
    }
    ctx2 = _caller_from_register(nested)
    assert ctx2 is not None
    assert ctx2.session_key == "cron:job-7"
    assert ctx2.session_type == "cron"

    # Empty / missing session_key → None (the no-clobber guard).
    assert _caller_from_register({"type": "recaller"}) is None
    assert _caller_from_register({"type": "recaller", "session_key": ""}) is None


def test_caller_rekey_emits_sel_audit_event(monkeypatch: "pytest.MonkeyPatch") -> None:
    """The mid-connection caller re-bind (recaller) is a security-relevant
    authorization change, so it MUST emit a SEL audit event — mirroring the
    register-time accept audit. Verify _audit_caller_rekey records the
    identity transition via SecurityEventLog.log_api_access."""
    from kiro_crew.mcp_gateway import gatewayd as gw

    calls: list[dict[str, Any]] = []

    class _FakeSEL:
        def log_api_access(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(gw, "SecurityEventLog", _FakeSEL)
    gw._audit_caller_rekey("dashboard:chat-QA-1", "kirocrew:kirocrew-core")

    assert len(calls) == 1
    ev = calls[0]
    assert ev["caller"] == "dashboard:chat-QA-1"
    assert ev["operation"] == "mcp-gateway.caller-rekey"
    assert ev["outcome"] == "allowed"
    assert ev["source"] == "gateway"
    assert ev["resources"] == "kirocrew:kirocrew-core"


def test_recaller_rejected_emits_denied_sel_audit_event(monkeypatch: "pytest.MonkeyPatch") -> None:
    """A rejected recaller pivot (connection already identified) is a
    security-relevant permission decision, so it MUST emit a denied SEL audit
    event capturing the attempted target — mirroring _audit_peer_denied."""
    from kiro_crew.mcp_gateway import gatewayd as gw

    calls: list[dict[str, Any]] = []

    class _FakeSEL:
        def log_api_access(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(gw, "SecurityEventLog", _FakeSEL)
    gw._audit_recaller_rejected(
        "dashboard:orig-1",
        "kirocrew:kirocrew-core",
        "recaller pivot attempt to session_key=dashboard:evil-2",
    )

    assert len(calls) == 1
    ev = calls[0]
    assert ev["caller"] == "dashboard:orig-1"
    assert ev["operation"] == "mcp-gateway.caller-rekey"
    assert ev["outcome"] == "denied"
    assert ev["source"] == "gateway"
    assert ev["resources"] == "kirocrew:kirocrew-core"
    assert ev["error"] == "recaller pivot attempt to session_key=dashboard:evil-2"

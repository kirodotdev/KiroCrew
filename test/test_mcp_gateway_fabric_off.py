"""With the runtime fabric off, the MCP gateway behaves as main does.

Each case pins main's (MAIN_BASE) answer off: no caller origin on the wire, the
oldest binding dropped past the bound with main's log lines, main's claim-table
loops, a fresh /proc walk, ``select`` at every wait, the record written in place,
and no fabric module loaded by the daemon. The fabric's own answers are pinned in
their own test files, with the switch on.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_caller import CallerContext, build_caller_meta
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import footprint, footprint_probe
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_register
from kiro_crew.mcp_gateway.daemon import identity
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.fixture(autouse=True)
def _off(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _gone_pid() -> int:
    return 2**22 + 12345  # past pid_max on Linux and macOS


def test_a_foreground_stubs_calls_carry_no_origin() -> None:
    register = {
        "session_key": "dashboard:c1",
        "start_priority": StartPriority.FOREGROUND.value,
        "origin": "conductor",
    }
    caller = identity._caller_from_register(register)
    assert caller is not None and caller.origin == ""
    assert "origin" not in json.dumps(build_caller_meta(caller))


def test_a_stubs_register_frame_carries_no_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.call_origin import ORIGIN_ENV

    monkeypatch.setenv(ORIGIN_ENV, "conductor")
    args = stub_mod._parse_args(
        [
            "--server",
            "echo-mcp",
            "--agent",
            "cp-agent",
            "--target-command",
            "/bin/true",
            "--work-dir",
            "/tmp",
        ]
    )
    payload = stub_register.build_register_payload(args)
    assert "origin" not in payload
    assert os.environ.get(ORIGIN_ENV) == "conductor"  # main never reads it


def test_past_the_bound_the_oldest_token_binding_goes_live_or_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(identity, "_TOKEN_BINDINGS", OrderedDict())
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 2)
    me = os.getpid()
    for token, pid in (("k1", me), ("k2", _gone_pid()), ("k3", me)):
        identity._bind_token(token, CallerContext(session_key=token), pid)
    assert list(identity._TOKEN_BINDINGS) == ["k2", "k3"]


def test_past_the_bound_with_every_agent_binding_live_the_oldest_goes_with_mains_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(identity, "_AGENT_BINDINGS", OrderedDict())
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 2)
    me = os.getpid()
    with caplog.at_level(logging.WARNING):
        for token in ("a1", "a2", "a3"):
            identity._bind_agents(token, frozenset({"x"}), me)
    assert list(identity._AGENT_BINDINGS) == ["a2", "a3"]
    assert (
        sum(
            r.name == identity.logger.name and "evicted the oldest binding" in r.getMessage()
            for r in caplog.records
        )
        == 1
    )


def test_the_claim_table_drops_a_dead_entry_at_once_and_logs_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", OrderedDict())
    monkeypatch.setattr(claim_mod, "MAX_SESSION_BINDINGS", 2)
    me = os.getpid()
    with caplog.at_level(logging.WARNING):
        for token, pid in (("b1", me), ("b2", me), ("b3", me), ("b4", _gone_pid()), ("b5", me)):
            claim_mod._remember_claim(token, {"pid": pid})
    assert list(claim_mod._SENT_CLAIMS) == ["b1", "b2", "b3", "b5"]
    assert not [r for r in caplog.records if "claim cache" in r.getMessage()]


def test_an_agent_binding_table_full_of_live_entries_warns_on_every_insert(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(claim_mod, "_BOUND_AGENTS", OrderedDict())
    monkeypatch.setattr(claim_mod, "MAX_SESSION_BINDINGS", 1)
    me = os.getpid()
    with caplog.at_level(logging.WARNING):
        for token in ("c1", "c2", "c3"):
            claim_mod._BOUND_AGENTS[token] = (me, None, frozenset())
            claim_mod._evict_dead_bindings_over_cap()
    assert (
        sum(
            r.name == claim_mod.logger.name and "agent-binding cache holds" in r.getMessage()
            for r in caplog.records
        )
        == 2
    )


@pytest.mark.asyncio
async def test_a_failed_claim_push_names_mains_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _refused(*_a, **_k):
        raise OSError("refused")

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _refused)
    with caplog.at_level(logging.WARNING):
        ok = await claim_mod.send_claim("/nonexistent.sock", 1234, "s", stub_session_token="t")
    assert ok is False
    assert any("recaller fallback still applies" in r.getMessage() for r in caplog.records)


def test_the_footprint_walks_proc_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    walked: list[object] = []
    monkeypatch.setattr(
        platform_compat, "proc_child_map", lambda proc_root=None: walked.append(proc_root)
    )
    assert footprint.measure([], {}, proc_root=Path("/nonexistent")) is None
    assert walked == [Path("/nonexistent")]


def test_the_probe_waits_with_select(monkeypatch: pytest.MonkeyPatch) -> None:
    import select

    seen: list[list[int]] = []
    monkeypatch.setattr(select, "select", lambda r, w, x, t: (seen.append(r), ([], [], []))[1])
    read_fd, write_fd = os.pipe()
    try:
        assert footprint_probe._read_line(read_fd, 10**12, bytearray()) is None
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert seen == [[read_fd]]


@pytest.mark.skipif(sys.platform == "win32", reason="the daemon is unix-only here")
def test_the_daemon_loads_no_fabric_module_off(tmp_path: Path) -> None:
    fabric = [
        "kiro_crew.call_origin",
        "kiro_crew.mcp_gateway.claim_fabric",
        "kiro_crew.mcp_gateway.gatewayd_fabric",
        "kiro_crew.mcp_gateway.http_front",
        "kiro_crew.mcp_gateway.http_listener",
        "kiro_crew.mcp_gateway.http_per_chat",
        "kiro_crew.mcp_gateway.http_session",
        "kiro_crew.mcp_gateway.live_bound",
        "kiro_crew.mcp_gateway.per_chat_copy",
        "kiro_crew.mcp_gateway.per_chat_record",
        "kiro_crew.mcp_gateway.identity_fabric",
        "kiro_crew.platform_compat_fdwait",
        "kiro_crew.proc_walk_shared",
    ]
    code = (
        "import sys, json, kiro_crew.mcp_gateway.gatewayd, kiro_crew.mcp_gateway.manager\n"
        f"print(json.dumps(sorted(m for m in {fabric!r} if m in sys.modules)))\n"
    )
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path),
        "KIROCREW_RUNTIME_FABRIC": "0",
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


def _plant(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: object) -> list[tuple]:
    """Stand recorders in for fabric module *name*'s *attrs*; returns what they were asked.

    An off seam never reaches them; a seam that read the switch as on would. A module
    main does not have is skipped (nothing there could be asked).
    """
    import importlib

    try:
        module = importlib.import_module(f"kiro_crew.mcp_gateway.{name}")
    except ImportError:
        return []
    calls: list[tuple] = []
    for attr, value in attrs.items():

        def record(*a: object, _attr: str = attr, _value: object = value, **_k: object) -> object:
            calls.append((_attr, a))
            return _value

        monkeypatch.setattr(module, attr, record, raising=False)
    return calls


def test_the_automatic_process_ceiling_is_mains_memory_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_gateway import host_budget

    try:
        from kiro_crew import limits_off
    except ImportError:  # main has no lifts
        pass
    else:  # the lift the fabric's on answer would take; an off seam never asks
        monkeypatch.setattr(limits_off, "lifted", lambda _name: True)

    def procs(memory_mb: float | None, max_backends: int = 8) -> int:
        return host_budget.resolve_limits(
            max_procs=0, max_rss_mb=0, max_fds=0, memory_mb=memory_mb, max_backends=max_backends
        ).max_procs

    # MAIN_BASE: memory // 150 MB, never below 16 nor the pool ceiling.
    assert (procs(4096), procs(None), procs(1024), procs(1024, max_backends=20)) == (27, 16, 16, 20)


def test_the_daemon_spawn_holds_no_http_socket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio
    import types

    from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec

    listener = _plant(
        monkeypatch,
        "http_listener",
        spawn_args=(["--http-listen-fd", "9"], (9,)),
        note_spawned=None,
    )
    seen: list[tuple] = []

    async def _spawn(*argv: str, **kwargs: object) -> object:
        seen.append((argv, kwargs))
        return types.SimpleNamespace(pid=UNALLOCATABLE_PID)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
    manager = GatewayManager(GatewaySpec(socket_path=tmp_path / "gateway.sock"))
    monkeypatch.setattr(manager, "_gatewayd_log_path", lambda: tmp_path / "logs" / "gw.stdout")
    monkeypatch.setattr(manager, "_credential_watch_paths", lambda: [])
    monkeypatch.setattr(manager, "_schedule_binding_replay", lambda: None)
    asyncio.run(manager._spawn_once())
    [(argv, kwargs)] = seen
    assert "--http-listen-fd" not in argv
    assert kwargs.get("pass_fds", ()) == ()
    assert listener == []


@pytest.mark.asyncio
async def test_the_restart_replay_sends_claims_then_bindings_and_no_regrant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import types

    from kiro_crew.mcp_gateway.manager import GatewayManager

    sent: list[tuple] = []

    async def _claims(*a: object) -> int:
        sent.append(("claims", a))
        return 0

    async def _bindings(*a: object) -> int:
        sent.append(("bindings", a))
        return 0

    async def _regrant(*a: object) -> None:
        sent.append(("regrant", a))

    async def _ready(*_a: object) -> bool:
        return True

    _plant(monkeypatch, "http_session", claim_may_wait=False)
    _plant(monkeypatch, "http_listener", serving_daemon=None)
    if "kiro_crew.mcp_gateway.http_session" in sys.modules:
        monkeypatch.setattr(
            sys.modules["kiro_crew.mcp_gateway.http_session"], "regrant_after_restart", _regrant
        )
    monkeypatch.setattr(claim_mod, "replay_claims", _claims)
    monkeypatch.setattr(claim_mod, "replay_agent_bindings", _bindings)
    sock = str(tmp_path / "gateway.sock")
    me = types.SimpleNamespace(
        _spec=types.SimpleNamespace(socket_path=sock), _wait_for_socket=_ready
    )
    await GatewayManager._replay_bindings_when_ready(me)
    if hasattr(GatewayManager, "_reconcile_http_grants"):
        await GatewayManager._reconcile_http_grants(me, {"pid": 4242})
    assert sent == [("claims", (sock,)), ("bindings", (sock,))]


_UNIT_A = "kirocrew-pc-0123456789abcdef.scope"
_UNIT_B = "kirocrew-pc-fedcba9876543210.scope"


def _scope_stops(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record main's scope stop off; the copy's own stop must never be asked."""
    from kiro_crew import session_scope_reap

    seen: list[str] = []

    def _stop(unit: str) -> bool:
        seen.append(unit)
        return True

    monkeypatch.setattr(session_scope_reap, "_systemctl_stop", _stop)
    assert _plant(monkeypatch, "per_chat_copy", stop_scope=True) == []
    return seen


@pytest.mark.asyncio
async def test_a_reap_stops_the_copy_scopes_an_on_record_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An on daemon that died leaves its copies' scopes; off stops them before the unlink."""
    from kiro_crew.mcp_gateway import backend_record

    stops = _scope_stops(monkeypatch)
    record = tmp_path / ".backends"
    record.write_text(f"{_gone_pid()} s1 {_UNIT_A}\n- - {_UNIT_B}\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend_record"):
        await backend_record.reap(record, reason="test")
    assert stops == [_UNIT_A, _UNIT_B]
    assert not record.exists()
    assert "stopped 2 of 2 per-chat copy scope(s)" in caplog.text


@pytest.mark.asyncio
async def test_a_main_shaped_record_reaps_as_main_does(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Every record main writes: no stop is asked, no scope module is loaded, main's line only."""
    import kiro_crew
    from kiro_crew.mcp_gateway import backend_record

    # Unloaded, so an import of main's scope module (the only way to a stop) shows.
    monkeypatch.delitem(sys.modules, "kiro_crew.session_scope_reap", raising=False)
    monkeypatch.delattr(kiro_crew, "session_scope_reap", raising=False)
    copy_stops = _plant(monkeypatch, "per_chat_copy", stop_scope=True)
    record = tmp_path / ".backends"
    record.write_text(f"{_gone_pid()} s1\n{_gone_pid() + 1} s2\n333\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend_record"):
        assert await backend_record.reap(record, reason="test") == 0
    assert not record.exists()
    assert "kiro_crew.session_scope_reap" not in sys.modules and copy_stops == []
    # Main's one summary line (MAIN_BASE), nothing else.
    said = [r.getMessage() for r in caplog.records if r.name == backend_record.logger.name]
    assert [line.split(" from ")[0] for line in said if str(record) in line] == [
        "mcp-gateway: reaped 0 orphaned backend tree(s)"
    ]


@pytest.mark.asyncio
async def test_a_reap_stops_no_row_that_is_not_a_copy_scope_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.mcp_gateway import backend_record

    stops = _scope_stops(monkeypatch)
    record = tmp_path / ".backends"
    record.write_text(
        "- - kirocrew-rt-0123456789abcdef.scope\n"
        f"- - /run/user/1/{_UNIT_A}\n"
        f"- - --user={_UNIT_A}\n"
        f"- - -{_UNIT_A}\n"
        "- - --all\n"
        "- - kirocrew-pc-0123456789ABCDEF.scope\n"
        "- - kirocrew-pc-0123456789abcde.scope\n"
        f"- - {_UNIT_A};true\n",
        encoding="utf-8",
    )
    await backend_record.reap(record, reason="test")
    assert stops == []
    assert not record.exists()


@pytest.mark.asyncio
async def test_an_abort_with_a_session_token_cancels_every_stub_under_the_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    from kiro_crew.mcp_gateway import gatewayd
    from kiro_crew.mcp_gateway.daemon import control

    class _Conn:
        def __init__(self, stub_uuid: str, stub_session_token: str) -> None:
            self.stub_uuid, self.stub_session_token = stub_uuid, stub_session_token

    conn = _Conn

    cancelled: list[str] = []

    async def _cancel(stub_uuid: str) -> list[str]:
        cancelled.append(stub_uuid)
        return [stub_uuid]

    pool = types.SimpleNamespace(
        all_backends=lambda: [types.SimpleNamespace(cancel_in_flight_for_stub=_cancel)]
    )
    monkeypatch.setattr(control, "_CONN_INDEX", {4242: {conn("a", "tok-a"), conn("b", "tok-b")}})
    monkeypatch.setattr(gatewayd, "_audit_abort_applied", lambda *a: None)
    frame = {"type": "abort", "pids": [4242], "stub_session_token": "tok-a"}
    assert await control._apply_abort(frame, pool) == {
        "type": "aborted",
        "cancelled": 2,
        "stubs": 2,
    }
    assert sorted(cancelled) == ["a", "b"]


@pytest.mark.asyncio
async def test_an_owner_sent_register_names_no_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from kiro_crew.mcp_gateway import gatewayd

    async def _owner(_writer: object) -> bool:
        return True

    monkeypatch.setattr(identity, "_sent_by_owner", _owner)
    monkeypatch.setattr(identity.socketsec, "get_peer_pid", lambda _w: None)
    monkeypatch.setattr(gatewayd, "_conn_index_add", lambda _c: None)
    register = {
        "session_key": "dashboard:c1",
        "start_priority": StartPriority.FOREGROUND.value,
        "origin": "conductor",
    }
    conn = await identity._resolve_register_identity(register, MagicMock(), "stub-1", MagicMock())
    assert conn.caller is not None and conn.caller.session_key == "dashboard:c1"
    assert getattr(conn.caller, "origin", "") == ""  # main's CallerContext has no origin


@pytest.mark.asyncio
async def test_the_idle_sweep_stops_no_per_chat_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import types

    from kiro_crew.mcp_gateway.daemon import sweepers

    copies = _plant(monkeypatch, "http_per_chat", stop_idle_copies=None)
    stop = asyncio.Event()

    async def _evict(*_a: object, **_k: object) -> int:
        stop.set()
        return 0

    pool = types.SimpleNamespace(evict_idle=_evict)
    await asyncio.wait_for(sweepers._idle_sweeper(pool, 60, 0.001, stop), timeout=30)
    assert copies == []


def test_the_drain_waits_only_on_mains_four_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from kiro_crew.mcp_gateway import gatewayd

    _plant(monkeypatch, "gatewayd_fabric", calls_in_flight=1)
    monkeypatch.setattr(gatewayd, "_active_stub_writes", 0)
    pool = types.SimpleNamespace(all_backends=lambda: [])
    assert gatewayd._has_outstanding_work(pool) is False

"""With the runtime fabric off, the MCP gateway behaves as main does.

Each case pins main's (41b3bb88f3c) answer off: no caller origin on the wire, the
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

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.fixture(autouse=True)
def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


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
    assert sum("evicted the oldest binding" in r.getMessage() for r in caplog.records) == 1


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
    assert sum("agent-binding cache holds" in r.getMessage() for r in caplog.records) == 2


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
        "kiro_crew.mcp_gateway.daemon.identity_fabric",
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
        timeout=120,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []

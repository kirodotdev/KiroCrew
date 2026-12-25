"""gatewayd's per-session tables keep a live session's entry past their bound.

With the runtime fabric on, that is. With it off, no table holds more than its bound,
as on main: once the gone entries are dropped the oldest goes, live or not.

The folder table and the token table each hold 512 entries. Past that, only an
entry whose runtime is gone is dropped (``live_bound``): a session in a long turn
keeps its folder and its binding however many other sessions claimed meanwhile.
A pid whose start id differs from the recorded one is a gone runtime too (reused).
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path

import pytest
from mcp_gateway_backend_coverage_helpers import _make_backend
from pid_lifecycle_helpers import reaped_pid

from kiro_crew import platform_compat
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import folder_scope, folder_scope_fabric
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import control
from kiro_crew.testing.wait import finished

ME = os.getpid()
START = platform_compat.get_process_start_id(ME)
N = 600
#: Windows can hand a reaped pid out again at once (``reaped_pid``).
_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="a reaped pid may be reused")
GIT_TOOL = {
    "name": "git_status",
    "inputSchema": {
        "type": "object",
        "properties": {"repo_path": {"type": "string"}},
        "required": ["repo_path"],
    },
}


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setattr(caller_scope, "_SHARED_ROOTS", [True])
    folder_scope.forget_session_folders()
    gw._TOKEN_BINDINGS.clear()
    yield
    folder_scope.forget_session_folders()
    gw._TOKEN_BINDINGS.clear()


def _caller(key: str) -> CallerContext:
    return CallerContext(session_key=key, from_gateway=True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_past_the_bound_a_live_sessions_call_still_lands_in_its_own_folder(tmp_path: Path):
    for n in range(N):
        folder_scope.record_session_folder(
            f"dashboard:w{n}", str(tmp_path / f"w{n}"), pid=ME, pid_start_id=START
        )
    backend = _make_backend()
    await backend.attach_stub("stub-a")
    await caller_scope.note_caller(backend, "stub-a", _caller("dashboard:w0"))
    from kiro_crew.mcp_gateway.backend import _PendingRequest

    pending = _PendingRequest(stub_uuid="stub-a", original_id=1, method="tools/list")
    caller_scope.note_tools_list(backend, pending, {"result": {"tools": [GIT_TOOL]}})
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "git_status"}}
    out = caller_scope.scope_forward(backend, "stub-a", call, _caller("dashboard:w0"))
    assert out["params"]["arguments"] == {"repo_path": str(tmp_path / "w0")}


@_POSIX
@pytest.mark.usefixtures("runtime_fabric_on")
def test_past_the_bound_a_folder_of_a_gone_runtime_is_dropped(tmp_path: Path):
    gone = reaped_pid()  # an exited child's pid
    folder_scope.record_session_folder("live-old", str(tmp_path / "l"), pid=ME, pid_start_id=START)
    folder_scope.record_session_folder("gone", str(tmp_path / "g"), pid=gone)
    folder_scope.record_session_folder("reused", str(tmp_path / "r"), pid=ME, pid_start_id="x")
    for n in range(folder_scope._MAX_SESSIONS - 1):
        folder_scope.record_session_folder(f"w{n}", str(tmp_path / f"w{n}"), pid=ME)
    assert folder_scope.session_folder("live-old") == str(tmp_path / "l")
    assert folder_scope.session_folder("gone") == ""
    assert folder_scope.session_folder("reused") == "", "a reused pid is a gone runtime"
    assert len(folder_scope._FOLDERS) == folder_scope._MAX_SESSIONS


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_full_session_table_forgets_its_oldest_gone_runtime_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No pid names no live runtime: such entries go, oldest first (``live_bound``)."""
    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    for key in ("s1", "s2", "s3", "s4"):
        folder_scope.record_session_folder(key, str(tmp_path))
    assert list(folder_scope._FOLDERS) == ["s3", "s4"]
    assert folder_scope._EVICTED[0] == 2


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_forget_drops_the_runtimes_too_so_a_later_fill_drops_nothing(tmp_path: Path) -> None:
    for key in ("g1", "g2"):
        folder_scope.record_session_folder(key, str(tmp_path))
    folder_scope.forget_session_folders()
    for n in range(514):
        folder_scope.record_session_folder(f"L{n}", str(tmp_path), pid=ME, pid_start_id=START)
    assert [len(folder_scope._FOLDERS), folder_scope._EVICTED[0]] == [514, 0]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_past_the_bound_a_live_sessions_token_binding_is_kept():
    for n in range(N):
        gw._bind_token(f"tok-{n}", CallerContext(session_key=f"s{n}"), ME, START)
    bound = gw._token_caller("tok-0", [ME], {ME: START})
    assert bound is not None and bound.session_key == "s0"
    assert len(gw._TOKEN_BINDINGS) == N


@_POSIX
@pytest.mark.usefixtures("runtime_fabric_on")
def test_past_the_bound_a_token_binding_of_a_gone_runtime_is_dropped():
    gone = reaped_pid()  # an exited child's pid
    gw._bind_token("tok-live-old", CallerContext(session_key="l"), ME, START)
    gw._bind_token("tok-gone", CallerContext(session_key="g"), gone)
    gw._bind_token("tok-reused", CallerContext(session_key="r"), ME, "not-this-process")
    for n in range(gw._MAX_TOKEN_BINDINGS - 1):
        gw._bind_token(f"tok-{n}", CallerContext(session_key=f"s{n}"), ME, START)
    assert "tok-live-old" in gw._TOKEN_BINDINGS
    assert "tok-gone" not in gw._TOKEN_BINDINGS
    assert "tok-reused" not in gw._TOKEN_BINDINGS
    assert len(gw._TOKEN_BINDINGS) == gw._MAX_TOKEN_BINDINGS


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_pass_that_drops_the_last_gone_entry_back_to_the_bound_says_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    from kiro_crew.mcp_gateway import live_bound

    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    for key in ("a", "b"):
        folder_scope.record_session_folder(key, str(tmp_path / key), pid=ME, pid_start_id=START)
    with caplog.at_level("WARNING", logger="kiro_crew.mcp_gateway.live_bound"):
        folder_scope.record_session_folder("gone", str(tmp_path / "g"), pid=0)
    assert list(folder_scope._FOLDERS) == ["a", "b"]
    assert "folder scope" not in live_bound._NEXT_PASS, "the next pass is not skipped"
    mine = [r for r in caplog.records if r.name == "kiro_crew.mcp_gateway.live_bound"]
    assert not mine, "nothing claims every runtime is live"


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_unreadable_current_start_id_keeps_a_live_sessions_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A transient /proc read failure must never drop a live session's entry."""
    from kiro_crew.mcp_gateway import live_bound

    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    monkeypatch.setattr(live_bound.platform_compat, "get_process_start_id", lambda pid: None)
    folder_scope.record_session_folder("live", str(tmp_path / "l"), pid=ME, pid_start_id="st")
    for key in ("b", "c"):
        folder_scope.record_session_folder(key, str(tmp_path / key), pid=ME, pid_start_id="st")
    assert folder_scope.session_folder("live") == str(tmp_path / "l")


@pytest.mark.usefixtures("runtime_fabric_on")
def test_at_the_hard_ceiling_a_table_stops_growing_and_keeps_the_newest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    from kiro_crew.mcp_gateway import live_bound

    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    monkeypatch.setattr(live_bound, "HARD_CEILING", 4)
    with caplog.at_level("WARNING", logger="kiro_crew.mcp_gateway.live_bound"):
        for n in range(7):
            folder_scope.record_session_folder(f"k{n}", str(tmp_path / f"k{n}"), pid=ME)
        for n in range(7):
            gw._bind_token(f"tok-{n}", CallerContext(session_key=f"s{n}"), ME, START)
    assert list(folder_scope._FOLDERS) == ["k3", "k4", "k5", "k6"]
    assert len(gw._TOKEN_BINDINGS) == 4 and "tok-6" in gw._TOKEN_BINDINGS
    ceiling = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.mcp_gateway.live_bound" and "hard ceiling" in r.getMessage()
    ]
    assert len(ceiling) == 2, "one warning per table"
    assert not any("tok-" in m or "k6" in m for m in ceiling), "no key or token is logged"


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_hard_ceiling_is_65536_and_its_drops_are_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from kiro_crew.mcp_gateway import live_bound

    assert live_bound.HARD_CEILING == 65_536
    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    monkeypatch.setattr(live_bound, "HARD_CEILING", 3)
    for n in range(5):
        folder_scope.record_session_folder(f"k{n}", str(tmp_path / f"k{n}"), pid=ME)
    assert folder_scope._EVICTED[0] == 2, "the ceiling's drops move the evicted count"


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_with_the_fabric_off_no_table_holds_more_than_its_bound(
    request,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fabric,
):
    """Every entry live, four writes over a bound of 2: off keeps the newest two in each
    of the three tables and says nothing; on keeps all four, as today."""
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.mcp_gateway import live_bound
    from kiro_crew.mcp_gateway.daemon import identity

    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 2)
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 2)
    monkeypatch.setattr(live_bound, "_OVER_LOGGED", set())
    gw._AGENT_BINDINGS.clear()
    keys = ["k0", "k1", "k2", "k3"]
    with caplog.at_level("WARNING", logger="kiro_crew.mcp_gateway.live_bound"):
        for key in keys:
            folder_scope.record_session_folder(key, str(tmp_path / key), pid=ME, pid_start_id=START)
            gw._bind_token(f"tok-{key}", CallerContext(session_key=key), ME, START)
            gw._bind_agents(f"tok-{key}", frozenset({"kirocrew"}), ME, START)
    kept = keys if fabric else keys[2:]
    assert list(folder_scope._FOLDERS) == kept
    assert list(gw._TOKEN_BINDINGS) == [f"tok-{k}" for k in kept]
    assert list(gw._AGENT_BINDINGS) == [f"tok-{k}" for k in kept]
    said = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.mcp_gateway.live_bound"]
    assert len(said) == (3 if fabric else 0), said
    assert not any("tok-" in m for m in said), "no bearer token is logged"
    gw._AGENT_BINDINGS.clear()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_trusted_claim_keys_its_folder_to_the_claiming_runtime(tmp_path: Path):
    from kiro_crew.mcp_gateway import folder_scope_fabric

    frame = {
        "type": "claim",
        "pid": 4321,
        "pid_start_id": "st",
        "caller": {"session_key": "dashboard:chat-z"},
        "work_dir": str(tmp_path),
    }
    await control._apply_claim(frame, folder_trusted=True)
    assert folder_scope._FOLDERS["dashboard:chat-z"] == str(tmp_path)
    assert folder_scope_fabric._RUNTIMES["dashboard:chat-z"] == (4321, "st")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_the_daemons_loop_a_full_table_is_probed_on_a_worker_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The loop answers every session's calls, so no write to a table probes processes
    there. The gone entries go when the thread is back, each engine probed once."""
    from kiro_crew.mcp_gateway import live_bound
    from kiro_crew.mcp_gateway.daemon import identity

    gone = 2**22 + 77
    probed: list[tuple[int, bool]] = []

    def exists(pid: int) -> bool:
        probed.append((pid, threading.current_thread() is threading.main_thread()))
        return pid != gone

    monkeypatch.setattr(live_bound.platform_compat, "pid_exists", exists)
    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 3)
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 3)
    for n, pid in enumerate([gone, gone, ME, ME, ME]):
        folder_scope.record_session_folder(f"k{n}", str(tmp_path / f"k{n}"), pid=pid)
        gw._bind_token(f"tok-{n}", CallerContext(session_key=f"k{n}"), pid)
        gw._bind_agents(f"tok-{n}", frozenset({"kirocrew"}), pid)
    # Claimed again by a live engine while the thread probes: kept.
    folder_scope.record_session_folder("k0", str(tmp_path / "k0"), pid=ME)
    await finished(asyncio.gather(*live_bound._PASSES), "the passes")
    assert not [pid for pid, on_loop in probed if on_loop]
    assert "k0" in folder_scope._FOLDERS and "k1" not in folder_scope._FOLDERS
    assert list(folder_scope._FOLDERS) == list(folder_scope_fabric._RUNTIMES)
    assert folder_scope._EVICTED[0] == 1
    assert "tok-0" not in gw._TOKEN_BINDINGS and "tok-4" in gw._TOKEN_BINDINGS
    assert "tok-0" not in gw._AGENT_BINDINGS and "tok-4" in gw._AGENT_BINDINGS
    assert [pid for pid, _ in probed].count(gone) <= 3, "once per table's pass"

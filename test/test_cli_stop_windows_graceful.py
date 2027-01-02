"""``kirocrew stop`` on Windows asks a found gateway to shut itself down before any tree kill.

Windows has no SIGTERM, and ``taskkill /T /F`` ends the gateway before its own shutdown
sequence runs, so ``_stop`` first makes the authenticated ``/api/shutdown`` request and
waits for the found pids to exit. Only a refused request, or a survivor that still
classifies as a gateway, is tree-killed. POSIX keeps its plain SIGTERM. Every seam the
stop reaches is stubbed and recorded in call order; nothing waits on real time except
the stop path's own 0.1 s exit poll after a kill.
"""

from __future__ import annotations

import os
import types

import pytest

from kiro_crew import cli_server, platform_compat
from kiro_crew.gateway_shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS


@pytest.fixture
def sel_rows(monkeypatch) -> list[str]:
    """The ``resources`` of every audit row the stop writes, in order."""
    rows: list[str] = []
    rec = types.SimpleNamespace(log_api_access=lambda **kw: rows.append(kw["resources"]))
    monkeypatch.setattr(cli_server, "sel", lambda: rec)
    return rows


def _found_gateway(monkeypatch, *, accepted: bool, alive_after: list[int]) -> list:
    """A classified gateway, pid 4242 on port 5476, found by a Windows port lookup."""
    calls: list = []

    def request(port):
        calls.append(("graceful", port))
        return accepted

    def wait(pids, timeout):
        calls.append(("wait", list(pids), timeout))
        return list(alive_after)

    monkeypatch.setattr(cli_server, "resolve_client_port", lambda p: 5476)
    monkeypatch.setattr(cli_server.service_controller, "stop_service", lambda: False)
    monkeypatch.setattr(platform_compat, "find_listening_pids", lambda port: [4242])
    monkeypatch.setattr(cli_server, "_is_kirocrew_process", lambda pid: True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_server, "_pid_exited", lambda pid: True)
    monkeypatch.setattr(cli_server, "_request_gateway_shutdown", request)
    monkeypatch.setattr(cli_server, "_wait_for_pids_exit", wait)
    monkeypatch.setattr(
        platform_compat, "kill_process_tree", lambda pid, sig, **_k: calls.append(("kill", pid))
    )
    monkeypatch.setattr(cli_server, "_stop_mcp_gateway_daemon", lambda: calls.append("daemon"))
    return calls


def _steps(calls: list) -> list[str]:
    return [c[0] if isinstance(c, tuple) else c for c in calls]


def test_an_accepted_shutdown_that_exits_in_time_is_never_tree_killed(
    monkeypatch, sel_rows, capsys
) -> None:
    calls = _found_gateway(monkeypatch, accepted=True, alive_after=[])
    cli_server._stop(None)
    assert calls == [
        ("graceful", 5476),
        ("wait", [4242], TOTAL_SHUTDOWN_BUDGET_SECS),
        "daemon",
    ]
    out = capsys.readouterr().out
    assert "Requested graceful shutdown from gateway on port 5476." in out
    assert "Terminated" not in out
    assert sel_rows == ["port=5476 via=api reason=windows_found_listener"]


def test_a_gateway_that_outlives_the_wait_is_tree_killed_after_it(
    monkeypatch, sel_rows, capsys
) -> None:
    calls = _found_gateway(monkeypatch, accepted=True, alive_after=[4242])
    cli_server._stop(None)
    assert _steps(calls) == ["graceful", "wait", "kill", "wait", "daemon"]
    assert "Terminated gateway (pid 4242)" in capsys.readouterr().out
    assert sel_rows[-1] == "pids=[4242] port=5476 via=tree_kill"


def test_a_survivor_that_is_no_longer_a_gateway_is_not_tree_killed(
    monkeypatch, sel_rows, capsys
) -> None:
    """The gateway exited and its pid now names another process: nothing is killed."""
    calls = _found_gateway(monkeypatch, accepted=True, alive_after=[4242])

    def is_gateway(pid):
        return "wait" not in _steps(calls)

    monkeypatch.setattr(cli_server, "_is_kirocrew_process", is_gateway)
    cli_server._stop(None)
    assert _steps(calls) == ["graceful", "wait", "daemon"]
    assert "process already exited" not in capsys.readouterr().out


def test_a_refused_shutdown_goes_straight_to_the_tree_kill(monkeypatch, sel_rows) -> None:
    calls = _found_gateway(monkeypatch, accepted=False, alive_after=[4242])
    cli_server._stop(None)
    assert calls == [
        ("graceful", 5476),
        ("kill", 4242),
        ("wait", [4242], TOTAL_SHUTDOWN_BUDGET_SECS),
        "daemon",
    ]
    assert sel_rows == ["pids=[4242] port=5476 via=tree_kill"]


def test_posix_signals_without_asking_the_api_first(monkeypatch, sel_rows) -> None:
    calls = _found_gateway(monkeypatch, accepted=True, alive_after=[])
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: calls.append(("signal", pid)))
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "1")
    # The made-up pid may be a real process here, and a pidfd would not go through os.kill.
    monkeypatch.setattr(platform_compat, "signal_pid_pinned", lambda *_a: False)
    cli_server._stop(None)
    # SIGTERM, then the SIGCONT that lets a suspended gateway act on it (none on a Windows host).
    signals = [("signal", 4242)] * (2 if platform_compat.IS_POSIX else 1)
    assert calls == [*signals, ("wait", [4242], TOTAL_SHUTDOWN_BUDGET_SECS), "daemon"]
    assert sel_rows == ["pids=[4242] port=5476"]


@pytest.mark.parametrize("alive_before", [True, False], ids=["alive_before", "gone_before"])
def test_a_tree_kill_that_leaves_a_descendant_running_names_it(
    monkeypatch, sel_rows, capsys, alive_before
) -> None:
    """A descendant outlived the gateway: the stop names it whether or not the gateway
    was still running when the kill began, and counts it stopped only if it was."""
    calls = _found_gateway(monkeypatch, accepted=False, alive_after=[4242])
    message = (
        "taskkill /T left the tree of pid 4242 unconfirmed: "
        "1 not confirmed gone; 1 still running [5151]"
    )

    def kill(pid, sig, **_k):
        calls.append(("kill", pid))
        raise OSError(message)

    monkeypatch.setattr(platform_compat, "kill_process_tree", kill)
    monkeypatch.setattr(
        platform_compat, "pid_exists", lambda pid: alive_before and ("kill", pid) not in calls
    )
    if alive_before:
        cli_server._stop(None)
    else:
        with pytest.raises(SystemExit) as exited:
            cli_server._stop(None)
        assert exited.value.code == 1
    out = capsys.readouterr().out
    assert message in out
    if alive_before:
        assert calls == [
            ("graceful", 5476),
            ("kill", 4242),
            ("wait", [4242], TOTAL_SHUTDOWN_BUDGET_SECS),
            "daemon",
        ]
        assert "Terminated gateway (pid 4242)" in out
        assert sel_rows == ["pids=[4242] port=5476 via=tree_kill"]
    else:
        assert calls == [("graceful", 5476), ("kill", 4242)]
        assert "Terminated gateway" not in out
        assert sel_rows == ["port=5476 reason=process_already_exited"]

"""A drifted daemon that will not stand down: main adopts it; on, only one holding the rule gate.

Main's answer to an incumbent that refuses the stand-down is to adopt it (the deliberate
fail-open in ``GatewayManager._repair_or_adopt``). With the Runtime Fabric on, a daemon
is adopted only when its pong names the switch on and the HTTP front's organization
rule gate (``http_rule.FRONT_RULE_VERSION``); any other is stopped and replaced
(``manager_http_regrant.adopt_or_restart``). One that cannot be stopped, and one another
live gateway owns, are still adopted. The stop is a fake: no process is signalled.

A restart in place keeps the gateway's pid and loses the listener its daemon serves, so on,
a daemon it left behind is stopped before the election reads it
(``manager_http_regrant.incumbent``).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock

import pytest

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import daemon_control
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_listener, http_rule
from kiro_crew.mcp_gateway import manager as mgr


def _manager(tmp_path: Path) -> mgr.GatewayManager:
    return mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock", mcp_target_env={}))


def _refusing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pong: Optional[dict[str, Any]]
) -> tuple[mgr.GatewayManager, list[str]]:
    """A manager whose incumbent refuses the stand-down and answers *pong*."""
    manager = _manager(tmp_path)
    monkeypatch.setattr(manager, "_request_stand_down", AsyncMock(return_value=mgr._REFUSED))
    monkeypatch.setattr(manager, "_ping_payload", AsyncMock(return_value=pong))
    monkeypatch.setattr(manager, "_owned_by_a_live_other", lambda p: False)
    stopped: list[str] = []
    return manager, stopped


def _stop_answers(monkeypatch: pytest.MonkeyPatch, stopped: list[str], outcome: str) -> None:
    def stop(path: Any, pong: dict[str, Any]) -> str:
        stopped.append(str(path))
        return outcome

    monkeypatch.setattr(mgr._regrant, "_stop_checked", stop)


def _old_pong(**extra: Any) -> dict[str, Any]:
    return {"type": "pong", "pid": 4242, "fingerprint": "older", **extra}


@pytest.mark.asyncio
async def test_off_a_refusing_incumbent_is_adopted_and_never_asked_or_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unset even under a run that forces the fabric on for every test.
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong())
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await manager._repair_or_adopt([], stale_code=True) == mgr._ADOPT

    manager._ping_payload.assert_not_awaited()  # type: ignore[attr-defined]
    assert stopped == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "pong",
    [
        _old_pong(),
        _old_pong(runtime_fabric=True),
        _old_pong(front_rule=1),
        _old_pong(runtime_fabric=True, front_rule=0),
    ],
    ids=["switch-off-no-gate", "switch-on-no-gate", "gate-but-switch-off", "another-gate"],
)
async def test_on_a_refusing_incumbent_without_the_gate_is_stopped_and_replaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    pong: dict[str, Any],
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, pong)
    _stop_answers(monkeypatch, stopped, "stopped")

    with caplog.at_level(logging.WARNING, logger=mgr._regrant.logger.name):
        assert await manager._repair_or_adopt([], stale_code=True) == mgr._SPAWN

    assert stopped == [str(tmp_path / "gw.sock")]
    assert any(
        "rule gate" in r.getMessage() and "stopped" in r.getMessage() for r in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_an_incumbent_that_already_left_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong())
    _stop_answers(monkeypatch, stopped, "absent")

    assert await manager._repair_or_adopt(["CORE"]) == mgr._SPAWN


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_an_incumbent_with_the_gate_is_adopted_as_main_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, stopped = _refusing(
        tmp_path,
        monkeypatch,
        _old_pong(runtime_fabric=True, front_rule=http_rule.FRONT_RULE_VERSION),
    )
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await manager._repair_or_adopt(["CORE"]) == mgr._ADOPT
    assert stopped == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("outcome", ["unverified", "unreachable", "denied"])
async def test_on_an_incumbent_that_cannot_be_stopped_is_adopted_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong())
    _stop_answers(monkeypatch, stopped, outcome)

    with caplog.at_level(logging.ERROR, logger=mgr._regrant.logger.name):
        assert await manager._repair_or_adopt([], stale_code=True) == mgr._ADOPT

    assert any("kirocrew restart" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_a_daemon_another_live_gateway_owns_is_never_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong())
    monkeypatch.setattr(manager, "_owned_by_a_live_other", lambda p: True)
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await manager._repair_or_adopt(["CORE"]) == mgr._ADOPT
    assert stopped == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_an_incumbent_that_no_longer_answers_is_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, None)
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await manager._repair_or_adopt(["CORE"]) == mgr._ADOPT
    assert stopped == []


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_daemons_pong_names_the_gate() -> None:
    pong = gw._pong_payload()
    assert pong["runtime_fabric"] is True
    assert pong["front_rule"] == http_rule.FRONT_RULE_VERSION


def test_off_the_daemons_pong_is_mains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    pong = gw._pong_payload()
    assert "runtime_fabric" not in pong and "front_rule" not in pong


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_an_incumbent_still_shutting_down_is_neither_adopted_nor_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Signalled, its lock still held: it takes no session, and a spawn would lose the lock.
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong())
    _stop_answers(monkeypatch, stopped, "draining")
    assert await manager._repair_or_adopt([], stale_code=True) == mgr._ABORT


@pytest.fixture
def daemon_process(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The process under pid 4242: what it is, when it started, what a signal does to it."""
    proc = SimpleNamespace(
        is_daemon=True, start="t1", answers="t1", alive=True, dies=True, signals=[]
    )

    def kill(pid: int, start: str, sig: int) -> bool:
        proc.signals.append((pid, start))
        proc.alive = not proc.dies
        return True

    def describe(path: Path) -> SimpleNamespace:
        named = {"fingerprint": "", "targets": (), "owner_pid": 0, "start_time": proc.answers}
        info = daemon_control.DaemonInfo(socket_path=path, pid=4242, **named)
        return SimpleNamespace(info=info, outcome="")

    compat = daemon_control.platform_compat
    monkeypatch.setattr(daemon_control, "describe_daemon_detailed", describe)
    monkeypatch.setattr(daemon_control.transport, "singleton_lock_free", lambda p: not proc.alive)
    monkeypatch.setattr(compat, "IS_WINDOWS", False)
    monkeypatch.setattr(compat, "process_start_time", lambda pid: proc.start)
    monkeypatch.setattr(compat, "pid_exists", lambda pid: proc.alive)
    monkeypatch.setattr(compat, "kill_pid_pinned", kill)
    monkeypatch.setattr(daemon_control, "_is_daemon_process", lambda pid: proc.is_daemon)
    return proc


def test_the_stop_signals_the_process_the_pong_named(tmp_path, daemon_process) -> None:
    pong = _old_pong(start_time="t1")
    assert mgr._regrant._stop_checked(tmp_path / "gw.sock", pong) == "stopped"
    assert daemon_process.signals == [(4242, "t1")]


@pytest.mark.parametrize(
    "process,pong,outcome",
    [
        ({"answers": "later"}, {"start_time": "t1"}, "absent"),
        ({"start": "later"}, {"start_time": "t1"}, "stopped"),
        ({"is_daemon": False}, {"start_time": "t1"}, "unverified"),
        ({"answers": ""}, {}, "unverified"),
    ],
    ids=["another-daemon-answers", "its-process-gone", "not-a-daemon", "names-no-start"],
)
def test_the_stop_signals_no_process_but_that_one(
    tmp_path, daemon_process, process, pong, outcome
) -> None:
    vars(daemon_process).update(process)
    assert mgr._regrant._stop_checked(tmp_path / "gw.sock", _old_pong(**pong)) == outcome
    assert daemon_process.signals == []


def test_a_daemon_that_outlives_its_stop_is_draining(tmp_path, monkeypatch, daemon_process) -> None:
    daemon_process.dies = False
    monkeypatch.setattr(daemon_control, "TOTAL_SHUTDOWN_BUDGET_SECS", 0.0)
    pong = _old_pong(start_time="t1")
    assert mgr._regrant._stop_checked(tmp_path / "gw.sock", pong) == "draining"


def _left_behind(**extra: Any) -> dict[str, Any]:
    """A healthy daemon this very pid started, as a restart in place finds it."""
    gate = http_rule.FRONT_RULE_VERSION
    named = {"owner_pid": os.getpid(), "runtime_fabric": True, "front_rule": gate}
    return _old_pong(**{**named, **extra})


@pytest.fixture
def serving(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The daemon pid this gateway handed its listener to; none after a restart in place."""
    held = {"pid": 0}
    monkeypatch.setattr(http_listener, "SUPPORTED", True)
    monkeypatch.setattr(http_listener, "serving_daemon", lambda path: held["pid"])
    return held


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on", "serving")
@pytest.mark.parametrize("outcome", ["stopped", "absent"])
async def test_on_a_daemon_from_before_a_restart_in_place_is_replaced_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, _left_behind())
    _stop_answers(monkeypatch, stopped, outcome)
    monkeypatch.setattr(manager, "_adoption_drift", lambda pong: [])
    monkeypatch.setattr(manager, "_code_drift", lambda pong: False)
    spawn = AsyncMock(return_value=None)
    monkeypatch.setattr(manager, "_spawn_and_confirm", spawn)

    assert await manager.start() is False  # the stand-in spawn serves nothing

    assert stopped == [str(tmp_path / "gw.sock")]
    spawn.assert_awaited_once()
    assert manager._adopted is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "pong,serves",
    [
        (_left_behind(), 4242),
        (_left_behind(owner_pid=0), 0),
        (_left_behind(runtime_fabric=False), 0),
    ],
    ids=["serves-this-listener", "operator-run", "switch-off-daemon"],
)
async def test_on_any_other_incumbent_is_left_to_the_election(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    serving: dict[str, int],
    pong: dict[str, Any],
    serves: int,
) -> None:
    serving["pid"] = serves
    manager, stopped = _refusing(tmp_path, monkeypatch, pong)
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await mgr._regrant.incumbent(manager) is pong
    assert stopped == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on", "serving")
@pytest.mark.parametrize("gate", ["_owned_by_a_live_other", "_orphaned"])
async def test_on_another_gateways_daemon_is_left_to_the_election(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: str
) -> None:
    pong = _left_behind()
    manager, stopped = _refusing(tmp_path, monkeypatch, pong)
    monkeypatch.setattr(manager, gate, lambda p: True)
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await mgr._regrant.incumbent(manager) is pong
    assert stopped == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on", "serving")
async def test_on_a_left_daemon_that_cannot_be_stopped_is_kept_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pong = _left_behind()
    manager, stopped = _refusing(tmp_path, monkeypatch, pong)
    _stop_answers(monkeypatch, stopped, "unverified")

    with caplog.at_level(logging.WARNING, logger=mgr._regrant.logger.name):
        assert await mgr._regrant.incumbent(manager) is pong

    assert any("HTTP listener: unverified" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.usefixtures("serving")
async def test_off_a_left_daemon_is_adopted_as_on_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    pong = _left_behind()
    manager, stopped = _refusing(tmp_path, monkeypatch, pong)
    _stop_answers(monkeypatch, stopped, "stopped")

    assert await mgr._regrant.incumbent(manager) is pong
    assert stopped == []

"""A drifted daemon that will not stand down: main adopts it; on, only one holding the rule gate.

Main's answer to an incumbent that refuses the stand-down is to adopt it (the deliberate
fail-open in ``GatewayManager._repair_or_adopt``). With the Runtime Fabric on, a daemon
is adopted only when its pong names the switch on and the HTTP front's organization
rule gate (``http_rule.FRONT_RULE_VERSION``); any other is stopped and replaced
(``manager_http_regrant.adopt_or_restart``). One that cannot be stopped, and one another
live gateway owns, are still adopted. The stop is a fake: no process is signalled.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock

import pytest

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import daemon_control
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_rule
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
    def stop(path: Any = None, **_kw: Any) -> str:
        stopped.append(str(path))
        return outcome

    monkeypatch.setattr(daemon_control, "stop_daemon", stop)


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


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("other", [{"pid": 4343}, {"start_time": "later"}, {}])
async def test_on_a_daemon_that_took_the_socket_since_is_not_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: dict[str, Any]
) -> None:
    manager, stopped = _refusing(tmp_path, monkeypatch, _old_pong(start_time="t1"))
    _stop_answers(monkeypatch, stopped, "stopped")
    now = {"pid": 4242, "start_time": "t1", **other}
    info = daemon_control.DaemonInfo(
        tmp_path / "gw.sock", now["pid"], 7, "f", (), now["start_time"]
    )
    probe = SimpleNamespace(info=info)
    monkeypatch.setattr(daemon_control, "describe_daemon_detailed", lambda path: probe)
    assert await manager._repair_or_adopt([], stale_code=True) == mgr._SPAWN
    assert bool(stopped) is not bool(other)

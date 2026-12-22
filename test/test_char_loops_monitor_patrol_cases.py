"""Characterization: monitor_watch and patrol cases the event-routing matrix found unpinned.

Event-routing plan, Phase 0 (matrix ``loops.md``, sections MO and PA). Each test pins
TODAY's behaviour of one ``MISSING`` row; its docstring starts with the row id.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
from conductor_wake_helpers import _isolated_home  # noqa: F401 -- autouse isolation
from conductor_wake_helpers import CONDUCTOR, LOOP_ID, WORKER, _bind, _fire, _Loop, _Svc
from crew_pause_store import isolate_pause_store
from monitor_controller_helpers import _armed, _result
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew import conductor_wake
from kiro_crew.crew_log import bus
from kiro_crew.monitoring.controller import MonitorController
from kiro_crew.monitoring.models import MonitorObservationStatus


def _work_event(board: str, item_id: str, stamp: str):
    """A ``FoldAdvanced`` for *board*'s work fold with one item that reported ``done``."""
    value = {
        "conductor": {"slot": board},
        "items": [{"item_id": item_id, "last_report_at": stamp, "status": "done", "state": "open"}],
        "omitted": 0,
    }
    return bus.FoldAdvanced(scope="slot", key=board, fold="work", revision=1, value=value, seq=1)


@pytest.mark.asyncio
async def test_a_structured_monitor_is_probed_only_by_its_own_tick(tmp_path) -> None:
    """MO-33: the controller's one public entry is ``tick``; nothing else (no event
    input) makes it probe. Arming probes nothing; one tick probes once and schedules
    the next probe one cadence later.

    Finding: ER §2 proposes that MCP Events request the same check sooner; today an
    event about the watched pull request cannot reach the controller, so the change
    is read on the next timed probe."""
    public = {
        name
        for name, member in inspect.getmembers(MonitorController, callable)
        if not name.startswith("_")
    }
    assert public == {"tick"}
    service, loop, controller = await _armed(
        tmp_path,
        result=_result(MonitorObservationStatus.PENDING),
        dispatch=lambda _loop, _envelope: None,
    )
    provider = controller._providers["github_pull_request"]
    assert provider.previous == []
    await controller.tick(loop, now=120.0)
    assert len(provider.previous) == 1
    assert loop.monitor is not None and loop.monitor.next_probe_at == 180.0
    service.stop()


def test_a_bus_event_with_no_service_loop_is_dropped_and_not_retried(monkeypatch) -> None:
    """PA-44: a work-fold event that arrives while the service has no running loop is
    dropped: nothing fires, nothing is queued, and the board's last-seen stamps stay as
    they were. The next delivered observation diffs against those stamps, so the
    worker's report still pushes once (the scheduled tick reads the ledger regardless).
    """
    import kiro_crew.autonudge as autonudge

    fired: list[tuple[str, str]] = []

    async def record(_svc, board, item_id="", **_kw):
        fired.append((board, item_id))
        return LOOP_ID

    monkeypatch.setattr(conductor_wake, "_fire", record)
    svc = _Svc(_Loop())
    assert svc._reconciler is None and svc._timers == {}  # no loop to schedule onto
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    asyncio.run(conductor_wake._observe_board(svc, CONDUCTOR, [("it_a", "t1", "done")]))
    before = dict(conductor_wake._registry.boards[CONDUCTOR])

    assert conductor_wake._observe_event(_work_event(CONDUCTOR, "it_a", "t2")) is None
    assert fired == []
    assert conductor_wake._registry.boards[CONDUCTOR] == before

    asyncio.run(conductor_wake._observe_board(svc, CONDUCTOR, [("it_a", "t2", "done")]))
    assert fired == [(CONDUCTOR, "it_a")]


def test_a_paused_conductors_report_push_still_calls_fire_now(monkeypatch, tmp_path) -> None:
    """PA-49: ``conductor_wake._fire`` reads no pause record. With the conductor's slot
    paused, a worker's report still pulls its work-ledger loop forward through
    ``fire_now``; whether a turn starts is left to the tick and the delivery path.

    Finding: the push is not pause-gated (inferred in the matrix); a router that
    refused events for a paused Bot at the source would change this."""
    from kiro_crew import crew_pause

    isolate_pause_store(monkeypatch, tmp_path / "crew-pause.json")
    _bind()
    crew_pause.pause(CONDUCTOR, [], [])
    assert crew_pause.root_paused(CONDUCTOR)
    svc = _Svc(_Loop())
    assert asyncio.run(_fire(svc, WORKER)) == LOOP_ID
    assert svc.fired == [LOOP_ID]

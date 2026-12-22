"""The owner's section-6 scenario across the parts of the routing core, all on.

Momo waits on six things at once: a 9 AM goal check (cron), CI on a PR (a PR watch),
Worker A and Worker B (their reports pull the patrol forward), Slack messages (the
channel host), and research in 30 minutes (a prompt loop). Each source is wired as
the gateway wires it: its registry over handlers, the router over the registry, the
runtime port over the watch side's ``LoopDrivesQuery``. Cancelling the PR watch must
leave every other one running, and every source must still be routed.

The other end-to-end cases have their own homes, each run in every routing row
(``routing_matrix``) or both modes (``KIROCREW_TEST_ROUTING_CORE``): the four
interaction cases (``test_watches_routing_core.py``), restart with a claim held
(``test_cron_claims_held_for_restart.py``), Stop while a message is held and the
cursor kept until taken (``test_char_inbound_channel_host_cases.py``,
``test_inbound_routing_core.py``), the one-shot kept on a refused start and no double
start under Run Now plus the timer (``test_cron_routing_core.py``).
"""

from __future__ import annotations

from typing import Any

import pytest
from test_watches_routing_core import (  # noqa: F401 -- fixtures and arms shared with the watch tests
    SLOT,
    _patrol,
    _pr_watch,
    _prompt,
    _set_mode,
    _timed,
    svc,
)

from kiro_crew import autonudge_watches, conductor_wake, routing_core
from kiro_crew.event_core import EventRouter, Outcome
from kiro_crew.event_handlers import channel_host as channel_handlers
from kiro_crew.event_handlers import cron as cron_handlers
from kiro_crew.runtime_port import Runtime
from kiro_crew.watch_queries import AutoNudgeLoopDrives


class _Job:
    def __init__(self, id: str, kind: str) -> None:
        self.id = id
        self.kind = kind


def _cron_router(runtime: Runtime, seen: list[tuple[str, bool]]) -> EventRouter:
    """The cron source, its check-in handler asking the runtime whether a loop drives."""

    async def checkin(job: Any) -> str:
        seen.append((job.id, runtime.loop_drives(SLOT)))
        return "started"

    async def other(job: Any) -> str:
        return "ran"

    registry = cron_handlers.cron_registry(
        is_stale_wake=lambda job: False,
        is_checkin=lambda job: job.kind == "checkin",
        is_crew_api_schedule=lambda job: False,
        stale_wake=other,
        checkin=checkin,
        crew_api_schedule=other,
        automation=other,
    )
    return EventRouter(registry, runtime=runtime)


def _slack_router(delivered: list[str]) -> EventRouter:
    async def direct(record: dict) -> bool:
        delivered.append(record["eventId"])
        return True

    async def never(record: dict) -> bool:
        raise AssertionError("not this binding")

    registry = channel_handlers.channel_host_registry(
        is_stop=lambda r: False,
        is_member=lambda r: False,
        is_routed=lambda r: False,
        stop=never,
        member=never,
        routed=never,
        direct=direct,
    )
    return EventRouter(registry)


def _slack(event_id: str) -> Any:
    return channel_handlers.channel_event({"eventId": event_id, "data": {"text": "hi"}})


@pytest.mark.asyncio
async def test_momo_waits_on_six_things_and_cancelling_the_pr_watch_keeps_the_rest(
    svc, monkeypatch  # noqa: F811 -- the imported fixture
) -> None:
    _set_mode(monkeypatch, "on")
    assert all(routing_core.mode(part) == "on" for part in ("cron", "channel_host", "watches"))
    await svc.start()

    runtime = Runtime(
        loop_drives=AutoNudgeLoopDrives(lambda: svc, mode=lambda: routing_core.mode("watches")),
        admission_open=lambda: True,
    )
    checkins: list[tuple[str, bool]] = []
    slack: list[str] = []
    cron_router, slack_router = _cron_router(runtime, checkins), _slack_router(slack)

    # Three watches on Momo's one session: CI on the PR, the patrol, research in 30 min.
    pr = await _pr_watch(svc)
    patrol = await _patrol(svc)
    research = await _prompt(svc, idle_secs=1800)
    assert len(autonudge_watches.find_all(svc, SLOT)) == 3
    assert _timed(svc, pr, patrol, research)

    # Worker A and Worker B report: each pulls the patrol forward, nothing else.
    pulled: list[str] = []

    async def fire_now(loop_id: str, **_kw: Any) -> bool:
        pulled.append(loop_id)
        return True

    monkeypatch.setattr(svc, "fire_now", fire_now)
    for _worker in ("A", "B"):
        await svc.fire_now(conductor_wake.work_ledger_loop_id(svc, SLOT))
    assert pulled == [patrol.id, patrol.id]

    # The 9 AM goal check and a Slack message route through their own sources.
    nine_am = cron_handlers.cron_event(_Job("goal-daily:momo", "checkin"), "scheduled")
    assert await cron_router.dispatch(nine_am) == Outcome.accepted("started")
    assert await slack_router.dispatch(_slack("msg-1")) == Outcome.accepted(True)
    assert checkins == [("goal-daily:momo", True)]  # a watch drives the session

    # Cancel the PR watch: the patrol and the research loop keep their timers.
    timers = {lp.id: svc._timers[lp.id] for lp in (patrol, research)}
    assert await svc.remove(pr.id)
    assert {lp.id for lp in autonudge_watches.find_all(svc, SLOT)} == {patrol.id, research.id}
    assert {lp.id: svc._timers[lp.id] for lp in (patrol, research)} == timers
    assert patrol.active and research.active and research.idle_secs == 1800

    # Every source still routes after the cancel.
    await svc.fire_now(conductor_wake.work_ledger_loop_id(svc, SLOT))
    assert pulled[-1] == patrol.id
    assert await cron_router.dispatch(nine_am) == Outcome.accepted("started")
    assert await slack_router.dispatch(_slack("msg-2")) == Outcome.accepted(True)
    assert slack == ["msg-1", "msg-2"]
    assert [a.binding for a in cron_router.attempts()] == ["checkin", "checkin"]
    assert all(a.outcome == "completed" for a in cron_router.attempts() + slack_router.attempts())

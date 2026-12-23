"""The cron source: its event, its four bindings, in the callback's own order.

The gateway's cron callback runs inside the run claim the timer or Run Now took.
It wraps the claimed job in :func:`cron_event` and resolves it through the
registry :func:`cron_registry` builds:

1. ``stale_wake``: the stale-field wake job;
2. ``checkin``: a Bot's managed check-in;
3. ``crew_api_schedule``: a Crew API schedule;
4. ``automation``: every other job (command, script, reminder or agent turn).

Every predicate and handler is injected by the gateway, so this module knows no
dashboard, session or Bot type. A new kind of cron job is one more
``register`` call, before ``automation``.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.event_core.adapters import CallableHandler
from kiro_crew.event_core.envelope import Event, event, occurrence_id
from kiro_crew.event_core.registry import Binding, BindingRegistry

SOURCE = "cron"
KIND_RUN = "run"

BINDING_STALE_WAKE = "stale_wake"
BINDING_CHECKIN = "checkin"
BINDING_CREW_API_SCHEDULE = "crew_api_schedule"
BINDING_AUTOMATION = "automation"

#: The payload key that carries the claimed job.
JOB = "job"

Predicate = Callable[[Any], bool]
Run = Callable[[Any], Awaitable[Any]]


def cron_event(job: Any, trigger: str = "", claimed_at: float | None = None) -> Event:
    """The envelope of one claimed run of *job* (``trigger``: manual or scheduled).

    ``resource_id`` is the job id; ``id`` is :func:`occurrence_id` of the job id and
    *claimed_at*, the stamp of this run's claim. A firing has exactly one claim and a
    retry re-enters with the same one, so a retry of the same firing keeps its id.
    Without a claim (a caller outside a run), the time this run was wrapped.
    """
    job_id = str(getattr(job, "id", ""))
    now = time.time()
    occurrence = claimed_at if isinstance(claimed_at, (int, float)) else now
    return event(
        SOURCE,
        KIND_RUN,
        occurrence_id(job_id, occurrence),
        {JOB: job, "trigger": trigger},
        occurred_at=occurrence,
        resource_id=job_id,
    )


def job_of(evt: Event) -> Any:
    return evt.payload[JOB]


def cron_registry(
    *,
    is_stale_wake: Predicate,
    is_checkin: Predicate,
    is_crew_api_schedule: Predicate,
    stale_wake: Run,
    checkin: Run,
    crew_api_schedule: Run,
    automation: Run,
) -> BindingRegistry:
    """The cron source's bindings over the gateway's own handlers."""

    def on_job(predicate: Predicate) -> Callable[[Event], bool]:
        return lambda evt: bool(predicate(job_of(evt)))

    registry = BindingRegistry(SOURCE)
    registry.register(
        Binding(
            BINDING_STALE_WAKE,
            on_job(is_stale_wake),
            CallableHandler(BINDING_STALE_WAKE, stale_wake, arg=JOB),
        )
    )
    registry.register(
        Binding(
            BINDING_CHECKIN, on_job(is_checkin), CallableHandler(BINDING_CHECKIN, checkin, arg=JOB)
        )
    )
    registry.register(
        Binding(
            BINDING_CREW_API_SCHEDULE,
            on_job(is_crew_api_schedule),
            CallableHandler(BINDING_CREW_API_SCHEDULE, crew_api_schedule, arg=JOB),
        )
    )
    registry.register(
        Binding(
            BINDING_AUTOMATION,
            lambda _evt: True,
            CallableHandler(BINDING_AUTOMATION, automation, arg=JOB),
        )
    )
    return registry


def build_for_conformance(make_run: Callable[[str], Run]) -> tuple[BindingRegistry, list[Event]]:
    """This source's registry over *make_run*'s handlers, and one event per binding.

    ``test/test_event_core_conformance.py`` holds every source module to the
    ``Handler`` and envelope contracts through this hook.
    """

    class _Job:
        def __init__(self, id: str, kind: str) -> None:
            self.id = id
            self.kind = kind

    def kind_is(kind: str) -> Predicate:
        return lambda job: getattr(job, "kind", "") == kind

    registry = cron_registry(
        is_stale_wake=kind_is(BINDING_STALE_WAKE),
        is_checkin=kind_is(BINDING_CHECKIN),
        is_crew_api_schedule=kind_is(BINDING_CREW_API_SCHEDULE),
        stale_wake=make_run(BINDING_STALE_WAKE),
        checkin=make_run(BINDING_CHECKIN),
        crew_api_schedule=make_run(BINDING_CREW_API_SCHEDULE),
        automation=make_run(BINDING_AUTOMATION),
    )
    events = [cron_event(_Job(f"job-{name}", name), "scheduled") for name in registry.names()]
    return registry, events

"""The event-routing core: envelope, outcome, registry, router, recorders, policies."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.event_core import (
    EVENT_VERSION,
    KIND_DUE,
    NO_ROUTE,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED,
    OUTCOME_FAILED,
    OUTCOME_REFUSED,
    OUTCOME_UNROUTED,
    STAGES,
    Binding,
    BindingRegistry,
    DeferWhenBusy,
    Event,
    EventRouter,
    FanoutRecorder,
    MemoryRecorder,
    Outcome,
    SkipWhenBusy,
    due,
    event,
)
from kiro_crew.event_core.adapters import CallableHandler


def _ticks():
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0
        return now[0]

    return clock


class _Fixed:
    """A handler that returns a fixed outcome and counts its calls."""

    def __init__(self, name: str, outcome: Outcome) -> None:
        self.name = name
        self.outcome = outcome
        self.calls = 0

    async def handle(self, evt, runtime) -> Outcome:
        self.calls += 1
        return self.outcome


def _router(*bindings: Binding, **kw) -> EventRouter:
    registry = BindingRegistry("test")
    for binding in bindings:
        registry.register(binding)
    return EventRouter(registry, clock=_ticks(), **kw)


def _evt(id: str = "e1", **payload) -> Event:
    return event("test", "thing", id, payload, occurred_at=1.0)


def _yes(_evt) -> bool:
    return True


# ── envelope ──


def test_an_event_carries_its_version_and_refuses_another() -> None:
    evt = _evt(x=1)
    assert evt.version == EVENT_VERSION == 1
    assert dict(evt.payload) == {"x": 1}
    with pytest.raises(TypeError):
        evt.payload["y"] = 2  # type: ignore[index]
    with pytest.raises(ValueError):
        Event(source="s", kind="k", id="i", version=EVENT_VERSION + 1)


def test_the_scheduler_event_names_only_the_schedule_and_occurrence() -> None:
    evt = due("job-1", 1700000000.0)
    assert (evt.kind, evt.id, evt.occurred_at) == (KIND_DUE, "job-1", 1700000000.0)
    assert dict(evt.payload) == {"schedule_id": "job-1", "occurrence": 1700000000.0}


# ── outcome ──


def test_unwrap_returns_the_result_reraises_the_error_and_drops_a_refusal() -> None:
    boom = RuntimeError("x")
    assert Outcome.accepted(5).unwrap() == 5
    assert Outcome.refused("no").unwrap() is None
    with pytest.raises(RuntimeError) as caught:
        Outcome.failed(boom).unwrap()
    assert caught.value is boom


# ── registry ──


def test_registering_extends_the_order_without_touching_the_router() -> None:
    a, b, c = (_Fixed(n, Outcome.accepted(n)) for n in "abc")
    registry = BindingRegistry("test")
    registry.register(Binding("a", lambda e: e.id == "1", a))
    registry.register(Binding("c", _yes, c))
    router = EventRouter(registry)
    registry.register(Binding("b", lambda e: e.id == "2", b), before="c")
    assert registry.names() == ("a", "b", "c")
    assert router.resolve(_evt("2")).name == "b"
    with pytest.raises(ValueError):
        registry.register(Binding("a", _yes, a))
    with pytest.raises(ValueError):
        registry.register(Binding("d", _yes, a), before="missing")


# ── router ──


def test_resolve_picks_the_first_match_and_runs_nothing() -> None:
    first, second = _Fixed("first", Outcome.accepted()), _Fixed("second", Outcome.accepted())
    router = _router(
        Binding("never", lambda e: False, first),
        Binding("first", lambda e: e.id.startswith("a"), first),
        Binding("second", _yes, second),
    )
    assert router.resolve(_evt("abc")).name == "first"
    assert router.resolve(_evt("xyz")).name == "second"
    assert (first.calls, second.calls) == (0, 0)
    assert router.attempts() == []


@pytest.mark.asyncio
async def test_dispatch_returns_the_handlers_outcome_and_records_every_stage() -> None:
    result = object()
    handler = _Fixed("only", Outcome.accepted(result))
    router = _router(Binding("only", _yes, handler))
    outcome = await router.dispatch(_evt("j1"), trigger="manual")
    assert outcome.unwrap() is result
    (attempt,) = router.attempts()
    assert (attempt.event_id, attempt.trigger, attempt.binding) == ("j1", "manual", "only")
    assert attempt.outcome == OUTCOME_COMPLETED
    assert list(attempt.stages) == list(STAGES)
    assert sorted(attempt.stages.values()) == list(attempt.stages.values())


@pytest.mark.asyncio
async def test_a_handler_error_comes_back_as_the_same_exception() -> None:
    boom = RuntimeError("agent failed")

    async def run(_job):
        raise boom

    router = _router(Binding("only", _yes, CallableHandler("only", run, arg="job")))
    outcome = await router.dispatch(_evt(job=1))
    assert outcome.error is boom
    assert router.attempts()[0].outcome == OUTCOME_FAILED
    with pytest.raises(RuntimeError) as caught:
        outcome.unwrap()
    assert caught.value is boom


@pytest.mark.asyncio
async def test_a_handler_that_raises_instead_of_returning_is_still_an_error_outcome() -> None:
    class Raises:
        name = "raises"

        async def handle(self, evt, runtime):
            raise ValueError("bad")

    outcome = await _router(Binding("raises", _yes, Raises())).dispatch(_evt())
    assert isinstance(outcome.error, ValueError)


@pytest.mark.asyncio
async def test_cancelling_the_caller_cancels_the_handler_and_passes_through() -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def run(_job):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    router = _router(Binding("only", _yes, CallableHandler("only", run, arg="job")))
    task = asyncio.create_task(router.dispatch(_evt(job=1)))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert router.attempts()[0].outcome == OUTCOME_CANCELLED


@pytest.mark.asyncio
@pytest.mark.parametrize("refuser", ["authorize", "guard", "handler"])
async def test_a_refusal_ends_the_attempt_and_never_tries_the_next_binding(refuser: str) -> None:
    class Refuse:
        def check(self, evt, binding: str) -> str:
            return "over budget"

    owner = _Fixed(
        "owner", Outcome.refused("wrong account") if refuser == "handler" else Outcome.accepted()
    )
    other = _Fixed("other", Outcome.accepted("ran under another account"))
    router = _router(
        Binding(
            "owner",
            _yes,
            owner,
            authorize=(lambda e: "wrong account") if refuser == "authorize" else None,
        ),
        Binding("other", _yes, other),
        guards=[Refuse()] if refuser == "guard" else [],
    )
    outcome = await router.dispatch(_evt())
    assert outcome.is_refused
    assert other.calls == 0
    assert owner.calls == (1 if refuser == "handler" else 0)
    (attempt,) = router.attempts()
    assert (attempt.binding, attempt.outcome) == ("owner", OUTCOME_REFUSED)
    assert ("accepted" in attempt.stages) is (refuser == "handler")


@pytest.mark.asyncio
async def test_no_matching_binding_is_a_refusal_named_no_route() -> None:
    router = _router(Binding("never", lambda e: False, _Fixed("never", Outcome.accepted())))
    outcome = await router.dispatch(_evt())
    assert (outcome.is_refused, outcome.reason) == (True, NO_ROUTE)
    assert router.attempts()[0].outcome == OUTCOME_UNROUTED


@pytest.mark.asyncio
async def test_attempts_go_to_the_injected_recorder_and_a_broken_one_is_ignored() -> None:
    class Broken:
        def record(self, attempt) -> None:
            raise OSError("disk full")

    injected = MemoryRecorder()
    router = _router(
        Binding("only", _yes, _Fixed("only", Outcome.accepted())),
        recorder=FanoutRecorder([Broken(), injected]),
    )
    await router.dispatch(_evt("j1"))
    assert [a.event_id for a in injected.attempts()] == ["j1"]


@pytest.mark.asyncio
async def test_the_memory_ring_is_bounded() -> None:
    from kiro_crew.event_core.recorder import ATTEMPT_HISTORY

    router = _router(Binding("only", _yes, _Fixed("only", Outcome.accepted())))
    for n in range(ATTEMPT_HISTORY + 5):
        await router.dispatch(_evt(str(n)))
    attempts = router.attempts()
    assert len(attempts) == ATTEMPT_HISTORY
    assert attempts[0].event_id == "5"


# ── shadow ──


def test_shadow_resolve_swallows_a_raising_binding_and_counts_it() -> None:
    def broken(_evt) -> bool:
        raise ValueError("bad predicate")

    router = _router(Binding("broken", broken, _Fixed("broken", Outcome.accepted())))
    reading = router.shadow_resolve(_evt())
    assert reading.picked is None
    assert router.shadow_settle(reading, "broken") is False
    stats = router.shadow_stats
    assert (stats.resolved, stats.errors, stats.mismatches) == (1, 1, 0)
    assert stats.total_ns > 0 and stats.max_ns <= stats.total_ns


def test_shadow_counts_a_disagreement_and_a_would_be_refusal() -> None:
    class Refuse:
        def check(self, evt, binding: str) -> str:
            return "over budget" if evt.id == "big" else ""

    router = _router(Binding("a", _yes, _Fixed("a", Outcome.accepted())), guards=[Refuse()])
    assert router.shadow_settle(router.shadow_resolve(_evt("small")), "a") is True
    assert router.shadow_settle(router.shadow_resolve(_evt("small")), "b") is False
    reading = router.shadow_resolve(_evt("big"))
    assert reading.refusal == "over budget"
    assert router.shadow_settle(reading, "a") is False
    assert (router.shadow_stats.resolved, router.shadow_stats.mismatches) == (3, 2)


# ── busy policies ──


def test_skip_moves_to_the_next_occurrence_and_defer_keeps_the_deadline() -> None:
    """The owner's 9:30 example: busy 9:25 to 9:35 on a 30-minute rhythm."""
    nine_thirty, nine_thirty_five = 9.5 * 3600, 9.5 * 3600 + 300
    skip = SkipWhenBusy().next_due(nine_thirty, nine_thirty_five, 1800)
    defer = DeferWhenBusy(retry_secs=10).next_due(nine_thirty, nine_thirty_five, 1800)
    assert skip == 10 * 3600  # the Heartbeat comes back at 10:00
    assert defer == nine_thirty_five + 10  # the nudge retries around 9:35:10
    assert SkipWhenBusy().next_due(100.0, 100.0, 10) == 110.0

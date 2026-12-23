"""The event-routing core: envelope, outcome, registry, router, recorders, policies."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.event_core import (
    DIAGNOSTIC_ID_MAX,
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
from kiro_crew.testing.wait import await_until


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
    assert (evt.kind, evt.resource_id, evt.occurred_at) == (KIND_DUE, "job-1", 1700000000.0)
    assert dict(evt.payload) == {"schedule_id": "job-1", "occurrence": 1700000000.0}


def test_a_firing_keeps_its_id_and_another_occurrence_gets_another() -> None:
    first, retry, later = due("job-1", 5.0), due("job-1", 5.0), due("job-1", 6.0)
    assert first.id == retry.id != later.id
    assert first.resource_id == later.resource_id == "job-1"
    assert due("job-2", 5.0).id != first.id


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


def test_matching_answers_every_match_in_order_and_resolve_the_first() -> None:
    a, b, c = (_Fixed(n, Outcome.accepted(n)) for n in "abc")
    registry = BindingRegistry("test")
    registry.register(Binding("a", _yes, a))
    registry.register(Binding("b", lambda e: e.id == "x", b))
    registry.register(Binding("c", _yes, c))
    assert [m.name for m in registry.matching(_evt("x"))] == ["a", "b", "c"]
    assert [m.name for m in registry.matching(_evt("y"))] == ["a", "c"]
    assert registry.resolve(_evt("y")).name == "a"
    assert BindingRegistry("empty").matching(_evt()) == ()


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
    await await_until(started)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert router.attempts()[0].outcome == OUTCOME_CANCELLED


@pytest.mark.asyncio
async def test_a_refusal_ends_the_attempt_and_never_tries_the_next_binding() -> None:
    owner = _Fixed("owner", Outcome.refused("wrong account"))
    other = _Fixed("other", Outcome.accepted("ran under another account"))
    router = _router(Binding("owner", _yes, owner), Binding("other", _yes, other))
    outcome = await router.dispatch(_evt())
    assert outcome.is_refused
    assert (owner.calls, other.calls) == (1, 0)
    (attempt,) = router.attempts()
    assert (attempt.binding, attempt.outcome) == ("owner", OUTCOME_REFUSED)
    assert "accepted" in attempt.stages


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


@pytest.mark.asyncio
async def test_a_second_dispatch_policy_runs_every_matching_handler() -> None:
    class RunAll:
        async def dispatch(self, matches, run) -> Outcome:
            outcome = None
            for binding in matches:
                outcome = await run(binding)
            return outcome

    a, b = _Fixed("a", Outcome.accepted("a")), _Fixed("b", Outcome.accepted("b"))
    skipped = _Fixed("skipped", Outcome.accepted())
    bindings = (
        Binding("a", _yes, a),
        Binding("skipped", lambda e: False, skipped),
        Binding("b", _yes, b),
    )
    outcome = await _router(*bindings, policy=RunAll()).dispatch(_evt())
    assert outcome.unwrap() == "b"
    assert (a.calls, b.calls, skipped.calls) == (1, 1, 0)
    first_only = _router(*bindings)
    assert (await first_only.dispatch(_evt())).unwrap() == "a"
    assert (a.calls, b.calls) == (2, 1)
    assert first_only.attempts()[0].binding == "a"


@pytest.mark.asyncio
async def test_the_first_match_asks_no_predicate_past_its_pick() -> None:
    def never_asked(_evt) -> bool:
        raise AssertionError("asked past the first match")

    router = _router(
        Binding("only", _yes, _Fixed("only", Outcome.accepted(1))),
        Binding("later", never_asked, _Fixed("later", Outcome.accepted(2))),
    )
    assert (await router.dispatch(_evt())).unwrap() == 1
    assert router.resolve(_evt()).name == "only"


@pytest.mark.asyncio
async def test_a_long_event_id_is_cut_in_the_record_and_kept_on_the_event(caplog) -> None:
    seen: list[Event] = []

    class Keep:
        name = "keep"

        async def handle(self, evt, runtime) -> Outcome:
            seen.append(evt)
            return Outcome.accepted()

    long_id = "x" * 10_000
    router = _router(Binding("keep", _yes, Keep()))
    evt = event("test", "thing", long_id, resource_id="r" * 10_000)
    with caplog.at_level("INFO", logger="kiro_crew.event_core.recorder"):
        await router.dispatch(evt)
    (attempt,) = router.attempts()
    assert attempt.event_id.startswith("x" * DIAGNOSTIC_ID_MAX)
    assert len(attempt.event_id) < DIAGNOSTIC_ID_MAX + 20
    assert attempt.event_id.endswith(f"(+{10_000 - DIAGNOSTIC_ID_MAX})")
    assert len(attempt.resource_id) < DIAGNOSTIC_ID_MAX + 20
    (line,) = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.event_core.recorder"]
    assert len(line) < 3 * DIAGNOSTIC_ID_MAX
    assert seen == [evt] and seen[0].id == long_id
    assert len(router.shadow_resolve(evt).event_id) < DIAGNOSTIC_ID_MAX + 20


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


def test_shadow_counts_a_disagreement() -> None:
    router = _router(Binding("a", _yes, _Fixed("a", Outcome.accepted())))
    assert router.shadow_settle(router.shadow_resolve(_evt("small")), "a") is True
    assert router.shadow_settle(router.shadow_resolve(_evt("small")), "b") is False
    assert (router.shadow_stats.resolved, router.shadow_stats.mismatches) == (2, 1)


# ── busy policies ──


def test_skip_moves_to_the_next_occurrence_and_defer_keeps_the_deadline() -> None:
    """The owner's 9:30 example: busy 9:25 to 9:35 on a 30-minute rhythm."""
    nine_thirty, nine_thirty_five = 9.5 * 3600, 9.5 * 3600 + 300
    skip = SkipWhenBusy().next_due(nine_thirty, nine_thirty_five, 1800)
    defer = DeferWhenBusy(retry_secs=10).next_due(nine_thirty, nine_thirty_five, 1800)
    assert skip == 10 * 3600  # the Heartbeat comes back at 10:00
    assert defer == nine_thirty_five + 10  # the nudge retries around 9:35:10
    assert SkipWhenBusy().next_due(100.0, 100.0, 10) == 110.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hostile", ["a\nINFO forged line", "a\r\nb", "a\u2028b", "a\u2029b", "a\x1b[31mb", "a\u202eb"]
)
async def test_a_server_event_id_cannot_add_or_hide_log_text(hostile, caplog) -> None:
    import logging

    seen: list[str] = []

    class _Seen:
        name = "seen"

        async def handle(self, evt, runtime):
            seen.append(evt.id)
            return Outcome.failed(RuntimeError(f"bad {hostile}"))

    router = _router(Binding("seen", _yes, _Seen()))
    with caplog.at_level(logging.INFO, logger="kiro_crew.event_core.recorder"):
        await router.dispatch(event("test", "thing", hostile, {}, resource_id=hostile))
    assert seen == [hostile]  # the handler keeps the id for delivery and dedup
    (attempt,) = router.attempts()
    for text in (attempt.event_id, attempt.resource_id, attempt.detail):
        assert text.isprintable(), text
    (line,) = [r.getMessage() for r in caplog.records if "router:" in r.getMessage()]
    assert line.isprintable() and "\n" not in line and "\r" not in line


@pytest.mark.asyncio
async def test_an_inbound_handler_that_holds_its_event_is_refused_not_completed() -> None:
    from kiro_crew.event_core import OUTCOME_REFUSED
    from kiro_crew.event_core.adapters import HELD, CallableHandler

    async def hold(_payload):
        return False

    held = CallableHandler("wake", hold, arg="event", false_refuses=True)
    plain = CallableHandler("cron", hold, arg="event")
    router = _router(Binding("wake", _yes, held))
    outcome = await router.dispatch(_evt(event={}))
    assert (outcome.is_refused, outcome.reason) == (True, HELD)
    assert router.attempts()[0].outcome == OUTCOME_REFUSED
    assert (await plain.handle(_evt(event={}), None)).is_accepted


def test_the_inbound_sources_refuse_a_held_event():
    from kiro_crew.event_handlers import channel_host as channel_handlers
    from kiro_crew.event_handlers import mcp_events

    def no(_record):
        return False

    registries = [
        mcp_events.mcp_events_registry(wake=None),
        channel_handlers.channel_host_registry(
            is_stop=no, is_member=no, is_routed=no, stop=None, member=None, routed=None, direct=None
        ),
    ]
    for registry in registries:
        for binding in registry:
            assert binding.handler._false_refuses is True, binding.name

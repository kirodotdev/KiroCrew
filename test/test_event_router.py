"""The Event Router core: resolve, dispatch passthrough, refusal, stages, shadow."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.event_router import (
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED,
    OUTCOME_FAILED,
    OUTCOME_REFUSED,
    OUTCOME_UNROUTED,
    STAGES,
    Binding,
    EventRouter,
    NoRoute,
    RouteRefused,
)


def _ticks():
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0
        return now[0]

    return clock


def _router(*bindings: Binding) -> EventRouter:
    return EventRouter("test", list(bindings), clock=_ticks())


def test_resolve_picks_the_first_match_and_runs_nothing() -> None:
    called: list[str] = []

    async def handler(event: str) -> str:
        called.append(event)
        return event

    router = _router(
        Binding("never", lambda e: False, handler),
        Binding("first", lambda e: e.startswith("a"), handler),
        Binding("second", lambda e: True, handler),
    )
    assert router.resolve("abc").name == "first"
    assert router.resolve("xyz").name == "second"
    assert called == []
    assert router.attempts() == []


@pytest.mark.asyncio
async def test_dispatch_returns_the_handlers_own_result_and_records_every_stage() -> None:
    result = object()

    async def handler(_event: str) -> object:
        return result

    router = _router(Binding("only", lambda e: True, handler))
    assert await router.dispatch("e", event_id="j1", trigger="manual") is result
    (attempt,) = router.attempts()
    assert (attempt.event_id, attempt.trigger, attempt.binding) == ("j1", "manual", "only")
    assert attempt.outcome == OUTCOME_COMPLETED
    assert list(attempt.stages) == list(STAGES)
    assert sorted(attempt.stages.values()) == list(attempt.stages.values())


@pytest.mark.asyncio
async def test_a_handler_exception_reaches_the_caller_unchanged() -> None:
    boom = RuntimeError("agent failed")

    async def handler(_event: str) -> None:
        raise boom

    router = _router(Binding("only", lambda e: True, handler))
    with pytest.raises(RuntimeError) as caught:
        await router.dispatch("e")
    assert caught.value is boom
    (attempt,) = router.attempts()
    assert (attempt.outcome, attempt.detail) == (OUTCOME_FAILED, "RuntimeError")
    assert "completed" not in attempt.stages


@pytest.mark.asyncio
async def test_cancelling_the_caller_cancels_the_handler_and_passes_through() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(_event: str) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    router = _router(Binding("only", lambda e: True, handler))
    task = asyncio.create_task(router.dispatch("e"))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert router.attempts()[0].outcome == OUTCOME_CANCELLED


@pytest.mark.asyncio
async def test_a_refusal_ends_the_attempt_and_never_tries_the_next_binding() -> None:
    ran: list[str] = []

    async def first(_event: str) -> str:
        ran.append("first")
        return "first"

    async def second(_event: str) -> str:
        ran.append("second")
        return "second"

    router = _router(
        Binding("owner", lambda e: True, first, authorize=lambda e: "wrong account"),
        Binding("other", lambda e: True, second),
    )
    with pytest.raises(RouteRefused) as caught:
        await router.dispatch("e")
    assert (caught.value.binding, caught.value.reason) == ("owner", "wrong account")
    assert ran == []
    (attempt,) = router.attempts()
    assert attempt.outcome == OUTCOME_REFUSED
    assert "accepted" not in attempt.stages


@pytest.mark.asyncio
async def test_an_admitting_authorize_lets_the_handler_run() -> None:
    async def handler(_event: str) -> str:
        return "ran"

    router = _router(Binding("only", lambda e: True, handler, authorize=lambda e: None))
    assert await router.dispatch("e") == "ran"


@pytest.mark.asyncio
async def test_no_matching_binding_raises_no_route() -> None:
    router = _router(Binding("never", lambda e: False, lambda e: None))  # type: ignore[arg-type]
    with pytest.raises(NoRoute):
        await router.dispatch("e")
    assert router.attempts()[0].outcome == OUTCOME_UNROUTED


def test_shadow_resolve_swallows_a_raising_binding_and_counts_it() -> None:
    def broken(_event: str) -> bool:
        raise ValueError("bad predicate")

    router = _router(Binding("broken", broken, lambda e: None))  # type: ignore[arg-type]
    reading = router.shadow_resolve("e", event_id="j1")
    assert reading.picked is None
    assert router.shadow_settle(reading, "broken") is False
    stats = router.shadow_stats
    assert (stats.resolved, stats.errors, stats.mismatches) == (1, 1, 0)
    assert stats.total_ns > 0
    assert stats.max_ns <= stats.total_ns


def test_shadow_settle_counts_a_disagreement_once() -> None:
    router = _router(Binding("a", lambda e: True, lambda e: None))  # type: ignore[arg-type]
    assert router.shadow_settle(router.shadow_resolve("e"), "a") is True
    assert router.shadow_settle(router.shadow_resolve("e"), "b") is False
    assert (router.shadow_stats.resolved, router.shadow_stats.mismatches) == (2, 1)


def test_binding_names_are_unique_per_source() -> None:
    with pytest.raises(ValueError):
        _router(
            Binding("same", lambda e: True, lambda e: None),  # type: ignore[arg-type]
            Binding("same", lambda e: True, lambda e: None),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_the_attempt_ring_is_bounded() -> None:
    from kiro_crew.event_router import ATTEMPT_HISTORY

    async def handler(_event: int) -> int:
        return _event

    router = _router(Binding("only", lambda e: True, handler))
    for n in range(ATTEMPT_HISTORY + 5):
        await router.dispatch(n, event_id=str(n))
    attempts = router.attempts()
    assert len(attempts) == ATTEMPT_HISTORY
    assert attempts[0].event_id == "5"

"""The decision seam's blocking calls run on its own pool, not the loop's default one."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.decisions import pool

_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("_VAR", default="unset")


def test_off_loop_runs_on_the_decision_pool_with_the_callers_context(monkeypatch):
    own = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-decide")
    monkeypatch.setattr(pool, "_pool", own)

    async def main():
        _VAR.set("caller")
        return await pool.off_loop(lambda: (threading.current_thread().name, _VAR.get()))

    try:
        name, seen = asyncio.run(main())
    finally:
        own.shutdown(wait=True)
    assert name.startswith("mc-decide")
    assert seen == "caller"


def test_a_full_default_executor_does_not_hold_a_decision_hop(monkeypatch):
    """Every default worker is parked on an event; the decision hop still runs.

    The hop does not share the default executor's queue, so work parked there
    cannot hold the gate's keystone read or log append. The decision pool is the
    test's own, so the result does not depend on another test having built one.
    """
    release = threading.Event()
    own = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-decide")
    monkeypatch.setattr(pool, "_pool", own)

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        parked = [
            asyncio.to_thread(
                release.wait, 30
            )  # flake-ok: fills a private default pool; the loop sets it
            for _ in range(4)
        ]
        tasks = [asyncio.ensure_future(p) for p in parked]
        try:
            result = await asyncio.wait_for(pool.off_loop(lambda: "answered"), timeout=30)
        finally:
            release.set()
            await asyncio.gather(*tasks)
        return result

    try:
        assert asyncio.run(main()) == "answered"
    finally:
        own.shutdown(wait=True)


def test_gate_and_tool_risk_hop_through_the_decision_pool():
    from kiro_crew.decisions import gate
    from kiro_crew.decisions.points import tool_risk

    assert gate.off_loop is pool.off_loop
    assert tool_risk.off_loop is pool.off_loop


def test_the_first_hop_builds_the_pool_off_the_event_loop(monkeypatch):
    """Building the pool starts threads; the first hop does that on a worker, once."""
    built_on: list[str] = []
    own = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-decide")

    def _build():
        built_on.append(threading.current_thread().name)
        pool._pool = own
        return own

    monkeypatch.setattr(pool, "_pool", None)
    monkeypatch.setattr(pool, "decisions_executor", _build)

    async def main():
        loop_thread = threading.current_thread().name
        await pool.off_loop(lambda: None)
        await pool.off_loop(lambda: None)
        return loop_thread

    try:
        loop_thread = asyncio.run(main())
    finally:
        own.shutdown(wait=True)
    assert len(built_on) == 1 and built_on[0] != loop_thread


def test_the_provider_keeps_the_tool_interrupted_flag():
    """The ACP provider's event copy carries the flag the turn reads."""
    from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
    from kiro_crew.providers.acp_turns import _to_llm_event

    copied = _to_llm_event(AcpEvent(kind=EVENT_COMPLETE, tool_interrupted=True))
    assert copied.tool_interrupted is True
    assert _to_llm_event(AcpEvent(kind=EVENT_COMPLETE)).tool_interrupted is False

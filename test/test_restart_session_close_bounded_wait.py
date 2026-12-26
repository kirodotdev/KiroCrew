"""Direct tests for ``restart_session_close.close_sessions_for_restart``.

The helper is the bounded ``close_all()`` wait every in-process restart runs
before it execs. Each test drives a stand-in close coroutine, so no real
session manager is involved.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from kiro_crew import gateway_shutdown_budget
from kiro_crew.restart_session_close import close_sessions_for_restart

LOGGER = "kiro_crew.restart_session_close"
#: Deadline for a close that is meant to be cut: short, so the test ends fast.
CUT_AFTER = 0.05
#: Deadline for a close that is meant to finish: never reached.
NEVER_REACHED = 600
#: Outer bound on a test body, so a hang fails instead of stalling the run.
TEST_BOUND = 30


def _messages(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno == level]


def test_a_close_that_finishes_returns_without_a_warning(caplog):
    done = []

    async def close() -> None:
        done.append(True)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        asyncio.run(close_sessions_for_restart(close(), NEVER_REACHED))

    assert done == [True]
    assert _messages(caplog, logging.WARNING) == []
    assert any("sessions closed" in m for m in _messages(caplog, logging.INFO))


def test_a_close_that_never_finishes_is_cancelled_at_the_deadline(caplog):
    cancelled = []

    async def close() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def run() -> None:
        await close_sessions_for_restart(close(), CUT_AFTER)
        # The cancel is delivered on the next loop turn after the call returns.
        await asyncio.sleep(0)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(run())

    assert cancelled == [True]
    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "did not finish" in warnings[0]


def test_a_close_that_raises_is_logged_and_not_raised(caplog):
    async def close() -> None:
        raise RuntimeError("stalled mount")

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(close_sessions_for_restart(close(), NEVER_REACHED))

    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "failed" in warnings[0]


def test_a_close_cancelled_from_inside_is_logged_and_not_raised(caplog):
    async def close() -> None:
        raise asyncio.CancelledError

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(close_sessions_for_restart(close(), NEVER_REACHED))

    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "was cancelled" in warnings[0]


def test_a_close_that_swallows_its_cancel_does_not_hold_the_caller():
    async def run() -> bool:
        release = asyncio.Event()

        async def close() -> None:
            # Keeps waiting after the cancel, like a handler stuck on a mount.
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

        # A wait_for based cap would wait for the close to unwind and hang here.
        helper = asyncio.ensure_future(close_sessions_for_restart(close(), CUT_AFTER))
        try:
            done, _ = await asyncio.wait({helper}, timeout=TEST_BOUND)
        finally:
            # Always let the stand-in exit, so a cancel or timeout cannot hang
            # the loop shutdown.
            release.set()
            if not helper.done():
                helper.cancel()
            await asyncio.gather(helper, return_exceptions=True)
            await asyncio.sleep(0)
        return helper in done

    assert asyncio.run(run())


def test_the_default_timeout_is_read_from_the_budget_at_call_time(monkeypatch, caplog):
    monkeypatch.setattr(gateway_shutdown_budget, "RESTART_SESSION_CLOSE_SECS", 0)

    async def close() -> None:
        await asyncio.Event().wait()

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(close_sessions_for_restart(close()))

    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "did not finish in 0.0s" in warnings[0]


def test_cancelling_the_caller_cancels_the_close_and_propagates():
    async def run() -> tuple[bool, bool]:
        started = asyncio.Event()
        close_cancelled = []

        async def close() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                close_cancelled.append(True)
                raise

        caller = asyncio.ensure_future(close_sessions_for_restart(close(), NEVER_REACHED))
        await started.wait()
        caller.cancel()
        propagated = False
        try:
            await caller
        except asyncio.CancelledError:
            propagated = True
        await asyncio.sleep(0)
        return propagated, bool(close_cancelled)

    propagated, close_cancelled = asyncio.run(asyncio.wait_for(run(), TEST_BOUND))
    assert propagated
    assert close_cancelled

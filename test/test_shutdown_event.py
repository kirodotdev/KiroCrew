"""Regression tests for the process-wide ``shutdown_event``.

The ``shutdown_event`` must not be a plain ``asyncio.Event()`` created at
module import time.  On Python 3.9 ``asyncio.Event`` captures the current loop
at construction; awaiting it later from a different loop (e.g. the one
``asyncio.run()`` creates for the gateway) raised::

    RuntimeError: Task <...> got Future <...> attached to a different loop

This crashed the gateway immediately after Slack connection and caused the
systemd service to restart every ~10s indefinitely.  These tests pin the
lazy-proxy behaviour so the regression cannot come back unnoticed.
"""

from __future__ import annotations

import asyncio

import pytest

import kiro_crew
from kiro_crew.testing.module_table import load_private_copy
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked


def test_shutdown_event_importable_without_running_loop() -> None:
    """Importing the module must not require a running event loop."""
    assert hasattr(kiro_crew, "shutdown_event")
    assert callable(kiro_crew.shutdown_event.set)
    assert callable(kiro_crew.shutdown_event.clear)
    assert callable(kiro_crew.shutdown_event.is_set)


def test_shutdown_event_survives_fresh_asyncio_run() -> None:
    """``await shutdown_event.wait()`` must work inside a fresh ``asyncio.run()``.

    This mirrors the exact pattern that crashed the gateway: the module is
    imported at top level, then ``asyncio.run()`` creates a new loop and the
    gateway coroutine awaits ``shutdown_event.wait()``.
    """
    kiro_crew.shutdown_event.clear()

    async def main() -> None:
        async def setter() -> None:
            await asyncio.sleep(0.01)
            kiro_crew.shutdown_event.set()

        asyncio.create_task(setter())
        await kiro_crew.shutdown_event.wait()

    asyncio.run(main())
    assert kiro_crew.shutdown_event.is_set()
    kiro_crew.shutdown_event.clear()


def test_shutdown_event_survives_multiple_asyncio_runs() -> None:
    """The proxy must rebind cleanly across successive loops."""
    for _ in range(3):

        async def main() -> None:
            async def setter() -> None:
                await asyncio.sleep(0.01)
                kiro_crew.shutdown_event.set()

            asyncio.create_task(setter())
            await kiro_crew.shutdown_event.wait()

        kiro_crew.shutdown_event.clear()
        asyncio.run(main())
        assert kiro_crew.shutdown_event.is_set()

    kiro_crew.shutdown_event.clear()


def test_shutdown_event_wait_for_timeout() -> None:
    """``asyncio.wait_for(shutdown_event.wait(), timeout=...)`` must work.

    The timeout IS the assertion: the event is never set, so the proxy's ``wait()``
    must be a real awaitable that ``wait_for`` can abandon at its deadline.
    """
    kiro_crew.shutdown_event.clear()

    async def main() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(kiro_crew.shutdown_event.wait(), timeout=0.05)

    asyncio.run(main())
    assert not kiro_crew.shutdown_event.is_set()


def test_shutdown_event_does_not_bind_to_default_loop_via_get_event_loop() -> None:
    """The proxy must not bind to a loop until awaited.

    Proves the proxy does NOT bind to the default loop on first access.
    """
    # Step 1: make sure there's a default loop on the main thread
    try:
        default_loop = asyncio.get_event_loop_policy().get_event_loop()
    except RuntimeError:
        default_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(default_loop)
    assert default_loop is not None

    # Step 2: reset the proxy's cached Event so it has to rebuild
    kiro_crew.shutdown_event.clear()
    kiro_crew.shutdown_event._event = None  # type: ignore[attr-defined]
    kiro_crew.shutdown_event._loop = None  # type: ignore[attr-defined]

    # Step 3 + 4: fresh loop via asyncio.run, must not cross-loop
    async def main() -> None:
        async def setter() -> None:
            await asyncio.sleep(0.01)
            kiro_crew.shutdown_event.set()

        asyncio.create_task(setter())
        await kiro_crew.shutdown_event.wait()

    asyncio.run(main())
    assert kiro_crew.shutdown_event.is_set()
    kiro_crew.shutdown_event.clear()


def test_shutdown_event_pending_set_preserved_across_loops() -> None:
    """A ``set()`` call without a running loop must survive until one starts."""
    # Reset
    kiro_crew.shutdown_event.clear()
    kiro_crew.shutdown_event._event = None  # type: ignore[attr-defined]
    kiro_crew.shutdown_event._loop = None  # type: ignore[attr-defined]

    # Sync set() before any loop runs
    kiro_crew.shutdown_event.set()
    assert kiro_crew.shutdown_event.is_set()

    async def main() -> bool:
        return kiro_crew.shutdown_event.is_set()

    assert asyncio.run(main()) is True
    kiro_crew.shutdown_event.clear()


def test_a_read_on_another_loop_leaves_the_waiter_to_be_woken() -> None:
    """The gateway parks on ``wait`` for its whole life, and a session a worker thread
    starts on a loop of its own reads ``is_set``. If that read moved the event to its
    loop, no later ``set`` would end the wait and the gateway would ignore SIGTERM."""

    async def read() -> bool:
        return kiro_crew.shutdown_event.is_set()

    async def gateway() -> None:
        loop = asyncio.get_running_loop()
        waiter = asyncio.create_task(kiro_crew.shutdown_event.wait())
        await async_wait_until(lambda: kiro_crew.shutdown_event._loop is loop)
        await until_parked(kiro_crew.shutdown_event._event)
        assert await asyncio.to_thread(asyncio.run, read()) is False
        kiro_crew.shutdown_event.set()
        assert await await_until(waiter) is True
        assert await asyncio.to_thread(asyncio.run, read()) is True

    kiro_crew.shutdown_event.clear()
    try:
        asyncio.run(gateway())
    finally:
        kiro_crew.shutdown_event.clear()


def test_shutdown_event_get_raises_without_loop() -> None:
    """``_get()`` must raise RuntimeError when no loop is running."""
    kiro_crew.shutdown_event._event = None  # type: ignore[attr-defined]
    kiro_crew.shutdown_event._loop = None  # type: ignore[attr-defined]
    try:
        kiro_crew.shutdown_event._get()  # type: ignore[attr-defined]
        assert False, "Expected RuntimeError"
    except RuntimeError as e:
        assert "without a running event loop" in str(e)
    finally:
        kiro_crew.shutdown_event.clear()


def test_a_reload_keeps_the_event_earlier_importers_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """``importlib.reload(kiro_crew)`` (the auto-update) must not split the signal.

    Re-runs a private copy of the package body in its own namespace, which is what
    a reload does, so the shared ``kiro_crew`` module is never rebound.
    """
    module = load_private_copy("kiro_crew", "_kiro_crew_reload_probe", monkeypatch)
    held = module.shutdown_event

    module.__spec__.loader.exec_module(module)
    held.set()

    assert module.shutdown_event is held
    assert module.shutdown_event.is_set()

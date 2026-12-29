"""A held host token also runs out on a clock that counts a suspend.

On Linux ``time.monotonic`` stops while the machine sleeps. After a suspend longer
than the token's lifetime the monotonic hold still had time left, so the lease
offered the expired token and renewed with its leaseVersion, and the relay had to
refuse it before the gateway asked for a new one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_relay_client_lease import FakeLeaseService, StepClock, answer, calls, make_source

from kiro_crew import platform_compat

pytestmark = pytest.mark.asyncio


@pytest.fixture
def deadline(monkeypatch: pytest.MonkeyPatch) -> dict:
    clock = {"now": 50_000.0}
    monkeypatch.setattr(platform_compat, "deadline_now", lambda: clock["now"])
    return clock


async def test_after_a_suspend_the_renewal_asks_for_a_fresh_token(
    tmp_path: Path, deadline: dict
) -> None:
    async with FakeLeaseService() as lease:
        lease.queue(200, answer(0))
        lease.queue(200, answer(2))
        clock = StepClock()
        source = make_source(lease, tmp_path, clock)
        try:
            await source.current()
            assert source._usable() is not None
            assert await clock.next_sleep() == answer(0)["renewInSeconds"]
            # Two hours asleep: the deadline clock moved, the monotonic one did not.
            deadline["now"] += 7200
            assert source._usable() is None
            clock.elapse()
            await calls(lease, 2)
        finally:
            await source.aclose()
        assert "leaseVersion" not in lease.requests[1]["body"]


async def test_without_a_suspend_the_held_token_is_kept(tmp_path: Path, deadline: dict) -> None:
    async with FakeLeaseService() as lease:
        lease.queue(200, answer(0))
        lease.queue(200, answer(1))
        clock = StepClock()
        source = make_source(lease, tmp_path, clock)
        try:
            held = await source.current()
            assert await clock.next_sleep() == answer(0)["renewInSeconds"]
            deadline["now"] += answer(0)["renewInSeconds"]
            assert source._usable() == held
            clock.elapse()
            await calls(lease, 2)
        finally:
            await source.aclose()
        assert lease.requests[1]["body"]["leaseVersion"] == answer(0)["leaseVersion"]

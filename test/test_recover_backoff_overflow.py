"""The retry backoff must stay finite however many attempts have failed."""

from __future__ import annotations

import asyncio

import pytest
from test_tunnel_keeper import _FakeTunnel

from kiro_crew.instances import ssh_tunnel_manager_self_heal as self_heal
from kiro_crew.instances import tunnel_keeper
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.mark.parametrize("attempt", [1024, 1025, 5000])
def test_backoff_is_capped_for_any_attempt_count(attempt):
    assert self_heal._recover_backoff_secs(attempt) == self_heal._RECOVER_BACKOFF_MAX_SECS


@pytest.fixture
def real_backoff_without_the_wait():
    """The real backoff, so an overflow still raises, but no time is spent waiting."""
    real = self_heal._recover_backoff_secs
    return lambda attempt: real(attempt) * 0.0


def test_a_keeper_that_fails_for_a_long_time_keeps_retrying(
    monkeypatch, real_backoff_without_the_wait
):
    monkeypatch.setattr(tunnel_keeper, "_recover_backoff_secs", real_backoff_without_the_wait)
    _FakeTunnel.instances = []
    _FakeTunnel.script = [False] * 1100

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(
            tunnel_keeper.keep_tunnel(
                "devbox", 5477, 5476, stop=stop, make_tunnel=_FakeTunnel, emit=lambda _l: None
            )
        )
        await async_wait_until(lambda: task.done() or len(_FakeTunnel.instances) > 1100)
        crashed = task.done()
        stop.set()
        await await_until(task)
        return crashed

    assert asyncio.run(scenario()) is False

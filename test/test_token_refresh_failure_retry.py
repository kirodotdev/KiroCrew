"""A failed proactive re-mint is retried inside the token's remaining life."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from kiro_crew.instances import ssh_tunnel_manager_tokens as tokens

TTL = 1000.0


class _Mgr(SimpleNamespace):
    _refresh_delay = tokens._refresh_delay
    token_ttl_remaining = tokens.token_ttl_remaining

    async def _refresh_token_once(self, instance_id):
        self.attempts += 1
        return False


def _run(minted_ago, ttls):
    slept: list[float] = []

    class _InstantLoop(asyncio.SelectorEventLoop):
        """Records each timed wait and fires it at once, so no sleep or clock is patched."""

        def call_later(self, delay, callback, *args, context=None):
            slept.append(delay)
            if len(slept) >= 3:
                raise asyncio.CancelledError
            return super().call_later(0, callback, *args, context=context)

    mgr = _Mgr(
        _token_ttl_secs=ttls,
        _token_minted_at={"x": time.time() - minted_ago},
        _tunnels={"x": object()},
        attempts=0,
    )
    with asyncio.Runner(loop_factory=_InstantLoop) as runner:
        with pytest.raises(asyncio.CancelledError):
            runner.run(tokens._token_refresh_loop(mgr, "x"))
    return slept


def test_a_failed_remint_is_retried_before_the_token_dies():
    slept = _run(800, {"x": TTL})
    assert slept[0] == pytest.approx(800.0)
    assert slept[1] < 200.0, f"retry waited {slept[1]}s past a token with ~200s left"


def test_the_retry_never_drops_below_the_floor_once_the_token_is_dead():
    slept = _run(TTL * 5, {"x": TTL})
    assert slept[1:] == [tokens._REMINT_RETRY_FLOOR_SECS] * 2


def test_a_short_token_is_retried_before_it_expires_not_after_the_floor():
    slept = _run(48, {"x": 60.0})
    assert slept[1] < 12.0, f"retry waited {slept[1]}s with ~12s of life left"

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


def _run(monkeypatch, minted_ago, ttls):
    slept: list[float] = []

    async def fake_sleep(delay):
        slept.append(delay)
        if len(slept) >= 3:
            raise asyncio.CancelledError

    # Swap the owner module's ``asyncio`` name, not the stdlib module's ``sleep``:
    # the stdlib patch would reach every task on the loop.
    monkeypatch.setattr(
        tokens, "asyncio", SimpleNamespace(sleep=fake_sleep, CancelledError=asyncio.CancelledError)
    )
    mgr = _Mgr(
        _token_ttl_secs=ttls,
        _token_minted_at={"x": time.time() - minted_ago},
        _tunnels={"x": object()},
        attempts=0,
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tokens._token_refresh_loop(mgr, "x"))
    return slept


def test_a_failed_remint_is_retried_before_the_token_dies(monkeypatch):
    slept = _run(monkeypatch, 800, {"x": TTL})
    assert slept[0] == pytest.approx(800.0)
    assert slept[1] < 200.0, f"retry waited {slept[1]}s past a token with ~200s left"


def test_the_retry_never_drops_below_the_floor(monkeypatch):
    slept = _run(monkeypatch, TTL * 5, {"x": TTL})
    assert slept[1:] == [tokens._REMINT_RETRY_FLOOR_SECS] * 2

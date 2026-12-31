"""A sealed Discord reply part outlasts a route 429 longer than the in-call wait.

The REST ladder serves at most ``_MAX_RETRY_AFTER_SECS`` of a route-scoped 429
inside one call and then gives up with a retryable failure. Two halves keep that
from dropping the reply: the ladder holds the route for what Discord asked (up to
``_MAX_PREEMPT_SECS``) rather than for the clamped wait, and ``_land_sealed``
sends a part refused with a 429 once more, so the second call's pre-call wait
serves that hold. A 429 certifies the create did not land; a timeout or a 5xx on
a create may have landed, so neither is sent again.

The real ``DiscordClient`` and ``DiscordRenderer`` run against a stub session
whose route stays saturated until a set time on the rate-limit suite's injected
clock, so every wait is recorded rather than slept.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest
from test_discord_rate_limits import _CM, _harness, _Harness, _Resp

from kiro_crew.discord.client import _MAX_PREEMPT_SECS, _MAX_RETRY_AFTER_SECS
from kiro_crew.discord.renderer import LOST_PART_NOTICE, DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES

_CHANNEL = "9111"
_ANSWER = "Here is the FINAL ANSWER to your question."


class _SaturatedRoute:
    """Answers message creates with a route 429 until *free_at*, then with 200.

    Each 429 carries the seconds left, as Discord's own ``retry_after`` does.
    *failures* are served first, in order, to whatever request comes next.
    """

    def __init__(self, harness: _Harness, free_at: float, failures: Sequence[Any] = ()) -> None:
        self._harness = harness
        self._free_at = free_at
        self._failures = list(failures)
        self.log: list[tuple[float, int, str]] = []
        self.closed = False
        self._mid = 0

    def request(self, method: str, url: str, **kwargs: Any) -> _CM:
        now = self._harness.clock.now
        text = str((kwargs.get("json") or {}).get("content", ""))
        if self._failures:
            failure = self._failures.pop(0)
            if isinstance(failure, BaseException):
                self.log.append((now, 0, text))
                return _CM(None, enter_error=failure)
            self.log.append((now, failure.status, text))
            return _CM(failure)
        if now < self._free_at:
            self.log.append((now, 429, text))
            return _CM(
                _Resp(
                    429,
                    {"retry_after": self._free_at - now, "global": False},
                    headers={"X-RateLimit-Scope": "user"},
                )
            )
        self._mid += 1
        self.log.append((now, 200, text))
        return _CM(_Resp(200, {"id": str(self._mid)}))

    async def close(self) -> None:
        self.closed = True

    def sends_of(self, text: str) -> list[tuple[float, int]]:
        return [(at, status) for at, status, body in self.log if body == text]


def _route(
    monkeypatch: pytest.MonkeyPatch, *, busy_for: float, failures: Sequence[Any] = ()
) -> Any:
    harness = _harness(monkeypatch, [])
    route = _SaturatedRoute(harness, harness.clock.now + busy_for, failures)
    start = harness.clock.now

    async def _ensure() -> Any:
        return route

    monkeypatch.setattr(harness.client, "_ensure_session", _ensure)
    return harness, route, start


async def _deliver_one_answer(client: Any) -> DiscordRenderer:
    # A clock that never passes the edit throttle: no live bubble opens, so the
    # final seal is a fresh create, the send this change re-drives.
    r = DiscordRenderer(
        client,
        _CHANNEL,
        DISCORD_CAPABILITIES,
        session_key="discord:u1",
        show_timing_footer=False,
        now=lambda: 0.0,
    )
    await r.on_text_chunk(_ANSWER)
    await r.on_done("end_turn")
    return r


@pytest.mark.asyncio
async def test_a_final_part_refused_past_the_in_call_wait_lands_after_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, route, start = _route(monkeypatch, busy_for=20.0)
    r = await _deliver_one_answer(harness.client)
    sends = [(at - start, status) for at, status in route.sends_of(_ANSWER)]
    # Two attempts inside the first call (the second after the 5 s in-call wait),
    # then the re-drive waits out the 15 s hold the second 429 recorded and is
    # answered once more with the last 5 s Discord asked for.
    assert sends == [(0.0, 429), (5.0, 429), (15.0, 429), (20.0, 200)]
    assert route.sends_of(LOST_PART_NOTICE) == []
    assert r.delivery_failed is False


@pytest.mark.asyncio
async def test_a_short_429_still_costs_one_refusal_and_one_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, route, start = _route(monkeypatch, busy_for=4.0)
    r = await _deliver_one_answer(harness.client)
    sends = [(at - start, status) for at, status in route.sends_of(_ANSWER)]
    assert sends == [(0.0, 429), (4.0, 200)]
    assert len(route.log) == 2
    assert r.delivery_failed is False


@pytest.mark.asyncio
async def test_the_re_drive_is_sent_once_and_never_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, route, _start = _route(monkeypatch, busy_for=600.0)
    r = await _deliver_one_answer(harness.client)
    # Two calls of two attempts each: the seal's own and its one re-drive.
    assert [status for _at, status in route.sends_of(_ANSWER)] == [429] * 4
    assert r.delivery_failed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [asyncio.TimeoutError(), _Resp(500, {"message": "upstream"})],
    ids=["timeout", "server-error"],
)
async def test_a_create_that_may_have_landed_is_never_sent_again(
    monkeypatch: pytest.MonkeyPatch, failure: Any
) -> None:
    """A timeout or a 5xx can follow a create Discord already applied."""
    harness, route, _start = _route(monkeypatch, busy_for=0.0, failures=[failure])
    await _deliver_one_answer(harness.client)
    assert len(route.sends_of(_ANSWER)) == 1
    # The part is marked lost instead, on the route that is free again.
    assert route.sends_of(LOST_PART_NOTICE) == [(harness.clock.now, 200)]


# ── The hold a route 429 leaves ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retry_after,next_wait",
    [
        (8.0, 8.0 - _MAX_RETRY_AFTER_SECS),
        (20.0, _MAX_PREEMPT_SECS - _MAX_RETRY_AFTER_SECS),
        (900.0, _MAX_PREEMPT_SECS - _MAX_RETRY_AFTER_SECS),
    ],
)
async def test_the_route_is_held_for_what_discord_asked_up_to_the_pre_call_ceiling(
    monkeypatch: pytest.MonkeyPatch, retry_after: float, next_wait: float
) -> None:
    harness = _harness(
        monkeypatch,
        [_Resp(429, {"retry_after": retry_after}), _Resp(204), _Resp(204)],
    )
    assert await harness.client.api_json("POST", f"/channels/{_CHANNEL}/messages", {})
    assert await harness.client.api_json("POST", f"/channels/{_CHANNEL}/messages", {})
    # The call that met the 429 still serves at most the in-call ceiling; the next
    # caller waits out the rest of the hold instead of earning another 429.
    assert harness.sleeps == [
        pytest.approx(_MAX_RETRY_AFTER_SECS),
        pytest.approx(next_wait),
    ]

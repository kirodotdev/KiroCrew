"""The overnight update looks again in a night that found nothing.

An install manager (Builder Toolbox, say) may install the update after the
night's first look; ``update_schedule._look_again_tonight`` runs the night again
every ``update_overnight.RECHECK_SECS`` until the window ends, with no update
check per look, so that update still comes in that night.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from kiro_crew import update_overnight

TOKYO = ZoneInfo("Asia/Tokyo")


def _ts(*args: int, tz=TOKYO) -> float:
    return datetime(*args, tzinfo=tz).timestamp()


def _state():
    return SimpleNamespace(_gateway_restart_in_progress=False, notify=lambda *a: None)


class _Clock:
    """A frozen wall clock that ``_sleep`` advances, stopping the run past *stop_at*."""

    def __init__(self, start: float, stop_at: float) -> None:
        self.now = start
        self.stop_at = stop_at

    def wall(self) -> float:
        return self.now

    async def sleep(self, secs: float) -> None:
        self.now += secs
        if self.now > self.stop_at:
            raise asyncio.CancelledError


@pytest.fixture
def clock(monkeypatch):
    clock = _Clock(_ts(2026, 12, 8, 23, 0), stop_at=_ts(2026, 12, 10, 0, 30))
    monkeypatch.setattr(update_overnight, "_wall", clock.wall)
    monkeypatch.setattr(update_overnight, "_sleep", clock.sleep)
    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: ("Asia/Tokyo", TOKYO))
    monkeypatch.setattr(update_overnight, "jitter_secs", lambda: 300.0)  # flake-ok: fixed, no wait
    return clock


def test_an_update_installed_after_the_nights_first_look_comes_in_that_night(clock):
    # Builder Toolbox installs at 01:46, after the night's look at 00:05: the
    # night looks again every RECHECK_SECS and restarts at the first look after it,
    # with no update check per look and one restart only.
    from kiro_crew.slack import gateway

    install_at = _ts(2026, 12, 9, 1, 46)
    morning = _ts(2026, 12, 9, 6, 0)
    looks: list[float] = []
    checks: list[float] = []

    async def run_night(state, *, deadline, unresumable):
        looks.append(clock.now)
        return "nothing (ready: none)" if clock.now < install_at else "restarted"

    async def check() -> None:
        checks.append(clock.now)

    orch = object.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = _state()
    orch._check_for_updates = check
    with (
        patch.object(update_overnight, "settle_last_night", AsyncMock(return_value="")),
        patch.object(update_overnight, "run_night", run_night),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(orch._run_update_checks())
    night_looks = [at for at in looks if at < morning]
    assert night_looks[0] == _ts(2026, 12, 9, 0, 5)
    # Every look inside the night is a quarter hour apart and runs no check.
    assert all(b - a == update_overnight.RECHECK_SECS for a, b in zip(night_looks, night_looks[1:]))
    assert [at for at in checks if night_looks[0] < at < morning] == []
    # The first look after the install restarts, and nothing runs after it that night.
    assert install_at <= night_looks[-1] < install_at + update_overnight.RECHECK_SECS


def test_a_night_that_finds_nothing_looks_until_the_window_ends(clock):
    from kiro_crew.slack import gateway

    morning = _ts(2026, 12, 9, 6, 0)
    looks: list[float] = []

    async def run_night(state, *, deadline, unresumable):
        looks.append(clock.now)
        return "nothing (ready: none)"

    checks: list[float] = []

    async def check() -> None:
        checks.append(clock.now)

    orch = object.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = _state()
    orch._check_for_updates = check
    with (
        patch.object(update_overnight, "settle_last_night", AsyncMock(return_value="")),
        patch.object(update_overnight, "run_night", run_night),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(orch._run_update_checks())
    night_looks = [at for at in looks if at < morning]
    # The looks do not push the regular check later: it still runs 12 hours after
    # the night's check, not 12 hours after the looks end.
    assert [at for at in checks if at > night_looks[0]][0] == _ts(2026, 12, 9, 12, 5)
    # 00:05 then every quarter hour up to 05:50; none at or past 06:00.
    assert len(night_looks) == 24
    assert night_looks[-1] == _ts(2026, 12, 9, 5, 50)
    assert [at for at in looks if morning <= at < _ts(2026, 12, 10, 0, 0)] == []


@pytest.mark.parametrize(
    ("outcome", "again"),
    [
        ("nothing (ready: none)", True),
        ("changed", True),
        ("restarted", False),
        ("off", False),
        ("refused", False),
        ("done_tonight", False),
        ("window_closed", False),
        ("desktop", False),
    ],
)
def test_only_a_night_that_found_nothing_looks_again(outcome, again):
    assert update_overnight.look_again_tonight(outcome) is again

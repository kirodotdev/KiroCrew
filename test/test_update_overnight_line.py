"""What the overnight update's one log line a night says.

``run_night`` returns a word (``off``, ``desktop``, ``nothing (...)``, ...) that
``look_again_tonight`` reads; the coordinator's line reads it as a sentence, and a
night with nothing to restart onto names the check that found nothing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from kiro_crew import update_overnight

TOKYO = ZoneInfo("Asia/Tokyo")


def _state():
    return SimpleNamespace(_gateway_restart_in_progress=False, notify=lambda *a: None)


def _night_until(end: float) -> str:
    """``run_night`` for a window that closes at *end*, an epoch."""
    return asyncio.run(update_overnight.run_night(_state(), deadline=end))


@pytest.mark.parametrize(
    "word",
    [
        "desktop",
        "off",
        "refused",
        "shutdown",
        "window_closed",
        "changed",
        "armed",
        "done_tonight",
        "restarted",
    ],
)
def test_the_nights_line_reads_its_outcome_as_a_sentence(caplog, word):
    from kiro_crew.slack import gateway

    async def run_night(state, *, deadline, unresumable):
        return word

    checks = 0

    async def check() -> None:
        nonlocal checks
        checks += 1
        if checks == 3:
            raise asyncio.CancelledError

    orch = object.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = _state()
    orch._check_for_updates = check
    wakes = iter([123.0, None])
    with (
        patch.object(update_overnight, "settle_last_night", AsyncMock(return_value="")),
        patch.object(
            update_overnight, "sleep_until_next", AsyncMock(side_effect=lambda d, **kw: next(wakes))
        ),
        patch.object(update_overnight, "retry_in_window", AsyncMock(return_value=None)),
        patch.object(update_overnight, "run_night", run_night),
        caplog.at_level("WARNING", logger="kiro_crew.slack.gateway"),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(orch._run_update_checks())
    lines = [m for m in caplog.messages if m.startswith("Overnight update:")]
    assert len(lines) == 1 and lines[0] != f"Overnight update: {word}"
    assert "_" not in lines[0]


@pytest.fixture
def offer(monkeypatch, tmp_path):
    """A switched-on night on a managed venv that builds beside itself; 9.9.9 is offered."""
    from kiro_crew import update_restart_ready
    from kiro_crew.dashboard.handlers import updates_verdict
    from kiro_crew.platform import update_capability

    monkeypatch.setattr("kiro_crew.update_boot_apply.hosted_by_desktop", lambda: False)
    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: True)
    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: ("Asia/Tokyo", TOKYO))
    monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
    monkeypatch.setattr(update_overnight, "_lifecycle_answer", lambda method: "")
    monkeypatch.setattr(update_overnight, "_desktop_installs", lambda: False)
    effect = SimpleNamespace(
        effect=update_capability.AUTO_EFFECT_INSTALL, route=update_capability.AUTO_ROUTE_WHEEL
    )
    monkeypatch.setattr(update_capability, "auto_update_effect", lambda: effect)
    monkeypatch.setattr("kiro_crew.platform.wheel_apply.relaunch_before_apply", lambda: False)
    for key, value in {
        "check_status": "succeeded",
        "update_available": True,
        "channel_move_pending": False,
        "latest_version": "9.9.9",
    }.items():
        monkeypatch.setitem(updates_verdict._update_info, key, value)
    update_restart_ready.clear()
    yield updates_verdict._update_info
    update_restart_ready.clear()


@pytest.mark.parametrize("offered", [True, False])
def test_a_night_with_nothing_to_restart_onto_names_the_check_that_found_it(
    offer, monkeypatch, offered
):
    # An offered update with no build staged yet, or no newer version at all: the
    # outcome names which, from the route read that applies to this install.
    import kiro_crew

    running = kiro_crew.__version__
    if not offered:
        monkeypatch.setitem(offer, "update_available", False)
        monkeypatch.setitem(offer, "latest_version", running)
    outcome = _night_until(update_overnight._wall() + 3600)
    assert outcome == (
        "nothing (no update build is staged)"
        if offered
        else f"nothing (no newer version than {running} is offered; last check succeeded)"
    )
    assert update_overnight.look_again_tonight(outcome)


@pytest.mark.parametrize("status", ["failed", "unchecked"])
def test_a_night_after_a_check_that_did_not_succeed_says_so(offer, monkeypatch, status):
    # No version is known, so the line must not claim that none is offered.
    monkeypatch.setitem(offer, "check_status", status)
    monkeypatch.setitem(offer, "update_available", False)
    monkeypatch.setitem(offer, "latest_version", "")
    outcome = _night_until(update_overnight._wall() + 3600)
    assert outcome == f"nothing (the last update check did not succeed ({status}))"

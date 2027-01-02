"""What a pull request watch's wake says on the Event service is what today's engine says
for the same watch (``channel_servers.watches_on_events``): a wake that may run in the
chat's mode holds no text today's wake does not.

Typed: both engines write the ``[Monitor wake]`` envelope with
``controller.format_monitor_wake``; the Event facts carry the checks as counts, so no check
name reaches the turn. Gated: both write the terminal line, the cycle header and the
composed body with the same functions, in the same order.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.autonudge_service.model import NudgeLoop, nudge_cycle_header, terminal_wake_line
from kiro_crew.events import pr_watch, pr_watch_gated
from kiro_crew.monitoring.controller import format_monitor_wake
from kiro_crew.monitoring.models import MonitorState

PR = "https://github.com/o/r/pull/7"
ROW = "evs_abc123"
DAY = 1_800_000_000.0


def _monitor(**extra: Any) -> MonitorState:
    return MonitorState(
        kind="github_pull_request",
        target=PR,
        objective="review_ready",
        created_ts=DAY,
        wake_instructions="Fix the failed checks.",
        **extra,
    )


def _old_typed(monitor: MonitorState, canonical: dict[str, Any]) -> str:
    """Today's engine's envelope for *monitor* (``StructuredMonitorController``)."""
    return format_monitor_wake(
        monitor_id=ROW,
        kind=monitor.kind,
        target=monitor.target,
        objective=monitor.objective,
        fingerprint="fp1",
        reason_code="checks_failed",
        canonical=canonical,
        wake_instructions=monitor.wake_instructions,
        budget_note="",
    )


def test_a_typed_wake_says_what_todays_engine_says_and_no_check_name() -> None:
    names = {"failed": ["build <secret-name>", "lint"], "pending": ["e2e"]}
    canonical = {"head_revision": "abc", "state": "open", "checks": names}
    wake = {
        "fingerprint": "fp1",
        "reason_code": "checks_failed",
        "facts": {"head_revision": "abc", "state": "open", "checks": {"failed": 2, "pending": 1}},
    }
    monitor = _monitor()

    event = pr_watch.wake_text(ROW, monitor, wake, now=DAY + 60)

    assert event == _old_typed(monitor, canonical)
    assert "secret-name" not in event and "lint" not in event


def _gated(**monitor: Any) -> tuple[NudgeLoop, pr_watch_gated.GatedLoop]:
    fields: dict[str, Any] = {
        "id": ROW,
        "slot_key": "chat-1-abc",
        "message": "Drive the PR to green.",
        "max_cycles": 10,
        "cycle_count": 3,
        "created_ts": DAY,
    }
    old = NudgeLoop(**fields)
    new = pr_watch_gated.GatedLoop(**fields)
    old.monitor = new.monitor = _monitor(**monitor)  # type: ignore[attr-defined]
    return old, new


async def _compose(message: str, slot_key: str) -> str:
    return f"[ledger of {slot_key}]\n{message}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "monitor",
    [{}, {"terminal_pending": "success"}, {"terminal_pending": "blocked", "terminal_note": "N."}],
)
async def test_a_gated_wake_says_what_todays_engine_says(monitor: dict[str, Any]) -> None:
    old, new = _gated(**monitor)
    # Today's dashboard fire (``nudge_dashboard_fire``): the terminal line, the header,
    # then the composed body, for a chat no work-ledger news rides in.
    body = await _compose(old.message, old.slot_key)
    expected = f"{nudge_cycle_header(old)}\n{body}"
    if terminal := terminal_wake_line(old):
        expected = f"{terminal}\n\n{expected}"
    state = {"state": {}, "loop": new.dumped()}

    step = await pr_watch_gated._wake(state, new, DAY + 60, _compose)

    assert step.wake is not None
    assert step.wake["text"] == expected

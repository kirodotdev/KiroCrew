"""The waiting mark and bell note of a browser step (``dashboard.browser_step_notice``).

Pinned: neither function ever raises out to the step, whatever the dashboard
state does, and a settle with no running loop dismisses nothing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from kiro_crew.dashboard import browser_step_notice as notice


def _broken(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("the dashboard state failed")


def test_a_failing_mark_or_bell_never_fails_the_step() -> None:
    state = SimpleNamespace(
        mark_question_pending=_broken,
        clear_question_pending=_broken,
        notification_bus=SimpleNamespace(push=_broken),
        dismiss_notification=_broken,
    )
    notice.step_waiting(state, "chat-1", "w1", "Gather")
    notice.step_settled(state, "chat-1", "w1")


def test_a_settle_with_no_running_loop_dismisses_nothing() -> None:
    cleared: list[str] = []
    dismissed: list[str] = []

    async def _dismiss(*, source: str, key: str) -> None:
        dismissed.append(key)

    state = SimpleNamespace(
        clear_question_pending=lambda slot, **kw: cleared.append(kw["card_id"]),
        dismiss_notification=_dismiss,
    )
    notice.step_settled(state, "chat-1", "w1")
    assert cleared == ["w1"] and dismissed == [] and not notice._DISMISSING

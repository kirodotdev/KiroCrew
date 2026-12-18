"""A cold start's replay and the session summary read a chat's sub-agent reports and wakes.

A ``subagent`` row (a drained sub-agent report) and a ``nudge`` row (a monitor or
AutoNudge wake) each open a turn that the next assistant row answers. The replay
kept only the user, assistant and ``inject`` rows around them, and the summary's
input only the user and assistant rows, so neither held what the sub-agent found.
A wake steered into a running turn opened none and stays out of both.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.context import build_session_replay
from kiro_crew.session_summary import extract_turns, render_input

_REPORT = (
    "[Subagent completion event] The import failed because the source bucket "
    "was renamed to imports-2026."
)
_WAKE = "[auto-nudge cycle 1] Check whether the rerun finished."
_STEERED = "[auto-nudge cycle 2] Also look at the retry count."

_MESSAGES = [
    {"role": "user", "content": "Find why the nightly import failed."},
    {"role": "assistant", "content": "I asked a sub-agent to look."},
    {"role": "subagent", "content": _REPORT},
    {"role": "assistant", "content": "The sub-agent found the cause; I will update the job."},
    {"role": "nudge", "content": _WAKE, "meta": {"nudge": {"cycle": 1, "loop_id": "l1"}}},
    {"role": "assistant", "content": "Checking the rerun."},
    {
        "role": "nudge",
        "content": _STEERED,
        "meta": {"steer": True, "nudge": {"cycle": 2, "loop_id": "l1"}},
    },
    {"role": "assistant", "content": "The rerun finished."},
]
_ROWS = [{**m, "ts": f"2026-12-15T10:00:{i:02d}+00:00"} for i, m in enumerate(_MESSAGES)]


class _Log:
    def read_newest_first(self, session_key, consume, *, chained=False):
        return consume(reversed(_ROWS))

    def read_oldest_first(self, session_key, consume, *, chained=False):
        return consume(iter(_ROWS))


@pytest.mark.parametrize("live_window", [False, True])
def test_the_replay_keeps_a_report_and_a_wake_in_place(live_window: bool) -> None:
    pending = [] if live_window else None
    log: Any = _Log()
    text = build_session_replay(log, "dashboard:x", pending_messages=pending)

    assert text is not None
    in_order = [
        "I asked a sub-agent",
        f"Subagent: {_REPORT}",
        "The sub-agent found",
        f"Nudge: {_WAKE}",
        "Checking the rerun.",
    ]
    assert [line for line in in_order if line in text] == in_order
    assert [text.index(line) for line in in_order] == sorted(text.index(line) for line in in_order)
    assert _STEERED not in text


def test_the_wake_a_turn_answers_is_left_out_of_that_turns_replay() -> None:
    """The fire hands its turn the wake row it wrote (a banner row's text is not the
    prompt, so the turn cannot find it by text); that turn's cold-start replay leaves
    the row out, as it does a person's message, and keeps the earlier wake.
    """
    current = {
        "role": "nudge",
        "content": "[auto-nudge cycle 3]\ncycle ran",
        "meta": {"nudge": {"cycle": 3, "loop_id": "l1"}},
        "ts": "2026-12-15T10:00:09+00:00",
    }
    log: Any = _Log()
    text = build_session_replay(
        log, "dashboard:x", pending_messages=[current], current_message=current
    )

    assert text is not None
    assert f"Nudge: {_WAKE}" in text
    assert "cycle ran" not in text


def test_the_summary_reads_a_report_and_a_wake_as_automation() -> None:
    turns = extract_turns(_ROWS)

    assert [(t.role, t.injected, t.user_turn) for t in turns] == [
        ("user", False, 1),
        ("assistant", False, None),
        ("user", True, None),
        ("assistant", False, None),
        ("user", True, None),
        ("assistant", False, None),
        ("assistant", False, None),
    ]
    assert (turns[2].text, turns[4].text) == (_REPORT, _WAKE)
    assert f"[automation, not the user]\n{_REPORT}" in render_input(turns)

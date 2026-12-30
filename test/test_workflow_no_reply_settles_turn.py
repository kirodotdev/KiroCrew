"""A workflow's turn that Kiro Agent sent no reply to is complete, not interrupted.

Such a turn sends no prompt of its own, so its transcript is an opener and the
``workflow_no_reply`` notice. Read as an interruption it offered Resume and filed
the chat under "interrupted session" although nothing was lost. The browser's
mirror, ``selectTurnInterrupted``, is pinned in ``chatSlice.continuable.test.ts``.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard.state import is_turn_interrupted

_OPENER = {"role": "user", "content": "Observe workflow"}
_NO_REPLY = {
    "role": "notice",
    "content": "Kiro Agent did not reply to the workflow in this chat.",
    "meta": gn.gateway_notice_meta(gn.GATEWAY_NOTICE_WORKFLOW_NO_REPLY),
}


def test_the_no_reply_row_ends_its_turn():
    assert is_turn_interrupted([_OPENER, _NO_REPLY]) is False


@pytest.mark.parametrize(
    ("later", "interrupted"),
    [
        ([{"role": "user", "content": "again"}], True),
        ([{"role": "subagent", "content": "[sub-agent completion]"}], True),
        ([{"role": "error", "content": "Connection lost"}], True),
        (
            [{"role": "user", "content": "again"}, {"role": "assistant", "content": "ok"}],
            False,
        ),
    ],
    ids=["unanswered-message", "subagent-completion", "error", "answered-message"],
)
def test_what_follows_the_row_decides_for_itself(later, interrupted):
    assert is_turn_interrupted([_OPENER, _NO_REPLY, *later]) is interrupted


def test_another_notice_does_not_end_a_turn():
    other = {"role": "notice", "content": "wait", "meta": gn.gateway_notice_meta("other")}
    assert is_turn_interrupted([_OPENER, other]) is True

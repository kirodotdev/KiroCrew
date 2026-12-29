"""A sub-agent card under the assistant role is not the reply of the turn above it.

A restart that cuts a chat waiting for its sub-agents leaves the interruption row
first and the runs' orphan notices below it. Pins that ``is_turn_interrupted``, the
boot's resume and the "install removed" reading look through those cards, on the full
row and on the sidebar's bounded tail, and that a finished or stopped turn above a card
still offers nothing. The scans that pick the recovery for the newest error read the
cards the same way. The browser's twin is pinned in
``website/src/test/chatSlice.continuable.test.ts``.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_resume_all_helpers import dispatched_fixture  # noqa: F401
from chat_resume_all_helpers import _drain, _frames
from chat_test_helpers import _make_state

from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY
from kiro_crew.dashboard import chat_resume_all, restart_resume
from kiro_crew.dashboard.chat_handlers import session_start_failure_streak, unsent_resend
from kiro_crew.dashboard.chat_persistence_parts.restore_drivers import _display_tail
from kiro_crew.dashboard.chat_utils import SESSION_START_FAILED_KIND, USAGE_LIMIT_KIND
from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_INSTALL_REMOVED,
    gateway_notice_meta,
)
from kiro_crew.dashboard.limit_continue import usage_limit_row
from kiro_crew.dashboard.state import is_turn_interrupted
from kiro_crew.subagent_completion_meta import OUTCOME_FAILED, single_completion_meta

_CARD_TEXT = (
    "[Subagent completion event]\n"
    "Agent `7c2e91ab` failed: lost to gateway restart\n"
    "Task: count the files\n"
    "No result was captured before the restart."
)
_USER = {"role": "user", "content": "use two sub-agents and wait for both"}
_TOOL = {"role": "tool", "content": "Tool: @kirocrew-core/spawn_sub_agents"}
_CUT = {"role": "error", "content": "This turn was interrupted when the app restarted."}
_CARD = {
    "role": "assistant",
    "content": _CARD_TEXT,
    "meta": {
        SUBAGENT_COMPLETION_META_KEY: single_completion_meta(
            agent_id="7c2e91ab", outcome=OUTCOME_FAILED
        )
    },
}
_STOP = {"role": "system", "content": "Stopped", "meta": {"kind": "stop_event"}}
_REPLY = {"role": "assistant", "content": "Started both."}


@pytest.mark.parametrize(
    ("rows", "interrupted"),
    [
        ([_USER, _TOOL, _CUT, _CARD, _CARD], True),
        ([_USER, _TOOL, _CARD], True),
        ([_USER, _REPLY, _CARD], False),
        ([_USER, _TOOL, _STOP, _CARD], False),
        ([_USER, _CUT, _CARD, {"role": "user", "content": "go on"}, _REPLY], False),
        (
            [_USER, {"role": "assistant", "content": "[Subagent completion event] is a header."}],
            False,
        ),
    ],
    ids=["cut", "cut-no-error-row", "finished", "stopped", "answered-later", "reply-names-header"],
)
def test_the_rows_above_the_card_decide(rows, interrupted):
    assert is_turn_interrupted(rows) is interrupted
    assert is_turn_interrupted(_display_tail(rows)) is interrupted


def test_the_boot_resumes_a_chat_whose_orphan_notices_landed_first(
    tmp_path, dispatched, monkeypatch
):
    state = _make_state(tmp_path)
    for name, rows in {
        "waiting": [_USER, _TOOL, _CUT, _CARD, _CARD],
        "finished": [_USER, _REPLY, _CARD],
        "stopped": [_USER, _TOOL, _STOP, _CARD],
    }.items():
        slot = state.get_or_create_slot(name)
        for row in rows:
            slot.append(row["role"], row["content"], "", meta=row.get("meta"))
    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "resume-intent.json")
    restart_resume.write_intent(["waiting", "finished", "stopped"])
    frames = _frames(state)

    async def _boot() -> None:
        await restart_resume.resume_after_restart(state)
        await _drain(state)

    asyncio.run(_boot())

    done = [(c.args[0], c.args[1]["resumed"]) for c in frames.call_args_list]
    assert done == [(chat_resume_all.RESUME_ALL_DONE_FRAME, ["waiting"])]
    dispatched.started.assert_awaited_once()


def test_the_install_removed_card_is_read_past_a_sub_agent_card(tmp_path):
    slot = _make_state(tmp_path).get_or_create_slot("cut")
    slot.append("user", "go on", "")
    slot.append("error", "gone", "", meta=gateway_notice_meta(GATEWAY_NOTICE_INSTALL_REMOVED))
    slot.append("assistant", _CARD_TEXT, "", meta=_CARD["meta"])

    assert restart_resume.cut_by_removed_install(slot) is True


def test_the_recovery_of_the_error_above_a_sub_agent_card_stands():
    failed_start = {"role": "error", "content": "x", "meta": {"kind": SESSION_START_FAILED_KIND}}
    limit = {"role": "error", "content": "limit", "meta": {"kind": USAGE_LIMIT_KIND}}
    unsent = {"role": "error", "content": "memory_unavailable"}

    assert session_start_failure_streak([_USER, failed_start, failed_start, _CARD]) == 2
    assert usage_limit_row([_USER, limit, _CARD]) == limit["meta"]
    assert unsent_resend([_USER, unsent, _CARD], (unsent, "the prompt", {})) == ("the prompt", {})


def test_a_reply_worded_like_the_card_ends_the_usage_limit_wait():
    limit = {"role": "error", "content": "limit", "meta": {"kind": USAGE_LIMIT_KIND}}
    reply = {"role": "assistant", "content": _CARD_TEXT, "meta": {}}

    assert usage_limit_row([_USER, limit, reply]) is None

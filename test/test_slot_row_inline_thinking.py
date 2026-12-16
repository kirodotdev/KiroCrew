"""The sidebar row reads an assistant reply the way its chat bubble draws it.

A model with no separate reasoning channel writes its scratchpad into the reply as
an inline ``<thinking>`` block. The chat bubble hides that block
(``extractInlineThinking`` in ``website/src/app-sdk/protocol/inlineThinking.ts``)
and reads the composer chips from what is left (``deriveFollowUpOptions``). The
row ``serialize_slots`` builds for the sidebar, ``GET /api/chat/slots`` and the
slots frame must read the same text: its preview must not quote the scratchpad,
and an ``[OPTIONS:]`` line the model only planned inside it is no ask.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.session_map import SessionMap

#: Fixed stamps, read against a projection clock frozen one minute later, so an
#: ``[OPTIONS:]`` reply is fresh on any day the suite runs (an ending older than
#: ``OPTIONS_WAITING_MAX_AGE_SECS`` is not waiting).
_T0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc)
_TS = [(_T0 + timedelta(seconds=i)).isoformat() for i in range(6)]
_CLOCK = SimpleNamespace(
    time=lambda: (_T0 + timedelta(minutes=1)).timestamp(), monotonic=time.monotonic
)

#: The scratchpad plans an ask; the answer the bubble draws asks nothing.
_PLANNED_ASK = (
    "<thinking>\n"
    "The user may want a choice here, so I could end with:\n"
    "[OPTIONS: Merge now | Wait for CI]\n"
    "But the merge already went through.\n"
    "</thinking>\n"
    "Merged the pull request; CI is green."
)

#: A real ask after a scratchpad: the chips and the preview are the answer's.
_REAL_ASK = (
    "<thinking>\n"
    "Let me think about which release branch this belongs on.\n"
    "</thinking>\n"
    "Which branch should I cut the release from?\n"
    "[OPTIONS: main | release-2.4]"
)


@pytest.fixture(name="state")
def _state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.slot_projection.time", _CLOCK)
    sessions = MagicMock(count=0)
    sessions._session_map = SessionMap()
    state = DashboardState(
        sessions=sessions, crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    monkeypatch.setattr(state, "is_yolo_active", lambda: False)
    return state


def _row(state: DashboardState, key: str, reply: str) -> dict:
    slot = state.get_or_create_slot(key)
    slot.append("user", "status?", "msg", _TS[0], broadcast=False)
    slot.append("assistant", reply, "msg msg-a", _TS[1], broadcast=False)
    for row, ts in zip(slot.messages[-2:], _TS[:2], strict=True):
        row["ts"] = ts
    rows = [row for row in state.serialize_slots() if row["key"] == key]
    assert len(rows) == 1
    return rows[0]


def test_a_planned_ask_inside_the_scratchpad_is_no_ask(state: DashboardState) -> None:
    row = _row(state, "chat-planned", _PLANNED_ASK)
    # The bubble draws no chip, so the row offers none and is not "Waiting on you".
    assert row["options"] == []
    assert row["has_options"] is False
    assert row["prompt_preview"] == ""
    # An idle chat whose newest reply is the agent's, as any finished reply.
    assert row["waiting_for_input"] is True
    # The preview quotes the answer the bubble draws, not the scratchpad.
    assert "<thinking>" not in row["last_message"]
    assert row["last_message"].startswith("Merged the pull request")


def test_a_real_ask_after_a_scratchpad_keeps_its_choices(state: DashboardState) -> None:
    row = _row(state, "chat-real", _REAL_ASK)
    assert row["options"] == ["main", "release-2.4"]
    assert row["has_options"] is True
    assert "thinking" not in row["prompt_preview"]
    assert row["prompt_preview"].startswith("Which branch should I cut")
    assert "<thinking>" not in row["last_message"]
    assert row["last_message"].startswith("Which branch should I cut")


@pytest.mark.parametrize("n", [1, 20, 100])
def test_every_scratchpad_chat_in_the_list_reads_its_answer(state: DashboardState, n: int) -> None:
    for i in range(n):
        _row(state, f"chat-{i}", _PLANNED_ASK)
    rows = state.serialize_slots()
    # Count the rows that quote a scratchpad or offer a planned ask: none.
    quoting = sum(1 for row in rows if "<thinking>" in row["last_message"])
    offering = sum(1 for row in rows if row["has_options"])
    assert (len(rows), quoting, offering) == (n, 0, 0)


def test_a_reply_without_a_block_is_unchanged(state: DashboardState) -> None:
    row = _row(state, "chat-plain", "Pick one\n[OPTIONS: A | B]")
    assert (row["options"], row["has_options"], row["last_message"]) == (
        ["A", "B"],
        True,
        "Pick one",
    )


def test_a_reply_that_is_only_a_block_falls_back_as_a_zero_width_reply_does(
    state: DashboardState,
) -> None:
    # The bubble draws only the folded reasoning row and no chip, so the preview
    # falls back to the prompt above it, as it does for a zero-width reply.
    block = _row(state, "chat-block", "<thinking>\n[OPTIONS: A | B]\n</thinking>")
    blank = _row(state, "chat-blank", "\u200b")
    assert (block["last_message"], block["options"], block["has_options"]) == ("status?", [], False)
    assert block["last_message"] == blank["last_message"]


@pytest.mark.parametrize(
    ("reply", "preview", "options"),
    [
        # A block inside a code fence is code the bubble draws.
        (
            "Example:\n```\n<thinking> x </thinking>\n```\nThat is the tag.",
            "Example: (code) That is the tag.",
            [],
        ),
        # A tag quoted in prose is the answer, not a scratchpad.
        (
            "Wrap it as a <thinking> tag in prose.",
            "Wrap it as a <thinking> tag in prose.",
            [],
        ),
        # A finished reply keeps an unclosed opener, as extractInlineThinking does.
        ("<thinking> never closed\n[OPTIONS: P | Q]", "<thinking> never closed", ["P", "Q"]),
    ],
    ids=["fenced", "quoted-in-prose", "unclosed-opener"],
)
def test_a_tag_the_bubble_draws_stays_in_the_row(
    state: DashboardState, reply: str, preview: str, options: list[str]
) -> None:
    row = _row(state, "chat-kept", reply)
    assert (row["last_message"], row["options"]) == (preview, options)


def test_a_user_row_with_a_block_is_unchanged(state: DashboardState) -> None:
    # A user bubble is not split, so its row keeps the text as sent.
    slot = state.get_or_create_slot("chat-user")
    slot.messages.append({"role": "assistant", "content": "ok", "ts": _TS[0]})
    sent = "<thinking> mine </thinking> please"
    slot.messages.append({"role": "user", "content": sent, "ts": _TS[1]})
    (row,) = [row for row in state.serialize_slots() if row["key"] == slot.key]
    assert (row["last_message"], row["last_conv_role"]) == (sent, "user")

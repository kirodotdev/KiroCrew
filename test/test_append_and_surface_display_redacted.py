"""A user row no person typed reaches an open chat once, with the display redaction.

``append_and_surface(..., display_redacted=True)`` stores the row as given and sends
one identified ``chat_message`` frame whose content, and the carried user segment its
meta repeats, are redacted the way a non-user row is. Real ``DashboardState`` slot.
"""

from __future__ import annotations

from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_utils_injected_rows import CARRIED_USER_SEGMENT_META_KEY
from kiro_crew.dashboard.state import append_and_surface
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.mark.parametrize("reader", [False, True], ids=["no-reader", "reader"])
def test_one_redacted_frame_and_the_row_kept_as_given(tmp_path, reader):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("open-chat")
    slot._has_reader = reader
    appended: list[Any] = []
    slot._on_message = lambda key, msg: appended.append(msg)
    frames: list[dict[str, Any]] = []
    state.broadcast_ws = lambda kind, payload: (
        frames.append(payload) if kind == "chat_message" else None
    )
    secret = github_classic(seed=11)
    text = f"earlier answer: {secret}"
    row = append_and_surface(
        state,
        slot,
        "user",
        text,
        "msg msg-u",
        meta={CARRIED_USER_SEGMENT_META_KEY: text},
        broadcast_user=True,
        display_redacted=True,
    )
    shown = [secret in f["content"] or secret in str(f.get("meta")) for f in frames]
    assert (row["content"], appended, shown, frames[0]["meta"]["mid"]) == (
        text,
        [],
        [False],
        row["meta"]["mid"],
    )

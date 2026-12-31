"""``newest_error_is_sign_in``: the sidebar row of a chat whose last turn ended on a sign-in error.

The row reads "Turn interrupted · Sign in, then Resume" when the slot summary
carries ``interrupted_by_sign_in``. The composer answers the same question in the
browser (``authRequiredIsNewest``), so both are held to one shared table.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.chat_utils_injected_rows import AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.state_parts import transcript_rows

_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "sign_in_newest_rows.json").read_text(encoding="utf-8")
)["cases"]

_SIGN_IN_ERROR = {"role": "error", "content": "Not signed in.", "meta": {"kind": "auth_required"}}


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_answers_the_shared_table(case: dict) -> None:
    assert transcript_rows.newest_error_is_sign_in(case["rows"]) is case["expected"]


def test_reads_the_kinds_chat_utils_stamps() -> None:
    assert transcript_rows._SIGN_IN_KINDS == (AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND)


def test_the_slot_summary_carries_it_beside_interrupted() -> None:
    slot = _ChatSlot("chat-1")
    slot.messages = [{"role": "user", "content": "hello"}, dict(_SIGN_IN_ERROR)]
    row = slot.to_dict()
    assert row["interrupted"] is True
    assert row["interrupted_by_sign_in"] is True


@pytest.mark.parametrize(
    ("row", "failed"),
    [
        ({"role": "error", "content": "Connection dropped."}, True),
        (dict(_SIGN_IN_ERROR), True),
        (
            {"role": "error", "content": "cut", "meta": {"kind": "gateway_restart_interruption"}},
            False,
        ),
        ({"role": "error", "content": "cut", "kind": "chat_close_interruption"}, False),
        (None, False),
    ],
)
def test_the_slot_summary_tells_an_error_from_a_restart_or_a_close(row, failed) -> None:
    slot = _ChatSlot("chat-1")
    slot.messages = [{"role": "user", "content": "hello"}, *([row] if row else [])]
    summary = slot.to_dict()
    assert summary["interrupted"] is True
    assert summary["interrupted_by_error"] is failed


def test_the_slot_summary_keeps_the_cut_turn_label_after_a_wake_fails() -> None:
    from kiro_crew.dashboard.cut_turn import cut_turn_end

    slot = _ChatSlot("chat-1")
    slot.messages = [
        {"role": "user", "content": "hello"},
        {"role": "error", "content": "cut", "meta": {"kind": "gateway_restart_interruption"}},
        {"role": "inject", "content": "scheduled check", "meta": {"injectKind": "cron"}},
        {"role": "error", "content": "Connection dropped."},
    ]
    assert cut_turn_end(slot.messages) == 2
    summary = slot.to_dict()
    assert summary["interrupted"] is True
    assert summary["interrupted_by_error"] is False


def test_the_cut_off_kinds_are_the_ones_a_restart_and_a_close_write() -> None:
    from kiro_crew.dashboard import cut_turn

    assert set(transcript_rows._CUT_OFF_KINDS) == cut_turn._CUT_KINDS


def test_a_running_turn_is_never_flagged() -> None:
    # The sign-in error is still the newest row, but a turn is running again.
    slot = _ChatSlot("chat-1")
    slot.messages = [{"role": "user", "content": "hello"}, dict(_SIGN_IN_ERROR)]
    slot.task = SimpleNamespace(done=lambda: False)
    row = slot.to_dict()
    assert row["interrupted"] is False
    assert row["interrupted_by_sign_in"] is False


#: The text-less row a turn's file changes ride on, written after the turn's error row.
_FILE_CHANGES_ROW = {
    "role": "assistant",
    "content": "",
    "meta": {"file_changes": [{"path": "notes.md"}]},
}


def test_the_slot_summary_reads_past_the_row_a_turns_file_changes_ride_on() -> None:
    slot = _ChatSlot("chat-1")
    slot.messages = [
        {"role": "user", "content": "edit the notes"},
        dict(_SIGN_IN_ERROR),
        dict(_FILE_CHANGES_ROW),
    ]
    row = slot.to_dict()
    assert row["interrupted"] is True
    assert row["interrupted_by_sign_in"] is True


def test_a_restart_adds_no_row_after_a_sign_in_error_the_file_changes_row_follows(
    tmp_path, monkeypatch
) -> None:
    """A marker that outlived its process after the turn's error row and its file
    changes landed: the turn already ends on an error, so no restart row is added."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.slot_persistence.turn_marker import _reconcile_local_turn_marker

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    slot = _make_state(tmp_path).get_or_create_slot("s1")
    slot.append("user", "edit the notes", broadcast=False)
    slot.append(
        "error", "Not signed in.", "msg msg-err", broadcast=False, meta={"kind": "auth_required"}
    )
    slot.append("assistant", "", "msg msg-a", broadcast=False, meta=dict(_FILE_CHANGES_ROW["meta"]))
    before = len(slot.messages)
    assert _reconcile_local_turn_marker(slot, 1) is True
    assert len(slot.messages) == before
    assert transcript_rows.newest_error_is_sign_in(slot.messages) is True


def test_a_restart_lands_its_row_after_a_later_turns_file_changes() -> None:
    """A later turn with no opener row that ran tools and only changed files did not
    end on the older error, so the restart row is owed."""
    from kiro_crew.dashboard.slot_persistence.turn_marker import _latest_turn_shows_an_error

    rows = [
        {"role": "user", "content": "edit the notes"},
        dict(_SIGN_IN_ERROR),
        {"role": "tool", "content": "fs_write notes.md"},
        dict(_FILE_CHANGES_ROW),
    ]
    assert _latest_turn_shows_an_error(rows) is False
    assert _latest_turn_shows_an_error(rows[:2] + rows[3:]) is True


def test_the_walk_drops_only_a_file_changes_row_that_follows_an_error_row() -> None:
    from kiro_crew.dashboard.system_notices import newest_first_past_file_changes_row

    error = dict(_SIGN_IN_ERROR)
    notice = {"role": "notice", "content": "Fell back."}
    tool = {"role": "tool", "content": "fs_write notes.md"}
    files, older_files = dict(_FILE_CHANGES_ROW), dict(_FILE_CHANGES_ROW)

    def walk(rows: list) -> list:
        return list(newest_first_past_file_changes_row(rows))

    assert walk([error, notice, files]) == [notice, error]
    assert walk([error, tool, files]) == [files, tool, error]
    assert walk([error, older_files, files]) == [files, error]
    assert walk([files]) == [files]
    assert walk([notice, files]) == [files, notice]

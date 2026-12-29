"""The storage inventory quotes and counts only the rows the chat still holds.

A rewind (edit and resend) or a regenerate rewrites the transcript and archives
the rows it dropped as a ``reason="compact"`` segment; a ``foreign-dedup``
segment holds copies of rows the live file still carries. History pages back
only ``reason="rotate"`` segments, in their stamp order
(``read_messages_chained_full``), so the digest's first message and turn count
must come from the same segments, or Settings > Session storage quotes a message
the person replaced and counts turns twice.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.history import ARCHIVE_DIR_NAME, ConversationLog
from kiro_crew.history_files import _archive_lines
from kiro_crew.session_digest import SessionDigest, digest

KEY = "dashboard_chat-rewound"


def _line(record: dict) -> str:
    return json.dumps(record) + "\n"


def _segment(sessions: Path, lines: list[dict], reason: str, stamp: str) -> None:
    """Archive *lines* through the real writer, then give the segment a fixed stamp."""
    written = _archive_lines(KEY, [_line(r) for r in lines], reason=reason, base=sessions)
    assert written is not None
    written.rename(written.with_name(f"{KEY}__{stamp}.jsonl"))


def _live(sessions: Path, lines: list[dict]) -> None:
    meta = {"_type": "metadata", "created_at": "x", "last_consolidated": 0}
    (sessions / f"{KEY}.jsonl").write_text(
        "".join(_line(r) for r in [meta, *lines]), encoding="utf-8"
    )


def _history_users(sessions: Path) -> list[str]:
    log = ConversationLog(base_dir=sessions)
    return [m["content"] for m in log.read_messages_chained_full(KEY) if m.get("role") == "user"]


def _digest(tmp_path: Path) -> SessionDigest:
    with (
        patch("kiro_crew.session_digest.data_home", return_value=tmp_path),
        patch("kiro_crew.session_digest.kiro_sessions_dir", return_value=tmp_path / "cli"),
    ):
        return digest(KEY, (KEY,), "sid-none")


def test_rows_a_rewind_discarded_are_not_quoted_or_counted(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    # The person sent a first message, got a reply, then edited the first
    # message and sent it again: the rewrite archived the two rows it dropped.
    _segment(
        sessions,
        [
            {"role": "user", "content": "Delete the prod bucket", "ts": "t1"},
            {"role": "assistant", "content": "Deleting...", "ts": "t2"},
        ],
        "compact",
        "20261201-090000",
    )
    # Days later a size rotation moved the chat's head aside: these ARE the
    # chat's own rows.
    _segment(
        sessions,
        [
            {"role": "user", "content": "List the prod buckets", "ts": "t3"},
            {"role": "assistant", "content": "Here they are", "ts": "t4"},
        ],
        "rotate",
        "20261205-090000",
    )
    _live(
        sessions,
        [
            {"role": "user", "content": "Thanks", "ts": "t5"},
            {"role": "assistant", "content": "You're welcome", "ts": "t6"},
        ],
    )

    assert _history_users(sessions) == ["List the prod buckets", "Thanks"]
    result = _digest(tmp_path)
    assert result.first_message == "List the prod buckets"
    assert result.turns == 2


def test_a_deduped_copy_of_a_live_row_is_counted_once(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    hello = {"role": "user", "content": "hello", "ts": "t1"}
    _segment(sessions, [hello], "foreign-dedup", "20261201-090000")
    _live(sessions, [hello, {"role": "assistant", "content": "hi", "ts": "t2"}])

    assert _history_users(sessions) == ["hello"]
    assert _digest(tmp_path).turns == 1


def test_same_second_segments_are_read_in_historys_order(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    # Two rotations in one second: the writer names the later one ``-1``,
    # which a sort by file name puts before the earlier one.
    _segment(
        sessions, [{"role": "user", "content": "first", "ts": "t1"}], "rotate", "20261201-090000"
    )
    _segment(
        sessions, [{"role": "user", "content": "second", "ts": "t2"}], "rotate", "20261201-090000-1"
    )
    _live(sessions, [{"role": "user", "content": "third", "ts": "t3"}])

    assert _history_users(sessions) == ["first", "second", "third"]
    result = _digest(tmp_path)
    assert result.first_message == "first"
    assert result.turns == 3


@pytest.mark.parametrize(
    "header",
    ['{"_type": "archive", "reason": "compact"', "[]"],
    ids=["cut-off", "not-an-object"],
)
def test_a_segment_whose_header_proves_no_rotation_is_not_read(tmp_path: Path, header: str) -> None:
    sessions = tmp_path / "sessions"
    archive = sessions / ARCHIVE_DIR_NAME
    archive.mkdir(parents=True)
    # Damage of any kind leaves no proof the rows are the chat's own: History
    # refuses the page and search skips the segment.
    (archive / f"{KEY}__20261201-090000.jsonl").write_text(
        header + "\n" + _line({"role": "user", "content": "Delete the prod bucket", "ts": "t1"}),
        encoding="utf-8",
    )
    _live(sessions, [{"role": "user", "content": "Thanks", "ts": "t2"}])

    with pytest.raises(OSError):
        _history_users(sessions)
    result = _digest(tmp_path)
    assert result.first_message == "Thanks"
    assert result.turns == 1

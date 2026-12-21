"""A role-filtered tail read answers every row the transcript holds, never fewer.

``recent`` (and its guarded twin ``derive_recent``, the read ``get_chat_session``
makes) serves a cold transcript from a geometrically grown tail
(``_read_tail_messages``). The tail starts at ``max(_TAIL_MIN_BYTES,
max_messages * _TAIL_AVG_MSG_BYTES * 2)`` and grows four times over, for at most
``_TAIL_MAX_GROWTHS`` reads. For 1 to 8 messages the sixth window is 8 MiB, under
the 10 MiB size-rotation budget, so the last read takes the whole file: a
transcript whose last 8 MiB are tool rows (one long worker turn) still answers
its user and assistant messages, and ``get_chat_session`` shows them.

The test counts the messages each read returns against the full read's answer.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import history, mcp_core
from kiro_crew.history import ConversationLog
from kiro_crew.warm_task_brief_contract import WARM_TASK_BRIEF_RESULT_KIND

KEY = "dashboard_chat-7-1790000000"
SPEECH = [
    ("user", "Port the release script to the new runner"),
    ("assistant", "Ported; the runner job is green."),
    ("user", "Now ship the Windows build from the new runner"),
]
#: 86 tool rows of 100,000 characters: about 8.2 MiB, past the 8 MiB sixth window
#: for 1 to 8 messages and under the 10 MiB rotation budget.
TOOL_ROWS = 86
TOOL_BODY = "x" * 100_000


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


def _write_transcript(sessions, *, tool_rows: int = TOOL_ROWS, brief_rows: int = 0) -> None:
    sessions.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-12-16T10:00:00+00:00"})]
    for second, (role, content) in enumerate(SPEECH, start=1):
        ts = f"2026-12-16T10:00:{second:02d}+00:00"
        lines.append(json.dumps({"role": role, "content": content, "ts": ts}))
    for i in range(brief_rows):
        lines.append(
            json.dumps(
                {
                    "role": "assistant",
                    "content": f"Welcome back {i}",
                    "ts": "2026-12-16T10:00:59+00:00",
                    "meta": {"kind": WARM_TASK_BRIEF_RESULT_KIND},
                }
            )
        )
    for i in range(tool_rows):
        lines.append(
            json.dumps(
                {
                    "role": "tool",
                    "content": f"read_file {i}\n{TOOL_BODY}",
                    "ts": f"2026-12-16T10:{1 + i // 60:02d}:{i % 60:02d}+00:00",
                    "meta": {"tool_call_id": f"tc-{i}"},
                }
            )
        )
    (sessions / f"{KEY}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _full_answer(sessions, max_messages: int, roles) -> list[dict]:
    log = ConversationLog(base_dir=sessions)
    log._tail_reads = False  # the full read: the answer the tail read must give
    return log.recent(KEY, max_messages=max_messages, roles=roles)


@pytest.mark.parametrize("max_messages", [1, 3, 5, 8])
def test_role_filtered_recent_reads_past_eight_mib_of_tool_rows(tmp_path, max_messages):
    sessions = tmp_path / "sessions"
    _write_transcript(sessions)
    assert (sessions / f"{KEY}.jsonl").stat().st_size > 8 * 1024 * 1024
    roles = {"user", "assistant"}
    expected = _full_answer(sessions, max_messages, roles)
    assert len(expected) == min(max_messages, len(SPEECH))

    got = ConversationLog(base_dir=sessions).recent(KEY, max_messages=max_messages, roles=roles)

    assert len(got) == len(expected), (
        f"recent(max_messages={max_messages}) returned {len(got)} of the "
        f"{len(expected)} messages the transcript holds"
    )
    assert got == expected


def test_get_chat_session_with_a_small_count_reads_the_messages(tmp_path, monkeypatch):
    """The Bot's read: ``get_chat_session`` with ``max_messages=3``."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _write_transcript(tmp_path / "sessions")

    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": KEY, "max_messages": 3})

    assert "has no readable messages" not in out
    shown = [content for _role, content in SPEECH if content in out]
    assert shown == [content for _role, content in SPEECH], f"get_chat_session: {out[:300]!r}"


def test_brief_rows_ahead_of_the_tool_run_cost_a_few_reads(tmp_path):
    """Brief rows are dropped after the tail read, so a whole-file tail read with
    many of them repeats a number of times that grows with their log, not their count."""
    sessions = tmp_path / "sessions"
    brief_rows = 20
    _write_transcript(sessions, brief_rows=brief_rows)
    roles = {"user", "assistant"}
    log = ConversationLog(base_dir=sessions)
    reads = 0
    real = log._read_tail_messages

    def counting(path, max_messages, roles):
        nonlocal reads
        reads += 1
        return real(path, max_messages, roles)

    log._read_tail_messages = counting  # type: ignore[method-assign]

    got = log.recent(KEY, max_messages=1, roles=roles)

    assert got == _full_answer(sessions, 1, roles)
    assert got[0]["content"] == SPEECH[-1][1]
    assert reads <= brief_rows.bit_length() + 1, reads


# Inputs an earlier window already answers, and a role no row holds.


def test_unfiltered_recent_is_unchanged(tmp_path):
    """No roles filter: every row counts, so the first tail window already answers."""
    sessions = tmp_path / "sessions"
    _write_transcript(sessions)
    got = ConversationLog(base_dir=sessions).recent(KEY, max_messages=3)
    assert got == _full_answer(sessions, 3, None)
    assert [row["role"] for row in got] == ["tool", "tool", "tool"]


def test_small_transcript_is_unchanged(tmp_path):
    """A file the first windows cover answers as before."""
    sessions = tmp_path / "sessions"
    _write_transcript(sessions, tool_rows=5)
    roles = {"user", "assistant"}
    got = ConversationLog(base_dir=sessions).recent(KEY, max_messages=3, roles=roles)
    assert got == _full_answer(sessions, 3, roles)
    assert len(got) == min(3, len(SPEECH))


def test_transcript_with_no_matching_row_is_still_empty(tmp_path):
    """A role no row has: the whole file read finds none, as the full read does."""
    sessions = tmp_path / "sessions"
    _write_transcript(sessions)
    got = ConversationLog(base_dir=sessions).recent(KEY, max_messages=3, roles={"inject"})
    assert got == [] == _full_answer(sessions, 3, {"inject"})


def test_a_file_past_the_rotation_budget_keeps_the_bounded_read(tmp_path, monkeypatch):
    """A file rotation could not shrink (one row it cannot split) is never read
    whole by the tail: its bounded last window holds only tool rows, so the
    read finds none of the speech rows at the file's head."""
    sessions = tmp_path / "sessions"
    _write_transcript(sessions)
    size = (sessions / f"{KEY}.jsonl").stat().st_size
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", size - 1)

    got = ConversationLog(base_dir=sessions).recent(
        KEY, max_messages=3, roles={"user", "assistant"}
    )

    assert got == []

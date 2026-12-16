"""A return brief quotes the request its task started from after the transcript rotated.

Past the rotation size a transcript's live file keeps only its newest lines and
its oldest rows move to ``sessions/archive/``. The brief's original request is
the genuine request at or before the task's durable start, so when that request
was among the rows that moved, the live rows alone hold none and the newest
request would be quoted instead. These tests rotate a real ``ConversationLog``
in ``tmp_path`` with the size limits lowered, the same code a 10 MB transcript
runs, and read the snapshot the brief is built from: no gateway, model or clock.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import history
from kiro_crew.dashboard import archived_prefix, warm_task_brief
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog

REQUEST = "Port the release script to the new runner"
TOKEN = github_classic(seed=11)
_FILLER = "Keep every flag that the old runner read. "
# Longer than the 4,000 character quote, with TOKEN across the place it is cut.
LONG_REQUEST = f"{REQUEST}. {_FILLER * 93}{TOKEN} {_FILLER * 10}"


@pytest.fixture
def thread(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 1024)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 6)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("chat-s1")
    monkeypatch.setattr(warm_task_brief, "read_state", lambda key: {"phase": "implementing"})
    return SimpleNamespace(conversation_log=log), slot, slot_history_key(slot)


def _task_starts_now(log, key, monkeypatch) -> None:
    """An open work item created at the newest row's time, as one made for that request."""
    created_at = log.read_messages_chained(key)[-1]["ts"]
    item = SimpleNamespace(
        item_id="it_1",
        title="Port the script",
        state="open",
        verdict=None,
        decision="",
        worker_session_key="worker",
        status="progress",
        reason=None,
        summary="Started",
        artifacts={},
        last_report_at=created_at,
        created_at=created_at,
        closed_at=None,
        decided_at=None,
    )
    monkeypatch.setattr(warm_task_brief, "task_records", lambda key: (None, [item]))


def _work(log, key, rows, **meta) -> None:
    for i in range(rows):
        log.append(key, "assistant", f"progress {i} " + "y" * 60, **meta)


def _live_texts(log, key) -> list[str]:
    return [row["content"] for row in log.read_messages_chained(key)]


def test_the_original_request_is_read_from_the_archived_head(thread, monkeypatch):
    state, slot, key = thread
    log = state.conversation_log
    log.append(key, "user", REQUEST)
    _task_starts_now(log, key, monkeypatch)
    _work(log, key, 12)
    log.append(key, "user", "continue")
    assert REQUEST not in _live_texts(log, key), "the request must have rotated out"

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request == REQUEST
    # The rest of the snapshot still reads the live rows only.
    assert REQUEST not in [turn.text for turn in snapshot.turns]


@pytest.mark.parametrize("started", [True, False])
def test_live_rows_with_no_request_take_it_and_its_time_from_the_archive(
    thread, monkeypatch, started
):
    """The agent worked past the rotation size after the owner's only request,
    on a task with a recorded start or on one with none."""
    state, slot, key = thread
    log = state.conversation_log
    log.append(key, "user", REQUEST)
    asked_at = log.read_messages_chained(key)[-1]["ts"]
    if started:
        _task_starts_now(log, key, monkeypatch)
    else:
        monkeypatch.setattr(warm_task_brief, "task_records", lambda key: (None, []))
    _work(log, key, 12)
    assert not any(row["role"] == "user" for row in log.read_messages_chained(key))

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request == REQUEST
    # The owner's last message counts toward the time away, as a live one does.
    assert snapshot.last_user_at == warm_task_brief._row_epoch(asked_at)


def test_a_later_chain_members_archived_request_beats_an_older_live_one(thread, monkeypatch):
    """The live rows hold an older request before the start, from the tab's first transcript."""
    state, slot, key = thread
    log = state.conversation_log
    log.append("dashboard:chat-first", "user", "an older request", tab_id="tab-1")
    log.append("dashboard:chat-first", "assistant", "done", tab_id="tab-1")
    log.append(key, "user", REQUEST, tab_id="tab-1")
    _task_starts_now(log, key, monkeypatch)
    _work(log, key, 12, tab_id="tab-1")
    log.append(key, "user", "continue", tab_id="tab-1")
    assert log.chain_mid_rotation(key), "the later member must have rotated"
    assert "an older request" in _live_texts(log, key)

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request == REQUEST


def test_an_archived_request_is_redacted_whole_before_the_quote_cuts_it(thread, monkeypatch):
    """The owner's only request rotated out, longer than the quote, with a token
    across the cut: no piece of the token is quoted, nor in the goal."""
    state, slot, key = thread
    log = state.conversation_log
    # A prebuilt row is stored as given, so the token reaches the archive whole.
    log.append(key, "user", LONG_REQUEST, entry={"role": "user", "content": LONG_REQUEST})
    _task_starts_now(log, key, monkeypatch)
    _work(log, key, 12)
    assert not any(row["role"] == "user" for row in log.read_messages_chained(key))
    start = LONG_REQUEST.index(TOKEN)
    cut = len(warm_task_brief._bounded_request(LONG_REQUEST).split("\n[... ")[0])
    assert start + 4 < cut < start + len(TOKEN), "the token must cross the cut"

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request.startswith(f"{REQUEST}. {_FILLER}")
    piece = TOKEN[4 : cut - start]
    assert piece not in snapshot.original_request
    assert piece not in warm_task_brief._goal(snapshot)


@pytest.mark.parametrize("rotated", [True, False])
def test_a_return_the_live_rows_answer_reads_no_archive(thread, monkeypatch, rotated):
    """Rotated with the starting request still live, or never rotated with no
    request at or before the start: the live rows answer."""
    state, slot, key = thread
    log = state.conversation_log
    if rotated:
        _work(log, key, 12)
        log.append(key, "user", REQUEST)
        _task_starts_now(log, key, monkeypatch)
        expected = REQUEST
    else:
        log.append(key, "assistant", "ready")
        _task_starts_now(log, key, monkeypatch)
        log.append(key, "user", REQUEST)
        expected = "continue"
    log.append(key, "user", "continue")
    assert bool(log.read_rotated_messages_chained(key)) is rotated

    def no_full_read(key):
        raise AssertionError("the archived head was read")

    monkeypatch.setattr(log, "derive_messages_chained_full_with_keys", no_full_read)
    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request == expected


def test_an_unreadable_archive_leaves_the_live_answer(thread, monkeypatch):
    state, slot, key = thread
    log = state.conversation_log
    log.append(key, "user", REQUEST)
    _task_starts_now(log, key, monkeypatch)
    _work(log, key, 12)
    log.append(key, "user", "continue")

    def unlistable(conv_log, key):
        raise PermissionError("archive")

    monkeypatch.setattr(archived_prefix, "count", unlistable)
    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert snapshot.original_request == "continue"

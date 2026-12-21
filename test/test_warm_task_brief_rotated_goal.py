"""The return brief's goal line names the owner's newest request after the transcript rotated.

With no goal in the work or session ledger, the goal line (and the "Checking ...
for <goal>" caption) is the owner's newest genuine message (``_goal``). Past the
rotation size the live file keeps only its newest lines, so every owner message
can move to the archive, or a later tab-chain member can rotate while an older
member keeps a live request. The goal line reads the same turns as the owner's
last message time (``last_user_at``), the archived head included, so it names the
owner's newest request, never the task's starting request or an older file's
message. These tests rotate a real ``ConversationLog`` in ``tmp_path`` with the
size limits lowered (the same code a 10 MB transcript runs) and count which
request the goal line names: no gateway, model or clock.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import history
from kiro_crew.dashboard import warm_task_brief
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog

FIRST = "Port the release script to the new runner"
NEWEST = "Also ship the Windows build from the new runner"


@pytest.fixture
def thread(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 1024)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 6)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("chat-s1")
    monkeypatch.setattr(warm_task_brief, "read_state", lambda key: {"phase": "implementing"})
    return SimpleNamespace(conversation_log=log), slot, slot_history_key(slot)


def _task_starts_now(log, key, monkeypatch, *, conductor_goal: str | None = None) -> None:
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
    record = None
    if conductor_goal is not None:
        record = SimpleNamespace(
            slot_key="chat-s1",
            goal=conductor_goal,
            round=1,
            depth=0,
            parent_item=None,
            generation=1,
            goal_version=0,
            created_at=created_at,
            created_total=1,
            concurrency_cap=2,
        )
    monkeypatch.setattr(warm_task_brief, "task_records", lambda key: (record, [item]))


def _work(log, key, rows, **meta) -> None:
    for i in range(rows):
        log.append(key, "assistant", f"progress {i} " + "y" * 60, **meta)


def _goal_line_names(snapshot) -> str:
    goal = warm_task_brief._goal(snapshot)
    named = [text for text in (FIRST, NEWEST, "an older request") if text in goal]
    assert len(named) == 1, goal
    return named[0]


def test_every_owner_message_rotated_out(thread, monkeypatch):
    """The owner gave the task, then a newer request; the Bot then worked past
    the rotation size. Before the rotation the goal line names NEWEST."""
    state, slot, key = thread
    log = state.conversation_log
    log.append(key, "user", FIRST)
    _task_starts_now(log, key, monkeypatch)
    log.append(key, "assistant", "Starting")
    log.append(key, "user", NEWEST)
    before = warm_task_brief._snapshot_sync(state, slot)
    assert before is not None and _goal_line_names(before) == NEWEST
    _work(log, key, 12)
    assert not any(row["role"] == "user" for row in log.read_messages_chained(key))

    after = warm_task_brief._snapshot_sync(state, slot)

    assert after is not None
    assert after.original_request == FIRST  # the quoted request stays the starting one
    assert _goal_line_names(after) == NEWEST


def test_a_later_chain_member_rotated_its_owner_messages_out(thread, monkeypatch):
    """The tab's first transcript still holds an older live request."""
    state, slot, key = thread
    log = state.conversation_log
    log.append("dashboard:chat-first", "user", "an older request", tab_id="tab-1")
    log.append("dashboard:chat-first", "assistant", "done", tab_id="tab-1")
    log.append(key, "user", FIRST, tab_id="tab-1")
    _task_starts_now(log, key, monkeypatch)
    log.append(key, "user", NEWEST, tab_id="tab-1")
    _work(log, key, 12, tab_id="tab-1")
    assert log.chain_mid_rotation(key), "the later member must have rotated"

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert _goal_line_names(snapshot) == NEWEST


def test_a_live_owner_message_still_names_the_goal_and_reads_no_archive(thread, monkeypatch):
    """Left alone: the newest owner message is live, so the live rows answer."""
    state, slot, key = thread
    log = state.conversation_log
    _work(log, key, 12)
    log.append(key, "user", FIRST)
    _task_starts_now(log, key, monkeypatch)
    log.append(key, "user", NEWEST)
    assert log.read_rotated_messages_chained(key), "the transcript must have rotated"

    def no_full_read(key):
        raise AssertionError("the archived head was read")

    monkeypatch.setattr(log, "derive_messages_chained_full_with_keys", no_full_read)
    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert _goal_line_names(snapshot) == NEWEST


def test_a_ledger_goal_still_wins_over_the_owner_messages(thread, monkeypatch):
    """Left alone: a conductor goal is the goal line, rotated or not."""
    state, slot, key = thread
    log = state.conversation_log
    log.append(key, "user", FIRST)
    _task_starts_now(log, key, monkeypatch, conductor_goal="an older request")
    log.append(key, "user", NEWEST)
    _work(log, key, 12)

    snapshot = warm_task_brief._snapshot_sync(state, slot)

    assert snapshot is not None
    assert _goal_line_names(snapshot) == "an older request"


def test_a_snapshot_built_without_the_field_reads_its_live_turns():
    """Left alone: a snapshot made by hand (as the welcome tests do) keeps the live answer."""
    turn = warm_task_brief.TranscriptTurn(
        index=1, role="user", text=NEWEST, ts="2026-01-02T10:00:00Z"
    )
    snapshot = warm_task_brief.TaskSnapshot(
        slot_key="chat-s1",
        history_key="dashboard:chat-s1",
        original_request=FIRST,
        fingerprint="f",
        session_state={},
        conductor=None,
        work_items=(),
        previous_claim="",
        turns=(turn,),
    )
    assert _goal_line_names(snapshot) == NEWEST

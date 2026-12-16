"""A thread linked to a chat whose transcript has size-rotated is seeded with the
chat's real opening turn, and the gap marker counts the rotated turns.

A size rotation moves the transcript's oldest rows into ``sessions/archive/``
and the live file keeps only the newest ``_SESSION_KEEP_LINES``. A slot loaded
after that has ``_disk_older_count == 0`` (the live file fits its window), so a
selection from the window and the live file alone opens on whatever row the
rotation left first, and every rotated turn drops out of the "N earlier turns"
count. These tests rotate a real ``ConversationLog`` in ``tmp_path`` with the
size limits lowered, the same code a 10 MB chat runs, and post through a fake
Slack client: no network, gateway or clock.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from redaction_structured_cases import github_classic

from kiro_crew import history
from kiro_crew.dashboard import archived_prefix
from kiro_crew.dashboard.chat_backfill import select_backfill_messages
from kiro_crew.dashboard.chat_slack import drain_slack_backfill

#: A dashboard chat's key: only ``chat-`` transcripts join a tab chain.
KEY = "dashboard:chat-s1"
_SECRET = github_classic(seed=43)


def _state(tmp_path, monkeypatch, max_bytes=1024, keep_lines=6):
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", max_bytes)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", keep_lines)
    state = _make_state(tmp_path)
    state.slack_client = MagicMock()
    state.slack_client.post_message = AsyncMock(return_value="newts")
    state.slack_client.post_blocks = AsyncMock(return_value="blockts")
    state.owner_id = "U123"
    return state


def _chat(log, turns, key=KEY, ask="question", first_extra="", **meta):
    for i in range(1, turns + 1):
        extra = first_extra if i == 1 else ""
        log.append(key, "user", f"{ask} {i} {extra}" + "x" * 60, **meta)
        log.append(key, "assistant", f"answer {i} " + "y" * 60, **meta)


def _slot(state, rows):
    slot = state.get_or_create_slot("chat-s1")
    for row in rows:
        slot.append(row["role"], row["content"])
    slot.drain()
    return slot


def _restored_slot(state):
    """The slot as a restart loads it: the window is the live chain."""
    slot = _slot(state, state.conversation_log.read_messages_chained(KEY))
    assert slot._disk_older_count == 0
    return slot


def _words(rows):
    return [row["content"].split(" ")[:2] for row in rows]


def _openers(selection):
    return [" ".join(_words(turn)[0]) for turn in selection.recent]


def test_rotated_chat_seeds_its_real_first_turn(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12)
    assert state.conversation_log.read_rotated_messages_chained(KEY), "it must have rotated"

    selection = select_backfill_messages(state, _restored_slot(state))

    assert _words(selection.first_turn) == [["question", "1"], ["answer", "1"]], (
        f"first turn seeded is {_words(selection.first_turn)} (skipped"
        f" {selection.skipped_turns}), not the chat's opening request"
    )
    # 12 turns: turn 1 first, turns 8-12 recent, so turns 2-7 (6) are skipped.
    assert selection.skipped_turns == 6
    assert _openers(selection) == [f"question {i}" for i in range(8, 13)]
    contents = [row["content"] for row in selection.messages]
    assert len(contents) == len(set(contents))


def test_rotated_chat_with_a_long_live_tail_counts_every_earlier_turn(tmp_path, monkeypatch):
    """The live tail holds more than five turns and starts mid-chat; turn 1 still opens."""
    state = _state(tmp_path, monkeypatch, max_bytes=4096, keep_lines=16)
    _chat(state.conversation_log, 40)

    selection = select_backfill_messages(state, _restored_slot(state))

    opener = _words(selection.first_turn)[:1]
    assert opener == [["question", "1"]], f"opened on {opener}, gap {selection.skipped_turns}"
    # 40 turns: turn 1 first, turns 36-40 recent, 34 between them.
    assert selection.skipped_turns == 34


@pytest.mark.asyncio
async def test_rotated_chat_thread_opens_on_its_first_request(tmp_path, monkeypatch):
    """What lands in the freshly linked Slack thread, redacted like any other row."""
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12, first_extra=f"token {_SECRET} ")
    slot = _restored_slot(state)

    await drain_slack_backfill(state, slot, "C1", "1700.1")
    posted = [call.args[1] for call in state.slack_client.post_message.await_args_list]

    assert any("question 1 " in text for text in posted), posted
    assert any("6 earlier turns" in text for text in posted), posted
    assert not any(_SECRET in text for text in posted)


def test_a_later_chain_members_rotated_turns_are_counted(tmp_path, monkeypatch):
    """A second transcript in the same tab rotates: its archive sits between live files."""
    state = _state(tmp_path, monkeypatch)
    log = state.conversation_log
    _chat(log, 2, key="dashboard:chat-first", ask="older", tab_id="tab-1")
    _chat(log, 12, tab_id="tab-1")
    assert log.chain_mid_rotation(KEY), "the later member must have rotated"

    selection = select_backfill_messages(state, _restored_slot(state))

    assert _words(selection.first_turn) == [["older", "1"], ["answer", "1"]]
    # 14 turns: the first member's turn 1 first, this file's turns 8-12 recent.
    assert selection.skipped_turns == 8
    assert _openers(selection) == [f"question {i}" for i in range(8, 13)]


def test_a_slot_open_across_the_rotation_posts_no_row_twice(tmp_path, monkeypatch):
    """Its window and ``_disk_older_count`` still describe the file before it rotated."""
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12)
    slot = _slot(state, state.conversation_log.read_messages_chained_full(KEY))
    del slot.messages[:16]
    slot._disk_older_count = 16

    selection = select_backfill_messages(state, slot)

    contents = [row["content"] for row in selection.messages]
    assert len(contents) == len(set(contents)), _words(selection.messages)
    assert _words(selection.first_turn) == [["question", "1"], ["answer", "1"]]
    assert selection.skipped_turns == 6


def test_a_rotation_during_the_selection_still_opens_on_the_first_turn(tmp_path, monkeypatch):
    """Another writer rotates the file between the archive check and the live read."""
    state = _state(tmp_path, monkeypatch, max_bytes=10_000_000)
    log = state.conversation_log
    _chat(log, 12)
    slot = _slot(state, log.read_messages_chained(KEY))
    del slot.messages[:16]
    slot._disk_older_count = 16
    check = archived_prefix.count

    def _then_rotate(conv_log, key):
        found = check(conv_log, key)
        if found == 0:
            monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 1024)
            log.append(KEY, "system", "rotate")
        return found

    monkeypatch.setattr(archived_prefix, "count", _then_rotate)
    selection = select_backfill_messages(state, slot)

    assert log.read_rotated_messages_chained(KEY), "it must have rotated mid-selection"
    contents = [row["content"] for row in selection.messages]
    assert len(contents) == len(set(contents)), _words(selection.messages)
    assert _words(selection.first_turn) == [["question", "1"], ["answer", "1"]]
    assert selection.skipped_turns == 6


def test_a_rewind_not_yet_saved_posts_none_of_the_turns_it_took_back(tmp_path, monkeypatch):
    """Until the rewrite is saved, the live file still holds the rewound turn."""
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12)
    slot = _restored_slot(state)
    del slot.messages[-2:]
    slot._pending_rewrite = True

    selection = select_backfill_messages(state, slot)

    assert ["question", "12"] not in _words(selection.messages)


def test_an_unreadable_archive_seeds_from_the_live_rows(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12)
    slot = _restored_slot(state)

    def _unreadable(key):
        raise OSError("rotated archive is incomplete")

    monkeypatch.setattr(
        state.conversation_log, "derive_messages_chained_full_with_keys", _unreadable
    )
    selection = select_backfill_messages(state, slot)

    # The window alone, as before: its first row opens the thread.
    assert _words(selection.messages) == _words(
        row for row in slot.messages if row["role"] in ("user", "assistant")
    )


def test_a_rotated_chat_whose_line_withholds_derivation_seeds_from_the_live_rows(
    tmp_path, monkeypatch
):
    """The archive is read through the derivation seam, so an incognito line keeps it closed."""
    state = _state(tmp_path, monkeypatch)
    _chat(state.conversation_log, 12)
    state.conversation_log.update_metadata(KEY, {"memory_mode": "incognito"})
    slot = _restored_slot(state)

    selection = select_backfill_messages(state, slot)

    assert _words(selection.messages) == _words(
        row for row in slot.messages if row["role"] in ("user", "assistant")
    )


def test_a_chat_that_never_rotated_reads_no_archive(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, max_bytes=10_000_000)
    _chat(state.conversation_log, 12)

    def _no_full_read(key):
        raise AssertionError("a chat with no archived rows reads its live rows only")

    monkeypatch.setattr(
        state.conversation_log, "derive_messages_chained_full_with_keys", _no_full_read
    )
    selection = select_backfill_messages(state, _restored_slot(state))

    assert _words(selection.first_turn) == [["question", "1"], ["answer", "1"]]
    assert selection.skipped_turns == 6

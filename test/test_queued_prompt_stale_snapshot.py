"""A writer holding an older queue snapshot must not put it back on disk.

The state and slot helpers come from ``test_queued_prompt_durability``.
"""

from __future__ import annotations

import pytest
from test_queued_prompt_durability import _busy_slot, _make_state, _meta

from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.slot_persistence.write_guards import (
    finish_window_replace,
    publish_window_replace,
)
from kiro_crew.dashboard.slot_queue_repository import queue_persist_signature


@pytest.fixture(autouse=True)
def _config_dir(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)


class TestAStaleQueueSnapshotIsNotCommitted:
    """A writer holding an older queue value must not put it back on disk.

    The transcript's file lock orders the queue writers' COMMITS, not their
    reads. The immediate write, the periodic flush pass and ``chat_summary``'s
    own flush each take their own paired snapshot off-loop, so the one holding
    the older queue can acquire the lock second. The drift check leaves the
    newer value owed, so the next pass repairs disk — but a restart inside that
    interval loses an acknowledged prompt, which is the whole window the durable
    queue exists to close.
    """

    def _during_the_locked_write(self, state, hook) -> None:
        """Run *hook* once, inside the save's ``_locked`` region.

        ``get_metadata_status`` is the save's first read after it takes the
        lock, so a hook there lands exactly where a concurrent writer that
        committed while this save waited for the lock would have left its mark.
        """
        conv_log = state.conversation_log
        original = conv_log.get_metadata_status
        fired = {"done": False}

        def _patched(key):
            if not fired["done"]:
                fired["done"] = True
                hook()
            return original(key)

        conv_log.get_metadata_status = _patched

    def test_a_concurrent_writers_commit_makes_the_save_copy_again(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        assert _save_slot_to_history(state, slot, closed=False) is True

        # A second writer commits a queue value this save never read, and a
        # third prompt arrives while this save waits for the lock. The save made
        # its own copy, so it copies again under the lock: the live queue and the
        # row both reach disk, and no older queue is put back.
        slot.queue_append("second")
        slot.append("assistant", "a finished reply")

        def _another_writer_commits() -> None:
            slot._queue_persisted_sig = "another-writers-value"
            slot.queue_append("third")

        self._during_the_locked_write(state, _another_writer_commits)

        assert _save_slot_to_history(state, slot, closed=False) is True
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == [
            "first",
            "second",
            "third",
        ]
        rows = state.conversation_log.read_messages_chained("dashboard:s1")
        assert any("a finished reply" in str(row) for row in rows)
        assert slot._queue_persisted_sig == queue_persist_signature(slot.durable_queue_entries())

    def test_a_callers_own_snapshot_is_still_refused(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        assert _save_slot_to_history(state, slot, closed=False) is True

        # A caller's snapshot (a rewind, an edit) cannot be copied again here.
        slot.queue_append("second")
        slot.append("user", "a row this save would have carried")
        self._during_the_locked_write(
            state, lambda: setattr(slot, "_queue_persisted_sig", "another-writers-value")
        )

        assert _save_slot_to_history(state, slot, list(slot.messages), closed=False) is False
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == ["first"]

    def test_a_queue_that_merely_moved_still_commits(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")

        # The drain pops an entry and appends its row while this save waits for
        # the lock. Ordinary: the pair was taken while it held, so writing it
        # commits a consistent past state and must not be refused.
        self._during_the_locked_write(state, lambda: slot.queue_append("arrived later"))

        assert _save_slot_to_history(state, slot, closed=False) is True
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == ["first"]

    def test_a_deferring_rows_only_write_is_exempt(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        holder = _busy_slot(state, "s1")
        holder.queue_append("the holder's prompt")
        assert _save_slot_to_history(state, holder, closed=False) is True

        # A popped slot writing its rows onto another holder's line does not
        # decide the queue key at all, so the guard must not refuse it — its own
        # entries stay owed, which the hand-over reports.
        popped = state.get_or_create_slot("s2")
        popped._tab_id = "otherslot"
        popped.linked_session_key = "dashboard:s1"
        popped.append("user", "handover row")
        popped.drain()
        popped.queue_append("the popped slot's prompt")
        self._during_the_locked_write(
            state, lambda: setattr(popped, "_queue_persisted_sig", "another-writers-value")
        )

        assert _save_slot_to_history(state, popped, rows_only=True) is True
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == ["the holder's prompt"]

    def test_the_refused_pass_leaves_the_prompt_owed(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        slot.append("assistant", "a reply that has never reached disk")
        self._during_the_locked_write(
            state, lambda: setattr(slot, "_queue_persisted_sig", "another-writers-value")
        )

        assert _save_slot_to_history(state, slot, list(slot.messages), closed=False) is False
        # The rows stay owed too: ``_dirty`` is what brings the next pass back.
        assert slot._dirty is True
        # Owed, not dropped: the drift check still reports it, so the next pass
        # writes it against the state that actually exists.
        assert slot.queue_persist_pending is True

    def test_a_save_rebound_while_it_waited_is_refused(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        assert _save_slot_to_history(state, slot, closed=False) is True

        # The slot moves to another transcript while this save waits for the old
        # one's lock, and that transcript's writer commits a queue. The copy taken
        # again would hold the other transcript's queue, so the save is refused.
        slot.queue_append("the other chat's prompt")

        def _rebound_and_committed() -> None:
            slot.linked_session_key = "dashboard:elsewhere"
            slot._queue_persisted_sig = "another-writers-value"

        self._during_the_locked_write(state, _rebound_and_committed)

        assert _save_slot_to_history(state, slot, closed=False) is False
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == ["first"]

    def test_an_overtaken_flush_writes_the_reply_in_the_same_pass(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        assert _save_slot_to_history(state, slot, closed=False) is True

        # A reply that has never reached disk, and another writer's queue commit
        # while this pass waits for the lock. The pass copies again and writes
        # the reply now, not on a later pass a restart could cut off.
        slot.append("assistant", "a reply that has never reached disk")
        self._during_the_locked_write(
            state, lambda: setattr(slot, "_queue_persisted_sig", "another-writers-value")
        )

        state.flush_slot_now(slot)

        assert slot._dirty is False
        rows = state.conversation_log.read_messages_chained("dashboard:s1")
        assert any("a reply that has never reached disk" in str(row) for row in rows)

    def test_a_rewind_memory_has_not_adopted_keeps_the_save_refused(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = _busy_slot(state)
        slot.queue_append("first")
        slot.append("user", "a row the rewind removes")
        assert _save_slot_to_history(state, slot, closed=False) is True

        # A rewind commits its own window and queue while this save waits for the
        # lock; memory still holds the row it removed. Copying the window again
        # would write that row back, so the save is refused, as on main.
        def _a_rewind_commits() -> None:
            publish_window_replace(slot)
            slot._queue_persisted_sig = "the rewind's value"

        self._during_the_locked_write(state, _a_rewind_commits)

        assert _save_slot_to_history(state, slot, closed=False) is False
        assert slot._dirty is True
        assert slot.queue_persist_pending is True
        assert [e["content"] for e in _meta(state)["queued_prompts"]] == ["first"]

        # Once memory shows the rewind's window, a re-copy is safe again.
        finish_window_replace(slot)
        assert slot._window_replace_pending is False

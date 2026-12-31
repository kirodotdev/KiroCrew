"""An end before the boot restore holds on disk, and a refused pick keeps no own-pick mark.

* ``chat_yolo.end_all`` and ``chat_yolo.end`` run before the boot read the previous
  per-chat YOLO record (the dashboard serves before the restore runs). An end of
  every chat removes the record too, and an end of one chat takes that chat's rows
  out of it, so a crash before the restore rewrote it brings no ended grant back at
  the next start. The restore holds the record's writer lock until it armed the
  store, so such an end lands wholly before its read or wholly after.
* ``mode_scope.begin_pick`` marks a chat's own pick before the pick writes. Two
  owner picks that are both refused (a Trust pick with no signing key, twice)
  leave no mark, so a later All chats pick still reaches the chat.
* Slack's per-channel ``/yolo`` reply names the not-saved notice by its own
  change's writes (``chat_yolo.Saved``), not by whichever change wrote last.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew import kept_grants, kept_yolo
from kiro_crew import safety_override as so
from kiro_crew.dashboard import chat_yolo, mode_scope, token_secret, yolo_migration
from kiro_crew.dashboard.state import _ChatSlot

SESSION = "dashboard:chat-1-a"
OTHER = "dashboard:chat-2-b"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(so, "_breadcrumb_path", lambda: tmp_path / "last_grant.json")
    monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
    monkeypatch.setattr(so, "sel", MagicMock())
    monkeypatch.setattr(so, "resolve_configured_duration", lambda: (3600, False))
    _new_process()
    yield tmp_path
    _new_process()


def _new_process() -> None:
    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    chat_yolo._reset_for_tests()
    yolo_migration._reset_for_tests()
    so.reset_singleton()


def _two_kept_grants() -> None:
    chat_yolo.restore_at_boot()
    chat_yolo.set_available(True)
    assert chat_yolo.arm(SESSION, "chat-1-a")
    assert chat_yolo.arm(OTHER, "chat-2-b")
    _new_process()  # a restart: both grants are kept for the next start


class TestAnEndBeforeTheRestoreHoldsOnDisk:
    def test_an_every_chat_pick_survives_a_crash_before_the_restore(self, home: Path) -> None:
        _two_kept_grants()
        # The dashboard serves before the restore runs: Normal for every chat.
        chat_yolo.end_all(reason="picked")
        _new_process()  # the gateway exits before the restore rewrote the record
        assert chat_yolo.restore_at_boot() == 0
        assert not chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)

    def test_a_chat_pick_survives_a_crash_before_the_restore(self, home: Path) -> None:
        _two_kept_grants()
        chat_yolo.end(SESSION)  # Normal picked in chat 1 before the restore
        _new_process()
        assert chat_yolo.restore_at_boot() == 1
        assert not chat_yolo.live(SESSION) and chat_yolo.live(OTHER)

    def test_two_chat_picks_survive_a_crash_and_keep_per_chat_on(self, home: Path) -> None:
        _two_kept_grants()
        chat_yolo.end(SESSION)
        chat_yolo.end(OTHER)
        _new_process()
        assert chat_yolo.restore_at_boot() == 0
        assert chat_yolo.per_chat_available()

    def test_a_chat_pick_audits_the_kept_grant_it_removes_once(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        rows: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            chat_yolo, "_audit", lambda op, out, res, **_: rows.append((op, out, res))
        )
        chat_yolo.end(SESSION)
        assert chat_yolo.restore_at_boot() == 1
        assert rows == [
            (
                "mode_change:yolo",
                "disabled",
                "chat-1-a, scope:chat, kept_after_restart, reason:picked",
            ),
            ("mode_change:yolo", "enabled", "chat-2-b, scope:chat, kept_after_restart"),
        ]

    def test_a_refused_rewrite_removes_the_whole_record(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        chat_yolo.end(SESSION)
        assert chat_yolo.last_write_saved() is True
        assert not (kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD).exists()

    @pytest.mark.parametrize("delete_refused", [False, True])
    def test_a_record_the_end_cannot_read_is_removed_or_reported(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, delete_refused: bool
    ) -> None:
        _two_kept_grants()
        # A sharing lock (Windows) refuses the read and the rejected file's delete.
        monkeypatch.setattr(kept_grants, "_read_bounded", lambda _path: None)
        monkeypatch.setattr(kept_grants, "_remove", lambda _path: None)
        if delete_refused:
            monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        chat_yolo.end(SESSION)
        record = kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD
        assert record.exists() is delete_refused
        assert chat_yolo.last_write_saved() is not delete_refused

    def test_a_record_whose_lookup_failed_is_removed_not_taken_as_gone(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        record = kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD
        real_lstat = os.lstat

        def _lstat(path, *args, **kwargs):
            if os.path.basename(os.fspath(path)) == kept_grants.CHAT_YOLO_RECORD:
                raise PermissionError(13, "Permission denied", os.fspath(path))
            return real_lstat(path, *args, **kwargs)

        # Traversal denied for a moment: the read and the lookup of the record both fail.
        monkeypatch.setattr(kept_grants, "read_record", lambda _name, _kind: None)
        monkeypatch.setattr(os, "lstat", _lstat)
        chat_yolo.end(SESSION)
        assert not record.exists()
        assert chat_yolo.last_write_saved() is True

    @pytest.mark.parametrize("earlier", ["chat", "settings_off"])
    def test_a_later_chat_pick_does_not_write_an_earlier_revoke_back(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, earlier: str
    ) -> None:
        _two_kept_grants()
        with monkeypatch.context() as locked:
            # A sharing lock (Windows) lets the record be read, not replaced or deleted.
            locked.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
            locked.setattr(kept_grants, "remove_record", lambda name, **_: False)
            if earlier == "chat":
                chat_yolo.end(SESSION)
            else:
                chat_yolo.set_available(False)
            assert chat_yolo.last_write_saved() is False
        # The lock cleared; then a pick in a chat the record still holds.
        chat_yolo.end(OTHER if earlier == "chat" else SESSION)
        assert chat_yolo.last_write_saved() is True
        _new_process()  # the gateway exits before the restore rewrote the record
        assert chat_yolo.restore_at_boot() == 0
        assert not chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)

    def test_an_end_whose_write_went_stale_writes_again_before_it_returns(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        assert chat_yolo.restore_at_boot() == 2
        real_write = kept_grants.commit_then_publish
        calls: list[int] = []

        def _write(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return kept_grants.STALE  # as when a later change lands while this writes
            return real_write(*args, **kwargs)

        monkeypatch.setattr(kept_grants, "commit_then_publish", _write)
        assert chat_yolo.end(SESSION)
        assert len(calls) == 2
        assert chat_yolo.last_write_saved() is True
        body = kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, "chat_yolo")
        assert body is not None
        assert [row["session"] for row in body["chats"]] == [OTHER]

    def test_a_chat_pick_after_a_user_stop_writes_no_record_back(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        assert kept_grants.mark_user_stop("cli")
        rows: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            chat_yolo, "_audit", lambda op, out, res, **_: rows.append((op, out, res))
        )
        chat_yolo.end(SESSION)
        assert not (kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD).exists()
        assert chat_yolo.restore_at_boot() == 0
        assert rows == [("yolo_scope:chat", "disabled", "cleared_by_user_stop")]

    def test_the_restore_holds_the_writer_lock_until_it_armed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        seen: list[tuple[str, bool, bool]] = []
        real_read, real_flush = kept_grants.read_record, chat_yolo._flush

        def _read(name: str, kind: str):
            seen.append(("read", chat_yolo._store.write_lock.locked(), chat_yolo._store.armed))
            return real_read(name, kind)

        def _flush() -> None:
            seen.append(("flush", chat_yolo._store.write_lock.locked(), chat_yolo._store.armed))
            real_flush()

        monkeypatch.setattr(kept_grants, "read_record", _read)
        monkeypatch.setattr(chat_yolo, "_flush", _flush)
        assert chat_yolo.restore_at_boot() == 2
        assert seen == [("read", True, False), ("flush", False, True)]

    def test_an_end_on_the_restores_own_thread_does_not_wait_on_itself(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        real_read = kept_grants.read_record
        ended: list[bool] = []

        def _read_then_end(name: str, kind: str):
            body = real_read(name, kind)
            if not ended:  # once: the change reads the record through here too
                ended.append(None)
                ended[0] = chat_yolo.end(SESSION)
            return body

        monkeypatch.setattr(kept_grants, "read_record", _read_then_end)
        assert chat_yolo.restore_at_boot() == 1
        assert ended == [False]
        assert not chat_yolo.live(SESSION) and chat_yolo.live(OTHER)

    def test_a_settings_on_on_the_restores_own_thread_is_refused_not_hung(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        real_read = kept_grants.read_record
        answered: list[bool] = []

        def _read_then_on(name: str, kind: str):
            body = real_read(name, kind)
            if not answered:  # once, at the restore's own read
                answered.append(None)
                answered[0] = chat_yolo.set_available(True)
            return body

        monkeypatch.setattr(kept_grants, "read_record", _read_then_on)
        assert chat_yolo.restore_at_boot() == 2
        assert answered == [False]

    def test_each_kept_grant_an_every_chat_pick_removes_is_audited(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        rows: list[tuple[str, str, str]] = []
        monkeypatch.setattr(
            chat_yolo, "_audit", lambda op, out, res, **_: rows.append((op, out, res))
        )
        chat_yolo.end_all(reason="picked")
        assert rows == [
            (
                "mode_change:yolo",
                "disabled",
                "chat-1-a, scope:chat, kept_after_restart, reason:picked",
            ),
            (
                "mode_change:yolo",
                "disabled",
                "chat-2-b, scope:chat, kept_after_restart, reason:picked",
            ),
        ]

    def test_the_removal_is_synced_before_the_pick_returns(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        synced: list[bool] = []
        real_sync = kept_grants._sync_dir

        def _sync(directory, *, best_effort=True):
            synced.append(best_effort)
            real_sync(directory, best_effort=best_effort)

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        chat_yolo.end_all(reason="picked")
        assert synced == [False]  # strict: a refused sync is reported as not saved
        assert chat_yolo.last_write_saved() is True
        assert not (kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD).exists()

    @pytest.mark.parametrize("sync_ok", [True, False])
    def test_a_read_that_deleted_the_record_is_synced_before_the_end_returns(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, sync_ok: bool
    ) -> None:
        _two_kept_grants()
        path = kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD

        def _read_rejected(_name: str, _kind: str) -> None:
            path.unlink()  # a passing open error read as a bad file, deleted unsynced
            return None

        synced: list[bool] = []

        def _sync(_directory, *, best_effort=True):
            synced.append(best_effort)
            if not sync_ok:
                raise OSError("sync refused")

        monkeypatch.setattr(kept_grants, "read_record", _read_rejected)
        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        saved = chat_yolo.Saved()
        chat_yolo.end(SESSION, saved=saved)
        assert synced and not any(synced)  # strict syncs only
        assert saved.ok is sync_ok and chat_yolo.last_write_saved() is sync_ok

    def test_a_refused_removal_audits_no_grant_as_ended(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        audited: list[str] = []
        monkeypatch.setattr(chat_yolo, "_audit", lambda op, out, res, **_: audited.append(res))
        monkeypatch.setattr(kept_grants, "remove_record", lambda name, **_: False)
        chat_yolo.end_all(reason="picked")
        assert audited == []
        assert chat_yolo.last_write_saved() is False

    def test_an_end_after_the_boot_armed_writes_memory_before_it_returns(self, home: Path) -> None:
        _two_kept_grants()
        # The boot read the record, found the end's fence, and armed the store,
        # but has not written memory yet when the end takes the writer lock.
        with chat_yolo._store.lock:
            chat_yolo._store.offs += 1  # the end's fence
            chat_yolo._store.armed = True
        chat_yolo._drop_unread_record(reason="picked")
        _new_process()
        assert chat_yolo.restore_at_boot() == 0

    def test_without_a_crash_the_other_chat_still_comes_back(self, home: Path) -> None:
        _two_kept_grants()
        chat_yolo.end(SESSION)
        assert chat_yolo.restore_at_boot() == 1
        assert not chat_yolo.live(SESSION) and chat_yolo.live(OTHER)


def _chat(tmp_path: Path):
    state = _make_state(tmp_path)
    slot = _ChatSlot(key="slot-1")
    state._slots["slot-1"] = slot
    return state, slot


class TestARefusedPickKeepsNoOwnPick:
    @pytest.mark.parametrize("first_undone_first", [True, False])
    def test_two_refused_picks_leave_the_chat_following_all_chats(
        self, tmp_path: Path, first_undone_first: bool
    ) -> None:
        state, slot = _chat(tmp_path)
        first = mode_scope.begin_pick(state, slot, own=True)
        second = mode_scope.begin_pick(state, slot, own=True)
        assert slot._mode_own_pick is True  # provisional while they write
        for undo in (first, second) if first_undone_first else (second, first):
            undo()
        assert slot._mode_own_pick is False
        assert slot in mode_scope.all_chats_targets(state)

    def test_a_pick_that_took_effect_keeps_its_mark(self, tmp_path: Path) -> None:
        state, slot = _chat(tmp_path)
        older = mode_scope.begin_pick(state, slot, own=True)
        newer = mode_scope.begin_pick(state, slot, own=True)
        mode_scope.note_own_pick(state, slot, True)  # the newer pick took effect
        newer.release()
        older()  # the older one is refused as superseded
        assert slot._mode_own_pick is True
        # An own pick does not keep All chats away: a press reaches it too.
        assert slot in mode_scope.all_chats_targets(state)

    def test_a_pick_marks_the_chat_while_it_writes_after_a_stale_holder(
        self, tmp_path: Path
    ) -> None:
        state, slot = _chat(tmp_path)
        mode_scope.begin_pick(state, slot, own=True)  # a card Trust: never undone
        slot._mode_own_pick = False  # the mark reset outside a pick
        pick = mode_scope.begin_pick(state, slot, own=True)
        assert slot._mode_own_pick is True  # provisional while it writes
        pick()
        assert slot._mode_own_pick is False

    def test_a_closed_chats_leftover_share_is_dropped(self, tmp_path: Path) -> None:
        state, slot = _chat(tmp_path)
        mode_scope.begin_pick(state, slot, own=True)  # a card Trust: never undone
        del state._slots["slot-1"]  # the chat is closed
        other = _ChatSlot(key="slot-2")
        state._slots["slot-2"] = other
        mode_scope.begin_pick(state, other, own=True)
        assert set(mode_scope._provisional_picks(state)) == {mode_scope._session_of(other)}

    def test_a_refused_pick_keeps_a_mark_set_before_it(self, tmp_path: Path) -> None:
        state, slot = _chat(tmp_path)
        mode_scope.note_own_pick(state, slot, True)
        mode_scope.begin_pick(state, slot, own=True)()
        assert slot._mode_own_pick is True


class TestASlackChangeNamesItsOwnSave:
    """Slack's per-channel reply reads its own change's writes, not the last write."""

    @pytest.mark.asyncio
    async def test_a_refused_arm_names_no_earlier_failed_save(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        with chat_yolo._store.lock:
            chat_yolo._store.saved = False  # an earlier change's write the disk refused

        def _refuse(*_a, critical: bool = False, **_k) -> None:
            if critical:
                raise RuntimeError("audit down")

        monkeypatch.setattr(chat_yolo, "_audit", _refuse)
        reply = await channel_yolo.run("on", "C1", "slack:U1", "/yolo")
        # This arm wrote nothing, so it says nothing about the disk.
        assert reply.startswith("❌") and kept_grants.NOT_SAVED not in reply

    @pytest.mark.asyncio
    async def test_a_later_save_by_another_chat_keeps_this_offs_notice(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        one, two = chat_yolo.slack_channel_key("C1"), chat_yolo.slack_channel_key("C2")
        assert chat_yolo.arm(one, "slack:C1") and chat_yolo.arm(two, "slack:C2")
        real_end, real_write = chat_yolo.end, kept_grants.commit_then_publish
        disk_ok = [False]
        monkeypatch.setattr(
            kept_grants,
            "commit_then_publish",
            lambda *a, **k: real_write(*a, **k) if disk_ok[0] else False,
        )

        def _end_then_other(key: str, **kwargs) -> bool:
            ended = real_end(key, **kwargs)  # the disk refuses this end's write
            disk_ok[0] = True
            real_end(two, reason="picked")  # another chat's end then saves
            return ended

        monkeypatch.setattr(chat_yolo, "end", _end_then_other)
        reply = await channel_yolo.run("off", "C1", "slack:U1", "/yolo")
        assert chat_yolo.last_write_saved() is True
        assert kept_grants.NOT_SAVED in reply

    @pytest.mark.asyncio
    async def test_a_repeated_off_keeps_the_warning_while_the_record_is_unsaved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        key = chat_yolo.slack_channel_key("C1")
        assert chat_yolo.arm(key, "slack:C1")
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        assert kept_grants.NOT_SAVED in await channel_yolo.run("off", "C1", "slack:U1", "/yolo")
        # Sent again: nothing is live, yet the old grant may still be on disk.
        assert kept_grants.NOT_SAVED in await channel_yolo.run("off", "C1", "slack:U1", "/yolo")

    def test_a_revoke_that_changes_nothing_reads_a_change_not_yet_on_disk(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.last_write_saved() is True
        # An end whose own write has not run yet: memory moved on, the disk has not.
        with chat_yolo._store.lock:
            chat_yolo._store.grants.pop(SESSION)
            chat_yolo._store.gen += 1
        writes: list[str] = []
        monkeypatch.setattr(
            kept_grants, "commit_then_publish", lambda *_a, **_k: writes.append("x") or False
        )
        saved = chat_yolo.Saved()
        assert chat_yolo.end(SESSION, saved=saved) is False
        # It answers not saved and writes nothing: the pending end's own write does.
        assert saved.ok is False and writes == []

    def test_a_revoke_before_the_restores_first_write_does_not_read_as_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _two_kept_grants()
        # The restore armed the store but has not written memory yet.
        with chat_yolo._store.lock:
            chat_yolo._store.armed = True
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        saved = chat_yolo.Saved()
        assert chat_yolo.end_all(reason="picked", saved=saved) == 0
        assert saved.ok is False

    def test_a_repeated_revoke_waits_for_a_write_in_progress_and_does_not_repeat_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        raw = chat_yolo._store.write_lock
        waiting = threading.Event()

        class _Watched:
            """The writer lock, saying when a second writer starts to wait on it."""

            def __enter__(self):
                waiting.set()
                raw.acquire()
                return self

            def __exit__(self, *_exc):
                raw.release()

        flushed: list[str] = []
        real_flush = chat_yolo._flush
        monkeypatch.setattr(chat_yolo, "_flush", lambda: flushed.append("x") or real_flush())
        saved = chat_yolo.Saved()
        raw.acquire()  # the first Off is writing: its change is in memory only
        try:
            with chat_yolo._store.lock:
                chat_yolo._store.grants.pop(SESSION)
                chat_yolo._store.gen += 1
            monkeypatch.setattr(chat_yolo._store, "write_lock", _Watched())
            second = threading.Thread(
                target=chat_yolo.end, args=(SESSION,), kwargs={"saved": saved}
            )
            second.start()
            assert waiting.wait(timeout=10)
            with chat_yolo._store.lock:  # the first Off's write lands
                chat_yolo._store.saved = True
                chat_yolo._store.saved_gen = chat_yolo._store.gen
        finally:
            raw.release()
        second.join(timeout=10)
        assert not second.is_alive()
        assert flushed == [] and saved.ok is True

    def test_a_refused_arm_rolls_its_record_back_inside_the_same_writer_hold(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        held: list[bool] = []
        real_flush = chat_yolo._flush

        def _spy() -> bool:
            held.append(chat_yolo._store.write_owner == threading.get_ident())
            return real_flush()

        monkeypatch.setattr(chat_yolo, "_flush", _spy)
        asks = iter([True, True, False])  # a newer pick replaces this one after it wrote
        assert chat_yolo.arm(SESSION, "chat-1-a", current=lambda: next(asks, False)) is False
        # The rollback ran before any other reader could take the writer lock.
        assert held and all(held)
        assert not chat_yolo.live(SESSION)

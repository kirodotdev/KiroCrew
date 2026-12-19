"""An end before the boot restore holds on disk, and a refused pick keeps no own-pick mark.

* ``chat_yolo.end_all`` and ``chat_yolo.end`` run before the boot read the previous
  per-chat YOLO record (the dashboard serves before the restore runs). An end of
  every chat removes the record too, so a crash before the restore rewrote it
  brings none of them back at the next start; an end of one chat does not yet
  (https://github.com/kirodotdev/KiroCrew/issues/55522).
* ``mode_scope.begin_pick`` marks a chat's own pick before the pick writes. Two
  owner picks that are both refused (a Trust pick with no signing key, twice)
  leave no mark, so a later All chats pick still reaches the chat.
"""

from __future__ import annotations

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

    @pytest.mark.xfail(
        strict=True,
        reason="a one-chat end before the restore is fenced in memory only: "
        "https://github.com/kirodotdev/KiroCrew/issues/55522",
    )
    def test_a_chat_pick_survives_a_crash_before_the_restore(self, home: Path) -> None:
        _two_kept_grants()
        chat_yolo.end(SESSION)  # Normal picked in chat 1 before the restore
        _new_process()
        assert chat_yolo.restore_at_boot() == 1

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
        assert slot not in mode_scope.all_chats_targets(state)

    def test_a_pick_marks_the_chat_while_it_writes_after_a_stale_holder(
        self, tmp_path: Path
    ) -> None:
        state, slot = _chat(tmp_path)
        mode_scope.begin_pick(state, slot, own=True)  # a card Trust: never undone
        slot._mode_own_pick = False  # the mark reset outside a pick
        pick = mode_scope.begin_pick(state, slot, own=True)
        assert slot._mode_own_pick is True  # All chats leaves it alone while it writes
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

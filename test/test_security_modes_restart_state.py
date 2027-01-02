"""Every permission state a chat holds is kept across an exit the user did not choose.

The rule: a restart, an
update, a crash, ``kill -9`` and a reboot keep each chat's mode including Approve
for me, the owner's own Trust (so it still answers the cards it answered before),
and whether the chat's mode is its own pick. A stop the user chose clears them.

A restart here is two dashboard states over one data home, as in
``test_chat_trust_restart_notice.py``, whose fixtures this module reuses.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_chat_trust_restart_notice import KEY, _boot, _settle, home  # noqa: F401

from kiro_crew import kept_grants
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_utils_slots import effective_session_key


async def _restart(before, home: Path):  # noqa: F811
    # Every restart path runs this save before the process goes.
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    return await _boot(home)


class TestTheOwnersTrustStaysTheOwners:
    @pytest.mark.asyncio
    async def test_an_owner_set_trust_still_answers_cards_after_a_restart(
        self, home: Path  # noqa: F811
    ) -> None:
        before = await _boot(home)
        slot = before.get_slot(KEY)
        slot._trust = True
        slot._trust_owner_set = True

        after = await _restart(before, home)
        try:
            kept = after.get_slot(KEY)
            assert kept._trust is True
            # The marker ``grant_answers.grant_answering`` needs to answer an override
            # card on the owner's turn. Before the redesign the restore cleared it.
            assert kept._trust_owner_set is True
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_restoring_an_owner_set_trust_keeps_the_record_on_disk(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """The restore gives the marker back before the mode, so the chat never reads
        as narrowed and no point of the boot leaves the record unlinked."""
        before = await _boot(home)
        slot = before.get_slot(KEY)
        slot._trust = True
        slot._trust_owner_set = True
        removed: list[str] = []
        real_remove = kept_grants.remove_record

        def _remove(name, *args, **kwargs):
            removed.append(name)
            return real_remove(name, *args, **kwargs)

        monkeypatch.setattr(kept_grants, "remove_record", _remove)
        after = await _restart(before, home)
        try:
            assert after.get_slot(KEY)._trust_owner_set is True
            assert kept_grants.CHATS_RECORD not in removed
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_trust_no_owner_set_stays_without_the_marker(
        self, home: Path  # noqa: F811
    ) -> None:
        before = await _boot(home)
        before.get_slot(KEY)._trust = True

        after = await _restart(before, home)
        try:
            kept = after.get_slot(KEY)
            assert kept._trust is True
            assert kept._trust_owner_set is False
        finally:
            await _settle(after)


class TestAnOwnPickIsKept:
    @pytest.mark.asyncio
    async def test_a_normal_picked_in_the_chat_stays_its_own(
        self, home: Path  # noqa: F811
    ) -> None:
        before = await _boot(home)
        before.get_slot(KEY)._mode_own_pick = True

        after = await _restart(before, home)
        try:
            kept = after.get_slot(KEY)
            assert kept._mode_own_pick is True
            assert kept._trust is False and kept._trust_reads is False
            # A kept Normal pick posts no note.
            assert [n for n in after._notification_log if n.get("slot") == KEY] == []
        finally:
            await _settle(after)


@pytest.fixture
def afm_permitted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``approval_modes`` policy permits Approve for me, as it does by default."""
    from kiro_crew import approval_mode_policy
    from kiro_crew.dashboard import approve_for_me

    permitted = approval_mode_policy.session_mode_permitted
    monkeypatch.setattr(
        approval_mode_policy,
        "session_mode_permitted",
        lambda mode: mode == "approve_for_me" or permitted(mode),
    )
    monkeypatch.setattr(approve_for_me, "approve_for_me_permitted", lambda: True)


@pytest.mark.usefixtures("afm_permitted")
class TestApproveForMeIsKept:
    @pytest.mark.asyncio
    async def test_the_session_is_back_in_the_keys_before_it_starts(
        self, home: Path  # noqa: F811
    ) -> None:
        before = await _boot(home)
        session = effective_session_key(before.get_slot(KEY))
        approve_for_me_keys(before).add(session)

        after = await _restart(before, home)
        try:
            assert session in approve_for_me_keys(after)
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_user_stop_clears_it(self, home: Path) -> None:  # noqa: F811
        before = await _boot(home)
        slot = before.get_slot(KEY)
        approve_for_me_keys(before).add(effective_session_key(slot))
        slot._trust = False
        slot._mode_own_pick = True
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        assert kept_grants.mark_user_stop("cli")

        after = await _boot(home)
        try:
            assert approve_for_me_keys(after) == set()
            assert after.get_slot(KEY)._mode_own_pick is False
        finally:
            await _settle(after)


@pytest.mark.usefixtures("afm_permitted")
class TestAPickIsWrittenBeforeItIsAnswered:
    @pytest.mark.asyncio
    async def test_a_kill_right_after_an_approve_for_me_pick_keeps_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        # The settle-delayed rewrite never runs: the process dies first.
        monkeypatch.setattr(
            chat_trust_restart,
            "_PROMPT_WRITE_SETTLE_S",
            3600.0,  # flake-ok: a delay that never elapses, so only the awaited write lands
        )
        before = await _boot(home)
        slot = before.get_slot(KEY)
        session = effective_session_key(slot)
        approve_for_me_keys(before).add(session)
        await mode_scope.after_pick(before, slot, owner_set=True)

        # No save: a ``kill -9`` the moment the pick was answered.
        after = await _boot(home)
        try:
            assert session in approve_for_me_keys(after)
            assert after.get_slot(KEY)._mode_own_pick is True
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_write_another_chats_change_fenced_out_is_written_again(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        monkeypatch.setattr(
            chat_trust_restart,
            "_PROMPT_WRITE_SETTLE_S",
            3600.0,  # flake-ok: a delay that never elapses, so only the awaited write lands
        )
        before = await _boot(home)
        slot = before.get_slot(KEY)
        session = effective_session_key(slot)
        approve_for_me_keys(before).add(session)
        writer = getattr(before, chat_trust_restart._WRITER_ATTR)
        real_write = kept_grants.commit_then_publish
        fenced: list[bool] = []

        def _write(*args, **kwargs):
            if len(fenced) < 5:
                # Another chat's pick lands while each of the first five writes is
                # on its way.
                fenced.append(True)
                writer.gen += 1
            return real_write(*args, **kwargs)

        monkeypatch.setattr(kept_grants, "commit_then_publish", _write)
        await mode_scope.after_pick(before, slot, owner_set=True)
        monkeypatch.setattr(kept_grants, "commit_then_publish", real_write)

        after = await _boot(home)
        try:
            assert fenced == [True] * 5
            assert session in approve_for_me_keys(after)
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_write_that_fails_with_no_newer_change_is_tried_once(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart

        before = await _boot(home)
        approve_for_me_keys(before).add(effective_session_key(before.get_slot(KEY)))
        calls: list[int] = []

        def _full_disk(*_args, **_kwargs):
            calls.append(1)
            return False

        monkeypatch.setattr(kept_grants, "commit_then_publish", _full_disk)
        try:
            assert chat_trust_restart.record_acknowledged(before) is False
            assert calls == [1]
        finally:
            await _settle(before)

    @pytest.mark.asyncio
    async def test_a_pick_whose_record_is_not_written_raises_the_not_saved_notice(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import mode_scope

        before = await _boot(home)
        slot = before.get_slot(KEY)
        approve_for_me_keys(before).add(effective_session_key(slot))
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        try:
            await mode_scope.after_pick(before, slot, owner_set=True)
            bodies = [n.get("body") for n in before._notification_log]
            assert kept_grants.NOT_SAVED in bodies
        finally:
            await _settle(before)


@pytest.mark.usefixtures("afm_permitted")
class TestAPickBeforeTheRestoreWins:
    @pytest.mark.asyncio
    async def test_approve_for_me_picked_before_the_restore_reaches_it_stays_on(
        self, home: Path  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart as ctr

        state = await _boot(home)
        try:
            session = effective_session_key(state.get_slot(KEY))
            # The owner turned Approve for me on before the restore reached this chat.
            approve_for_me_keys(state).add(session)
            setattr(state, ctr._PICKS_ATTR, {session})
            entry = ctr.HeldMode(KEY, "approve_for_me", session, True)
            await ctr._restore(state, (entry,))
            assert session in approve_for_me_keys(state)
        finally:
            await _settle(state)


class TestALostOwnerMarkerNarrowsTheRecord:
    def test_a_trust_that_loses_its_owner_marker_drops_the_kept_record(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart as ctr

        owned = ctr.HeldMode("chat-1", "trust", "dashboard:chat-1", True, True)
        state = SimpleNamespace()
        writer = ctr._Writer(written=frozenset({owned}))
        setattr(state, ctr._WRITER_ATTR, writer)
        # Same chat, same mode, but a teammate's Trust now: no owner marker.
        monkeypatch.setattr(
            ctr,
            "_held_or_pending",
            lambda _s, _w: frozenset({ctr.HeldMode("chat-1", "trust", "dashboard:chat-1", True)}),
        )
        removed: list[str] = []
        monkeypatch.setattr(
            kept_grants, "remove_record", lambda name, **_k: removed.append(name) or True
        )
        target = SimpleNamespace(state=lambda: state)
        ctr._drop_record_if_narrowed(target)
        assert removed == [kept_grants.CHATS_RECORD]

    @pytest.mark.parametrize("open_tab", [False, True])
    def test_a_recorded_chat_with_no_open_tab_narrows_nothing(
        self, monkeypatch: pytest.MonkeyPatch, open_tab: bool
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart as ctr

        kept = ctr.HeldMode("chat-1", "trust_reads", "dashboard:chat-1", True)
        gone = ctr.HeldMode("chat-2", "trust", "dashboard:chat-2", True)
        slots = {"chat-1": object(), **({"chat-2": object()} if open_tab else {})}
        state = SimpleNamespace(_slots=slots)
        setattr(state, ctr._WRITER_ATTR, ctr._Writer(written=frozenset({kept, gone})))
        monkeypatch.setattr(ctr, "_held_or_pending", lambda _s, _w: frozenset({kept}))
        removed: list[str] = []
        monkeypatch.setattr(
            kept_grants, "remove_record", lambda name, **_k: removed.append(name) or True
        )
        ctr._drop_record_if_narrowed(SimpleNamespace(state=lambda: state))
        # Only an open chat that stopped holding its mode is one turned off.
        assert removed == ([kept_grants.CHATS_RECORD] if open_tab else [])

    def test_a_refused_unlink_is_not_acknowledged_as_saved(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart as ctr

        owned = ctr.HeldMode("chat-1", "trust", "dashboard:chat-1", True, True)
        state = SimpleNamespace()
        writer = ctr._Writer(written=frozenset({owned}))
        setattr(state, ctr._WRITER_ATTR, writer)
        # All chats: Normal. Nothing is held now, so the record must go.
        monkeypatch.setattr(ctr, "_held_or_pending", lambda _s, _w: frozenset())
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        ctr._drop_record_if_narrowed(SimpleNamespace(state=lambda: state))
        assert writer.written == frozenset({owned})
        assert ctr.record_acknowledged(state) is False


class TestAWideningPickIsSavedBeforeItTakesEffect:
    """GPT F2 on 6415a807: the chats record holds a widening pick before the chat does."""

    @pytest.mark.asyncio
    async def test_a_trust_pick_the_disk_refused_is_refused_and_changes_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
            pick = mode_scope.begin_pick(state, slot, own=True)
            answer = await mode_scope.before_pick(
                state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=pick
            )
            assert answer is not None and answer.status == 503
            assert slot._trust is False
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_the_record_holds_the_trust_before_the_chat_takes_it(
        self, home: Path  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            pick = mode_scope.begin_pick(state, slot, own=True)
            answer = await mode_scope.before_pick(
                state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=pick
            )
            assert answer is None and slot._trust is False
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
            assert [(c["key"], c["mode"]) for c in body.get("chats", [])] == [(KEY, "trust")]
            # Refused after all: the saved entry follows the chat again.
            pick()
            assert await asyncio.to_thread(chat_trust_restart.record_acknowledged, state)
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
            assert (KEY, "trust") not in [(c["key"], c["mode"]) for c in body.get("chats", [])]
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_an_all_chats_trust_the_disk_refused_applies_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=1))
            answer = await mode_scope._press_all_chats(state, "trust", None, None)
            assert answer.status == 503
            mode_scope._write_default.assert_not_awaited()
            mode_scope.apply_all_chats.assert_not_awaited()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_trust_pick_before_the_boot_arms_the_record_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart, mode_scope, owed_tabs

        monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
        slot = SimpleNamespace(key="chat-1", memory_mode="persistent", _app="", _trust=False)
        state = SimpleNamespace(_slots={"chat-1": slot})
        chat_trust_restart.expect_record(state)  # the gateway serves; arm has not run
        answer = await mode_scope.before_pick(
            state, "trust", slot, owner_set=True, audit_caller=lambda c: c
        )
        assert answer is not None and answer.status == 503
        assert slot._trust is False

    @pytest.mark.asyncio
    async def test_a_record_whose_sync_failed_is_written_again(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart

        state = await _boot(home)
        try:
            state.get_slot(KEY)._trust = True

            def _refused(_directory, **_kwargs):
                raise OSError("sync refused")

            with monkeypatch.context() as m:
                m.setattr(kept_grants, "_sync_dir", _refused)
                assert await asyncio.to_thread(chat_trust_restart.record, state) is False
            assert await asyncio.to_thread(chat_trust_restart.record, state) is True
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
            assert (KEY, "trust") in [(c["key"], c["mode"]) for c in body.get("chats", [])]
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_newer_pick_while_the_save_writes_refuses_the_older(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            older = mode_scope.begin_pick(state, slot, own=True)
            real = chat_trust_restart.propose

            def _newer_begins(*args, **kwargs):
                release = real(*args, **kwargs)
                mode_scope.begin_pick(state, slot, own=True)  # Reads, sent meanwhile
                return release

            monkeypatch.setattr(chat_trust_restart, "propose", _newer_begins)
            answer = await mode_scope.before_pick(
                state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=older
            )
            assert answer is not None and answer.status == 409
            writer = getattr(state, chat_trust_restart._WRITER_ATTR)
            assert writer.proposed == {}
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_saved_pick_survives_the_boot_pick_drop(self, home: Path) -> None:  # noqa: F811
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            setattr(state, chat_trust_restart._RESTORED_ATTR, False)  # the restore still runs
            pick = mode_scope.begin_pick(state, slot, own=True)
            assert (
                await mode_scope.before_pick(
                    state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=pick
                )
                is None
            )
            chat_trust_restart.note_mode_pick(state, slot)  # what apply_approval_mode runs
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
            assert (KEY, "trust") in [(c["key"], c["mode"]) for c in body.get("chats", [])]
            pick()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_newer_pick_drops_the_older_saved_trust(self, home: Path) -> None:  # noqa: F811
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            older = mode_scope.begin_pick(state, slot, own=True)
            assert (
                await mode_scope.before_pick(
                    state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=older
                )
                is None
            )
            mode_scope.begin_pick(state, slot, own=True)  # the owner picks Normal now
            assert await asyncio.to_thread(chat_trust_restart.record_acknowledged, state)
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
            assert (KEY, "trust") not in [(c["key"], c["mode"]) for c in body.get("chats", [])]
            older()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_an_all_chats_save_keeps_the_chats_following(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            seen: list[list[dict]] = []

            async def _apply(*_a, **_k):
                body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
                seen.append(body.get("chats", []))
                return 1

            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
            answer = await mode_scope._press_all_chats(state, "trust", None, None)
            assert answer.status == 200
            assert seen and [(c["key"], c["mode"], c["own_pick"]) for c in seen[0]] == [
                (KEY, "trust", False)
            ]
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_pick_for_every_chat_overtakes_an_older_saved_trust(
        self, home: Path  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            older = mode_scope.begin_pick(state, slot, own=True)
            assert (
                await mode_scope.before_pick(
                    state, "trust", slot, owner_set=True, audit_caller=lambda c: c, pick=older
                )
                is None
            )
            mode_scope.begin_pick(state, None)  # Normal for every chat, no chat named
            assert not older.is_newest()
            writer = getattr(state, chat_trust_restart._WRITER_ATTR)
            assert writer.proposed == {}
            older()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_pick_for_every_chat_during_the_press_wins_over_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)

            async def _default_then_newer_pick(_mode, **_kw):
                mode_scope.begin_pick(state, None)  # Normal for every chat, meanwhile

            monkeypatch.setattr(mode_scope, "_write_default", _default_then_newer_pick)
            answer = await mode_scope._press_all_chats(state, "trust", None, None)
            assert answer.status == 200
            assert slot._trust is False
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_crewmate_chat_is_not_saved_by_an_all_chats_press(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            seen: list[list[dict]] = []

            async def _apply(*_a, **_k):
                body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
                seen.append(body.get("chats", []))
                return 0

            monkeypatch.setattr(chat_trust_restart, "_profile_modes", lambda slots: {KEY: "normal"})
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
            assert (await mode_scope._press_all_chats(state, "trust", None, None)).status == 200
            assert seen and (KEY, "trust") not in [(c["key"], c["mode"]) for c in seen[0]]
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_pick_after_the_plan_read_is_never_overwritten_by_the_press(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)

            def _newer_pick_meanwhile(_slots):
                mode_scope.begin_pick(state, slot, own=True)  # Normal in the chat
                return {}

            written: list[str] = []
            real_tmp = kept_grants._synced_tmp

            def _tmp(path, text):
                written.append(text)
                return real_tmp(path, text)

            monkeypatch.setattr(chat_trust_restart, "_profile_modes", _newer_pick_meanwhile)
            monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=0))
            answer = await mode_scope._press_all_chats(state, "trust", None, None)
            assert answer.status == 503
            assert not any('"mode": "trust"' in text for text in written)
            mode_scope.apply_all_chats.assert_not_awaited()
        finally:
            await _settle(state)

    def test_a_drop_with_nothing_proposed_still_orders_against_a_save(self) -> None:
        import threading
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart as ctr

        held: list[bool] = []

        class _Lock:
            def __init__(self) -> None:
                self._lock = threading.Lock()

            def __enter__(self):
                held.append(True)
                return self._lock.__enter__()

            def __exit__(self, *exc):
                return self._lock.__exit__(*exc)

        writer = ctr._Writer()
        writer.commit = _Lock()  # type: ignore[assignment]
        state = SimpleNamespace(_slots={})
        setattr(state, ctr._WRITER_ATTR, writer)
        ctr.drop_proposals(state, "dashboard:chat-1")
        assert held == [True] and writer.gen == 1

    def test_a_press_claim_drops_an_overtaken_trust_and_keeps_its_own(self) -> None:
        from types import SimpleNamespace

        from kiro_crew.dashboard import chat_trust_restart as ctr
        from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

        a, b = _ChatSlot(key="chat-a"), _ChatSlot(key="chat-b")
        writer = ctr._Writer()
        state = SimpleNamespace(_slots={a.key: a, b.key: b})
        setattr(state, ctr._WRITER_ATTR, writer)
        older = ctr.HeldMode(a.key, "trust", ctr._session_of(a), True, owner_set=True)
        own = ctr.HeldMode(b.key, "trust_reads", ctr._session_of(b), True)
        writer.proposed.update({a.key: older, b.key: own})
        # A row pick's saved Trust the press overtook goes; the press's own entry stays.
        ctr.drop_proposals(state, ctr._session_of(a), keep=(own,))
        ctr.drop_proposals(state, ctr._session_of(b), keep=(own,))
        assert writer.proposed == {b.key: own}

    @pytest.mark.asyncio
    async def test_all_chats_saves_approve_for_me_only_where_it_can_run(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            seen: list[list[dict]] = []

            async def _apply(*_a, **_k):
                body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {}
                seen.append(body.get("chats", []))
                return 0

            monkeypatch.setattr(
                mode_scope, "approve_for_me_eligible", AsyncMock(return_value=False)
            )
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
            answer = await mode_scope._press_all_chats(state, "approve_for_me", None, None)
            assert answer.status == 200
            assert seen and all(c["mode"] != "approve_for_me" for c in seen[0])
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_all_chats_turns_approve_for_me_on_only_where_it_saved_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            # The chat was busy when the press saved, and is idle by the time it applies.
            monkeypatch.setattr(
                mode_scope, "approve_for_me_eligible", AsyncMock(return_value=False)
            )
            monkeypatch.setattr(mode_scope, "approve_for_me_on", AsyncMock(return_value=True))
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
            answer = await mode_scope._press_all_chats(state, "approve_for_me", None, None)
            assert answer.status == 200
            mode_scope.approve_for_me_on.assert_not_awaited()
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_normal_for_every_chat_is_not_held_back_by_a_pick_in_one(
        self, home: Path  # noqa: F811
    ) -> None:
        """Opus r81: no pick in one chat holds back the owner's every-chat off-switch."""
        from kiro_crew.dashboard import mode_scope

        state = await _boot(home)
        try:
            slot = state.get_slot(KEY)
            every = mode_scope.begin_pick(state, None)
            mode_scope.begin_pick(state, slot, own=False)  # an app's pick in one chat
            assert mode_scope.apply_fence(every, None, "normal") is None
            fence = mode_scope.apply_fence(every, None, "trust")
            assert fence is not None and fence() is False
            one = mode_scope.begin_pick(state, slot, own=True)
            fence = mode_scope.apply_fence(one, slot, "normal")
            assert fence is not None and fence() is True
        finally:
            await _settle(state)

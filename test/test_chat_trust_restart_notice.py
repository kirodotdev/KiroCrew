"""A chat's Trust or Read is kept across a gateway exit the user did not choose.

The shutdown save every restart runs, the periodic flush a crash leaves behind, and
a write right after each mode change record which open chats hold a mode, in a
signed record the agent cannot reach (``kept_grants``). The next boot gives each
kept chat its mode back and says so in the chat. A stop the user chose ends them:
the next boot restores nothing and posts nothing. A recorded chat that comes back
without its mode (the policy now denies it, its record could not be verified, it is
a crewmate chat or a worker that follows another chat) is told that it was turned
off.

A restart here is two dashboard states over one data home. The first boots through
the gateway's restore seam, gets a mode on a chat and stops the way a stopping
gateway does; the second boots through the same seam as a new process.

A chat whose tools still run unasked with nobody acting is owed no turned-off
notice: an app-owned chat, whose app sets its mode again, a chat a live auto-approve
grant reaches, and a crewmate's chat, whose Profile seeds its mode again at its next
turn.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew import atomic_write, kept_grants
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import token_secret
from kiro_crew.dashboard.chat_handlers import api_chat_mode
from kiro_crew.dashboard.chat_utils import _history_key_for, slot_history_key
from kiro_crew.dashboard.crewmate_approval import seed_for_turn
from kiro_crew.execution_context import read_session_execution
from kiro_crew.history import transcript_sort_key
from kiro_crew.members import member_slot_key
from kiro_crew.safety_override import safety_override
from kiro_crew.testing.wait import async_wait_until, await_until

KEY = "chat-1-nightly"
TITLE = "Nightly monitor loop"


def _record(home: Path) -> Path:
    return home / kept_grants.KEPT_GRANTS_LEAF / kept_grants.CHATS_RECORD


def _cfg() -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(
            restore_window_minutes=30,
            restore_sessions=True,
            idle_slot_sweep_days=0,
            surface_channel_sessions=False,
        )
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home holding one open chat with a transcript, and its own signing key."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    seed = _make_state(tmp_path / "sessions")
    seed.conversation_log.append(_history_key_for(KEY), "user", "Check the nightly job.")
    seed.conversation_log.append(_history_key_for(KEY), "assistant", "On it.")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY], "ts": 0.0}), encoding="utf-8"
    )
    return tmp_path


def _new_process() -> None:
    """The module state a fresh gateway image starts with."""
    kept_grants._reset_for_tests()
    chat_trust_restart._reset_for_tests()


async def _boot(home: Path):
    """A gateway's boot: a fresh state restored through the dashboard restore seam."""
    _new_process()
    state = _make_state(home / "sessions")
    await await_until(
        asyncio.ensure_future(srv._restore_dashboard_sessions(state, _cfg())),
        what="dashboard restore",
    )
    assert state.get_slot(KEY) is not None, "the open chat was not restored"
    report = chat_trust_restart.report_task(state)
    if report is not None:
        await await_until(report, what="restart report")
    return state


async def _booted_with_mode(home: Path, mode: str):
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot.title = TITLE
    slot._titled = True
    setattr(slot, "_trust" if mode == "trust" else "_trust_reads", True)
    return state


async def _restore_and_report(state, held) -> None:
    """The boot's restore, and the report it starts, both run to the end."""
    for name in (chat_trust_restart._RESTORED_ATTR, chat_trust_restart._ENDED_ATTR):
        setattr(state, name, False)
    setattr(state, chat_trust_restart._HELD_ATTR, held)
    setattr(state, chat_trust_restart._BACK_ATTR, None)
    await chat_trust_restart.restore_or_report(state, held)
    report = chat_trust_restart.report_task(state)
    if report is not None:
        await await_until(report, what="restart report")


def _notes_for(state) -> list[dict]:
    return [n for n in state._notification_log if n.get("slot") == KEY]


def _rows_about_mode(state) -> list[dict]:
    return [
        m
        for m in state.get_slot(KEY).messages
        if m.get("role") == "system" and "restarted" in m.get("content", "")
    ]


def _turned_off_rows(state) -> list[dict]:
    return [
        m for m in _rows_about_mode(state) if m.get("meta", {}).get("kind") == "trust_reset_notice"
    ]


def _arm_startup_grant(state, grant: str) -> None:
    """Arm the grant a boot arms before its restore: a declared one, or the launch one.

    ``agent.dangerously_skip_permissions`` declares the first, ``gateway --approval
    yolo`` the second (``_apply_startup_yolo``, run by ``start_dashboard``).
    """
    agent = SimpleNamespace(dangerously_skip_permissions=grant == "declared", yolo_duration="6h")
    launch = "yolo" if grant == "launch" else None
    with patch("kiro_crew.safety_override.sel"):
        srv._apply_startup_yolo(state, SimpleNamespace(agent=agent), approval_mode=launch)
    assert safety_override().is_active() is True


async def _settle(state) -> None:
    pending = getattr(state, "last_notification_persist", None)
    if pending is not None:
        await await_until(asyncio.ensure_future(pending), what="note persist")


class TestARestartKeepsTheMode:
    @pytest.mark.asyncio
    async def test_a_restart_keeps_a_trusted_chat_in_trust_and_says_nothing(
        self, home: Path
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        # Every restart path (the in-place re-exec, ``kirocrew restart``'s SIGTERM,
        # an update) runs this save before the process goes.
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is True
            # The session's stored policy follows, as a picker pick writes it.
            after.sessions.set_approval_policy.assert_any_call(slot_history_key(slot), "auto")
            # Its tools run as they did before the exit: nothing for the owner to do.
            assert chat_trust_restart.report_task(after) is None
            assert _notes_for(after) == []
            assert _rows_about_mode(after) == []
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_crash_after_the_periodic_flush_keeps_it_too(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        # No shutdown save: the process dies after a flush tick.
        before._flush_dirty_slots()

        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is True
            assert _notes_for(after) == []
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_read_mode_is_kept_and_says_nothing(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust_reads")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust_reads is True and slot._trust is False
            assert _notes_for(after) == []
            assert _rows_about_mode(after) == []
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_mode_turned_off_just_before_a_crash_is_not_kept(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        before._flush_dirty_slots()
        assert _record(home).exists()
        # Normal picked, then the process dies before the next flush tick: the
        # write the change scheduled is what the next boot reads.
        before.get_slot(KEY)._trust = False
        await async_wait_until(lambda: not _record(home).exists(), off_loop=True)

        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False
        assert _notes_for(after) == []

    @pytest.mark.asyncio
    async def test_turning_a_mode_off_removes_the_record_before_the_change_returns(
        self, home: Path
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        before._flush_dirty_slots()
        assert _record(home).exists()
        # Nothing yields between the change and the check: a crash here, before the
        # scheduled rewrite, must not find a record that restores the mode.
        before.get_slot(KEY)._trust = False
        assert not _record(home).exists()

        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False
        assert _notes_for(after) == []


def _english_notes() -> dict[str, str]:
    catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
    notes = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
    return {k: v.replace("{{productName}}", "Kiro Crew") for k, v in notes["systemNote"].items()}


@pytest.mark.parametrize(
    ("mode", "copy_id"),
    [("trust", "trust_turned_off_by_restart"), ("trust_reads", "reads_turned_off_by_restart")],
)
def test_each_note_names_its_dashboard_copy(mode: str, copy_id: str) -> None:
    """The copy's English, filled with the chat's title, is what the note stores."""
    copy = chat_trust_restart.note_copy(mode, TITLE)
    assert copy == {"id": copy_id, "params": {"chat": TITLE}}
    english = _english_notes()
    assert english[f"{copy_id}_title"] == chat_trust_restart.note_title(mode)
    assert english[f"{copy_id}_body"].replace("{{chat}}", TITLE) == chat_trust_restart.note_body(
        mode, TITLE
    )


@pytest.mark.parametrize(
    ("mode", "copy_id", "title_id"),
    [
        ("trust", "trust_turned_off_in_chats", "trust_turned_off_by_restart"),
        ("trust_reads", "reads_turned_off_in_chats", "reads_turned_off_by_restart"),
    ],
)
def test_the_many_chats_note_names_its_dashboard_copy(
    mode: str, copy_id: str, title_id: str
) -> None:
    """The counted note's English is what it stores; its title is the one-chat title."""
    copy = chat_trust_restart.chats_note_copy(mode, 149)
    assert copy == {"id": copy_id, "params": {"count": 149}}
    english = _english_notes()
    assert english[f"{title_id}_title"] == chat_trust_restart.note_title(mode)
    assert english[f"{copy_id}_body_other"].replace(
        "{{count}}", "149"
    ) == chat_trust_restart.chats_note_body(mode, 149)


@pytest.mark.parametrize(("mode", "copy_id"), [("trust", "trust"), ("trust_reads", "reads")])
def test_the_counted_note_names_the_button_only_where_a_chat_offers_it(
    mode: str, copy_id: str
) -> None:
    """Policy can hide the button in every counted chat, so the note never orders a press."""
    english = _english_notes()
    bodies = [
        chat_trust_restart.chats_note_body(mode, 149),
        english[f"{copy_id}_turned_off_in_chats_body_one"],
        english[f"{copy_id}_turned_off_in_chats_body_other"],
    ]
    for body in bodies:
        assert "Press" not in body
        assert body.endswith(("where it is offered.", "if it is offered."))


class TestAUserStopEndsTheMode:
    @pytest.mark.asyncio
    async def test_a_user_stop_ends_the_mode_and_owes_no_notice(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        # ``kirocrew stop``, the desktop Quit or Ctrl+C, before the process goes.
        assert kept_grants.mark_user_stop("cli")

        with patch("kiro_crew.sel.sel") as audit:
            after = await _boot(home)
        slot = after.get_slot(KEY)
        assert slot._trust is False
        assert (slot_history_key(slot), "auto") not in [
            c.args for c in after.sessions.set_approval_policy.call_args_list
        ]
        assert _notes_for(after) == []
        assert _rows_about_mode(after) == []
        assert not _record(home).exists()
        cleared = [
            c.kwargs
            for c in audit.return_value.log_api_access.call_args_list
            if c.kwargs.get("operation") == "mode_change:normal"
        ]
        assert cleared and "cleared_by_user_stop" in cleared[0]["resources"]

    @pytest.mark.asyncio
    async def test_the_next_restart_after_that_keeps_again(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        kept_grants.mark_user_stop("cli")
        stopped = await _boot(home)
        stopped.get_slot(KEY)._trust = True
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, stopped)

        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is True
        finally:
            await _settle(after)


class TestARecordItCannotTrustKeepsNothing:
    @pytest.mark.parametrize("tamper", ["mode", "unsigned"])
    @pytest.mark.asyncio
    async def test_a_tampered_or_unsigned_record_keeps_nothing(
        self, home: Path, tamper: str
    ) -> None:
        before = await _booted_with_mode(home, "trust_reads")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        envelope = json.loads(_record(home).read_text(encoding="utf-8"))
        if tamper == "mode":
            envelope["body"]["chats"][0]["mode"] = "trust"
        else:
            del envelope["mac"]
        _record(home).write_text(json.dumps(envelope), encoding="utf-8")

        after = await _boot(home)
        slot = after.get_slot(KEY)
        assert slot._trust is False and slot._trust_reads is False
        assert not _record(home).exists()

    @pytest.mark.asyncio
    async def test_a_policy_that_now_denies_the_mode_keeps_nothing_and_says_so(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )
        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is False
            [note] = _notes_for(after)
            assert note["title"] == "Trust mode was turned off by a restart"
            assert note["i18n"]["id"] == "trust_turned_off_by_restart"
            [row] = _turned_off_rows(after)
            assert row["meta"]["approval_mode"] == "trust"
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_restore_the_slot_refuses_leaves_no_auto_policy(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The ceiling denies Trust between the restore's check and the slot's own:
        # the chat stays Normal and its session must not keep an "auto" policy.
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        monkeypatch.setattr(
            "kiro_crew.dashboard.state_parts.chat_slot.session_mode_permitted",
            lambda mode: mode == "normal",
        )
        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is False
            assert (slot_history_key(slot), "auto") not in [
                c.args for c in after.sessions.set_approval_policy.call_args_list
            ]
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_deny_landing_as_the_restore_writes_its_policy_clears_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        real_give_back = chat_trust_restart.give_back

        def _deny_on_the_policy_write(state, slot):
            def _write(key, policy):
                if policy == "auto":
                    # The ceiling denies Trust right as the restore publishes it.
                    monkeypatch.setattr(
                        "kiro_crew.dashboard.state_parts.chat_slot.session_mode_permitted",
                        lambda mode: mode == "normal",
                    )

            state.sessions.set_approval_policy.side_effect = _write
            real_give_back(state, slot)

        monkeypatch.setattr(chat_trust_restart, "give_back", _deny_on_the_policy_write)
        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is False
            calls = [c.args for c in after.sessions.set_approval_policy.call_args_list]
            assert calls[-1] == (slot_history_key(slot), "")
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_pick_before_the_restore_survives_a_crash(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        async def _pick_then_crash(state, held):
            await _pick(state, KEY, "normal")

        with monkeypatch.context() as crash:
            crash.setattr(chat_trust_restart, "restore_or_report", _pick_then_crash)
            await _boot(home)
        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before_restore", ["flush", "mode_change"])
    async def test_a_crash_before_the_restore_resolves_keeps_the_record(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, before_restore: str
    ) -> None:
        # The flush tick or a mode change elsewhere (another chat's restore) lands
        # while this chat is still Normal, then the process dies before its restore.
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        async def _tick_then_crash(state, held):
            if before_restore == "flush":
                state._flush_dirty_slots()
            else:
                chat_trust_restart.note_trust_changed()

        with monkeypatch.context() as crash:
            crash.setattr(chat_trust_restart, "restore_or_report", _tick_then_crash)
            await _boot(home)
        assert _record(home).exists()
        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is True
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_pick_before_the_restore_stays_won_after_a_flush(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        async def _pick_flush_then_crash(state, held):
            await _pick(state, KEY, "normal")
            state._flush_dirty_slots()

        with monkeypatch.context() as crash:
            crash.setattr(chat_trust_restart, "restore_or_report", _pick_flush_then_crash)
            await _boot(home)
        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False

    @pytest.mark.asyncio
    async def test_a_pick_made_while_the_boot_restores_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The owner picks Normal on the chat after it came back but before the restore
        # ended: the restore must not put Trust back over that pick.
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        real = chat_trust_restart.restore_or_report

        async def _owner_picks_first(state, held):
            await _pick(state, KEY, "normal")
            await real(state, held)

        monkeypatch.setattr(chat_trust_restart, "restore_or_report", _owner_picks_first)
        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is False
            # The owner's own choice, not a mode the restart lost.
            assert _turned_off_rows(after) == []
            assert _notes_for(after) == []
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_record_a_denied_restore_left_is_not_kept_for_a_later_boot(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        with monkeypatch.context() as denied:
            denied.setattr(
                "kiro_crew.approval_mode_policy.session_mode_permitted",
                lambda mode: mode == "normal",
            )
            refused = await _boot(home)
            await _settle(refused)
        # The chat came back Normal and nothing changed it, yet the next flush must
        # not leave the old record behind for a boot whose policy permits Trust.
        assert refused.get_slot(KEY)._trust is False
        await asyncio.to_thread(refused._flush_dirty_slots)
        assert not _record(home).exists()

        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False

    @pytest.mark.asyncio
    async def test_a_chat_now_on_another_session_keeps_nothing(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
        body["chats"][0]["session"] = "dashboard:someone-else"
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", body)

        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is False
            assert len(_turned_off_rows(after)) == 1
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_the_older_unsigned_record_only_reports(self, home: Path) -> None:
        # What an earlier release left at the data-home root: a notice, never a grant.
        (home / chat_trust_restart.LEGACY_RECORD_FILE).write_text(
            json.dumps({"version": 1, "chats": [{"key": KEY, "mode": "trust"}]}),
            encoding="utf-8",
        )
        after = await _boot(home)
        try:
            assert after.get_slot(KEY)._trust is False
            assert len(_turned_off_rows(after)) == 1
            assert not (home / chat_trust_restart.LEGACY_RECORD_FILE).exists()
        finally:
            await _settle(after)


class TestNothingIsOwed:
    @pytest.mark.asyncio
    async def test_a_chat_that_never_held_a_mode_gets_no_notice(self, home: Path) -> None:
        before = await _boot(home)
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        after = await _boot(home)
        assert _notes_for(after) == []
        assert _rows_about_mode(after) == []

    @pytest.mark.asyncio
    async def test_a_state_that_did_not_boot_records_nothing(self, home: Path) -> None:
        # The record is written only after a boot took the previous one, so a
        # state built any other way cannot overwrite a record nobody has read.
        state = _make_state(home / "sessions")
        chat_persistence.restore_open_slots(state)
        state.get_slot(KEY)._trust = True
        state._flush_dirty_slots()
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, state)
        assert not _record(home).exists()

    @pytest.mark.parametrize("grant", ["declared", "launch"])
    @pytest.mark.asyncio
    async def test_a_kept_chat_keeps_its_own_trust_beside_a_startup_grant(
        self, home: Path, grant: str
    ) -> None:
        # The chat's own Trust is independent of a grant boot armed before the
        # restore, so it outlasts that grant ending later.
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        _arm_startup_grant(before, grant)
        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is True
            assert after.is_yolo_active() and after.yolo_reaches(slot)
            assert _turned_off_rows(after) == []
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_chat_the_launch_grant_does_not_reach_is_still_told(self, home: Path) -> None:
        # ``gateway --approval yolo`` leaves a channel-linked chat asking, so that
        # chat is still owed the notice.
        state = await _boot(home)
        _arm_startup_grant(state, "launch")
        slot = state.get_slot(KEY)
        slot._slack_channel = "C1"
        assert state.is_yolo_active() and not state.yolo_reaches(slot)

        await _restore_and_report(state, (chat_trust_restart.HeldMode(KEY, "trust"),))
        await _settle(state)
        assert len(_notes_for(state)) == 1
        assert len(_turned_off_rows(state)) == 1

    @pytest.mark.asyncio
    async def test_an_app_owned_chat_is_not_recorded(self, home: Path) -> None:
        # The app that owns the chat sets its mode again after the restart.
        before = await _booted_with_mode(home, "trust")
        before.get_slot(KEY)._app = "an-app"
        before._flush_dirty_slots()
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        assert not _record(home).exists()


def _set_profile_mode(home: Path, mode: str) -> None:
    """Write ``agents.pixel.approval_mode``, the setting the Profile tab writes."""
    path = home / "config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["agents"]["pixel"]["approval_mode"] = mode
    path.write_text(json.dumps(config), encoding="utf-8")
    _invalidate_config_cache()


async def _restored_crewmate_chat(state, thread, which: str):
    """The crewmate's conductor thread or one of its workers, as a restart leaves it."""
    chat = thread
    if which == "worker":
        chat = state.get_slot((await asyncio.to_thread(_create, state, thread))["target"])
    # Rebuilt with no mode, and its Profile not seeded into it yet.
    chat._trust = chat._trust_reads = False
    chat._member_approval_seeded = False
    return chat


class TestACrewmatesProfileGivesTheModeBack:
    @pytest.mark.parametrize("which", ["conductor", "worker"])
    @pytest.mark.parametrize(
        "profile, owed",
        [("", False), ("trust", False), ("trust_reads", True), ("normal", True)],
    )
    @pytest.mark.asyncio
    async def test_a_crewmate_chat_is_told_only_when_its_profile_does_not_seed_trust(
        self, crewmate, tmp_path: Path, which: str, profile: str, owed: bool  # noqa: F811
    ) -> None:
        state, thread, _execution = crewmate
        await asyncio.to_thread(_set_profile_mode, tmp_path, profile)
        chat = await _restored_crewmate_chat(state, thread, which)

        held = (chat_trust_restart.HeldMode(chat.key, "trust"),)
        await _restore_and_report(state, held)
        await _settle(state)
        notes = [n for n in state._notification_log if n.get("slot") == chat.key]
        assert len(notes) == (1 if owed else 0)

        # The chat's next turn start seeds its Profile's mode: Trust is back
        # exactly when no notice was posted.
        config = await asyncio.to_thread(KiroCrewConfig.load)
        execution = await asyncio.to_thread(
            read_session_execution, slot_history_key(chat), required=True
        )
        assert seed_for_turn(state, chat, config, execution)
        assert chat._trust is (not owed)

    def test_a_seeded_crewmate_chat_is_recorded_as_not_kept(self) -> None:
        # Its Profile seeds the mode at its next turn, so it is not the owner's to keep.
        slot = SimpleNamespace(_member_approval_seeded=True)
        assert chat_trust_restart._keepable(slot) is False


@web.middleware
async def _owner(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


async def _pick(state, slot_key: str, mode: str, *, status: int = 200) -> None:
    """The notice's Turn Trust back on button: the picker's own ``POST /api/chat/mode``."""
    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": slot_key})
        assert resp.status == status, await resp.text()


def _lead_and_worker(state, monkeypatch: pytest.MonkeyPatch):
    """The open chat and a worker it dispatched, restored the way a restart restores it."""
    from kiro_crew.crew_log import session_tree_projection
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.slot_persistence.metadata_codec import _read_created_by

    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    lead = state.get_slot(KEY)
    # Its creator claim confirmed by the crew log, following its creator again.
    worker = state.get_or_create_slot("chat-2-worker")
    monkeypatch.setattr(sc, "_creation_parent", lambda key: KEY)
    monkeypatch.setattr(
        session_tree_projection,
        "creator_of",
        lambda key: KEY if key == worker.key else "",
    )
    _read_created_by(SimpleNamespace(meta={"created_by": KEY}, slot=worker))
    assert worker._created_by == KEY and worker._posture_inherited is True
    return lead, worker


class TestTheWorkersFollowTheirCreator:
    @pytest.mark.asyncio
    async def test_a_kept_lead_raises_its_verified_worker_as_a_pick_would(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = await _boot(home)
        lead, worker = _lead_and_worker(state, monkeypatch)
        entry = chat_trust_restart.HeldMode(KEY, "trust", slot_history_key(lead), True)

        await _restore_and_report(state, (entry,))
        await _settle(state)
        assert lead._trust is True
        # The picker's walk re-raised the worker on its recorded creation edge.
        assert worker._trust is True
        assert _turned_off_rows(state) == []

    def test_an_inherited_worker_is_recorded_as_not_kept(self) -> None:
        # It follows its creator again, so its own mode is not recorded as kept.
        slot = SimpleNamespace(_posture_inherited=True)
        assert chat_trust_restart._keepable(slot) is False

    @pytest.mark.asyncio
    async def test_the_turned_off_notice_grants_nothing_and_its_pick_does(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = await _boot(home)
        lead, worker = _lead_and_worker(state, monkeypatch)

        await _restore_and_report(state, (chat_trust_restart.HeldMode(KEY, "trust"),))
        await _settle(state)
        [row] = _turned_off_rows(state)
        assert row["meta"]["approval_mode"] == "trust"
        # The notice alone turns nothing on, for the lead or the worker it created.
        assert lead._trust is False and worker._trust is False
        assert state.sessions.get_approval_policy(slot_history_key(lead)) != "auto"

        await _pick(state, KEY, row["meta"]["approval_mode"])
        assert lead._trust is True
        assert worker._trust is True


class TestATurnedOffModeIsOnDiskBeforeItIsAnswered:
    @pytest.mark.asyncio
    async def test_normal_answers_only_after_the_removal_is_synced_off_the_loop(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = await _booted_with_mode(home, "trust")
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.owner_id = ""
        state._flush_dirty_slots()
        assert _record(home).exists()
        loop_thread = threading.get_ident()
        release = threading.Event()
        calls: list[tuple[int, bool, bool]] = []
        real = atomic_write.fsync_dir

        def _held_sync(path, **kwargs) -> None:
            gone = not _record(home).exists()
            calls.append((threading.get_ident(), gone, state.push_slots_update.called))
            if gone:
                # Bounded: released below, or the test has already failed.
                release.wait(timeout=30)
            real(path, **kwargs)

        monkeypatch.setattr(kept_grants, "fsync_dir", _held_sync, raising=False)
        state.push_slots_update.reset_mock()
        pick = asyncio.ensure_future(_pick(state, KEY, "normal"))
        try:
            await async_wait_until(lambda: any(gone for _, gone, _ in calls))
            # The sync that makes the removal durable is held, and the answer waits on it.
            assert not pick.done()
        finally:
            release.set()
        await await_until(pick, what="the Normal pick")
        assert state.get_slot(KEY)._trust is False
        assert loop_thread not in {thread for thread, _, _ in calls}
        # The slots update the picker shows comes after that sync, with the answer.
        assert not any(pushed for _, gone, pushed in calls if gone)
        assert state.push_slots_update.called


class TestAPickedWorkerIsOwedNothing:
    """A worker's inherited mode is recorded without its session, so only its live chat
    can tell that somebody picked a mode for it, or for the creator it follows."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("picked", ["the worker", "its creator"])
    @pytest.mark.parametrize("when", ["", "before", "after", "report", "row"])
    async def test_a_mode_picked_since_the_boot_leaves_no_row_and_no_bell(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, when: str, picked: str
    ) -> None:
        """*when*: before or after the boot reads the record, while the report loads the
        worker's window, or once its row is written. Unpicked, it is told as ever."""
        from kiro_crew.dashboard import state as dashboard_state

        _new_process()
        state = _make_state(home / "sessions")
        state.get_or_create_slot(KEY)
        lead, worker = _lead_and_worker(state, monkeypatch)
        other = state.get_or_create_slot("chat-3-other")
        chats = [
            {"key": s.key, "mode": "trust", "session": slot_history_key(s), "keep": False}
            for s in (worker, other)
        ]
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": chats})
        monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
        chat_trust_restart.expect_record(state)
        real_load = dashboard_state.load_window_off_loop

        def _pick_now(moment: str) -> None:
            if when == moment:
                target = worker if picked == "the worker" else lead
                chat_trust_restart.note_mode_pick(state, target)

        async def _window(slot):
            await real_load(slot)
            _pick_now("report" if slot is worker else "row")

        monkeypatch.setattr(dashboard_state, "load_window_off_loop", _window)
        _pick_now("before")
        held = await asyncio.to_thread(chat_trust_restart.arm, state)
        assert [entry.session for entry in held] == ["", ""]
        _pick_now("after")
        await _restore_and_report(state, held)
        try:
            told = [
                slot.key
                for slot in (worker, other)
                if any(m.get("meta", {}).get("kind") == "trust_reset_notice" for m in slot.messages)
            ]
            assert told == ([worker.key, other.key] if when in ("", "row") else [other.key])
            [note] = _restart_notes(state)
            many = {"id": "trust_turned_off_in_chats", "params": {"count": 2}}
            assert (note["i18n"] == many) is (when == "")
            assert when == "" or note["slot"] == other.key
        finally:
            await _settle(state)

    @pytest.mark.asyncio
    async def test_a_pick_during_the_report_ends_the_workers_entry_in_the_record(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = await _boot(home)
        _, worker = _lead_and_worker(state, monkeypatch)
        ours, other = (chat_trust_restart.HeldMode(key, "trust") for key in (worker.key, KEY))
        chat_trust_restart._set_pending(state, frozenset({ours, other}))
        chat_trust_restart.note_mode_pick(state, worker)
        assert getattr(state, chat_trust_restart._WRITER_ATTR).pending == {other}
        await _settle(state)


def _two_trusted() -> dict:
    """The record of two chats the owner had on Trust."""
    return {
        "chats": [
            {
                "key": key,
                "mode": "trust",
                "session": _history_key_for(key),
                "keep": True,
                "owner_set": True,
                "own_pick": True,
            }
            for key in ("chat-1", "chat-2")
        ]
    }


@pytest.fixture
def slow_removal(monkeypatch: pytest.MonkeyPatch):
    """The first removal of the chats record waits for ``go``, as on a stalled disk."""
    held = SimpleNamespace(
        begun=threading.Event(), go=threading.Event(), done=threading.Event(), thread=None
    )
    real = kept_grants.remove_record

    def _remove(name, *args, **kwargs):
        if name != kept_grants.CHATS_RECORD or held.thread is not None:
            return real(name, *args, **kwargs)
        held.thread = threading.current_thread()
        held.begun.set()
        try:
            if held.thread is not threading.main_thread():
                assert held.go.wait(30)
            return real(name, *args, **kwargs)
        finally:
            held.done.set()

    monkeypatch.setattr(kept_grants, "remove_record", _remove)
    yield held
    held.go.set()
    # A removal still held when the test failed resolves the data home when it runs: it
    # must end here, before this home is undone, or it removes the next test's record.
    if held.begun.is_set():
        assert held.done.wait(30), "the held removal never ended"


class TestARemovalThatIsSlowOrFails:
    """A pick before the restore removes the old record off the loop, before its answer."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("restore_first", [True, False])
    async def test_the_pick_wins_and_the_loop_goes_on(
        self, home: Path, monkeypatch, slow_removal, restore_first: bool
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        slow_removal.thread = None
        real = chat_trust_restart.restore_or_report

        async def _pick_while_restoring(state, held) -> None:
            # Another chat's mode is still to come back, so the record holds it.
            other = chat_trust_restart.HeldMode("chat-9", "trust", "dashboard:chat-9", keep=True)
            getattr(state, chat_trust_restart._WRITER_ATTR).pending = frozenset({other})
            pick = asyncio.create_task(_pick(state, KEY, "normal"))
            # The loop turns here while the removal waits.
            await async_wait_until(slow_removal.begun.is_set)
            assert slow_removal.thread is not threading.main_thread()
            # The removal starts when the pick is noted, before the pick writes Normal:
            # the write lands next, and the answer then waits on the removal.
            await async_wait_until(lambda: state.get_slot(KEY)._trust is False)
            if restore_first:
                await real(state, held)
                assert state.get_slot(KEY)._trust is False
            assert not pick.done(), "answered while the old record was still on disk"
            slow_removal.go.set()
            await pick
            if not restore_first:
                await real(state, held)
            assert state.get_slot(KEY)._trust is False
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {"chats": []}
            assert (KEY, "trust") not in [(c["key"], c["mode"]) for c in body["chats"]]

        with monkeypatch.context() as boot:
            boot.setattr(chat_trust_restart, "restore_or_report", _pick_while_restoring)
            after = await _boot(home)
        await _settle(after)
        # A crash right after the answer brings no Trust back.
        again = await _boot(home)
        assert again.get_slot(KEY)._trust is False
        await _settle(again)

    @pytest.mark.asyncio
    async def test_a_removal_that_fails_says_so_and_gives_no_mode_back(
        self, home: Path, monkeypatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        real = chat_trust_restart.restore_or_report

        async def _pick_on_a_dead_disk(state, held) -> None:
            monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
            monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
            await _pick(state, KEY, "normal", status=503)  # says it was not saved
            await real(state, held)

        monkeypatch.setattr(chat_trust_restart, "restore_or_report", _pick_on_a_dead_disk)
        after = await _boot(home)
        assert after.get_slot(KEY)._trust is False
        assert mode_scope.OLD_MODE_MAY_RETURN in [n.get("body") for n in after._notification_log]
        assert getattr(after, chat_trust_restart._WRITER_ATTR).removing is None
        await _settle(after)

    @pytest.mark.asyncio
    async def test_a_pick_before_the_boot_read_the_record_overrides_it_too(
        self, home: Path, slow_removal
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        slow_removal.thread = None
        _new_process()
        state = _make_state(home / "sessions")
        chat_trust_restart.note_mode_pick(state, None)
        await async_wait_until(slow_removal.begun.is_set)
        # The boot reads the record while the removal still waits.
        await asyncio.to_thread(chat_trust_restart.arm, state)
        assert getattr(state, chat_trust_restart._WRITER_ATTR).pending == frozenset()
        slow_removal.go.set()
        await chat_trust_restart.overridden_record_removed(state)
        assert not _record(home).exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "picked, back", [("chat-9", {"chat-1", "chat-2"}), ("chat-1", {"chat-2"}), ("", set())]
    )
    @pytest.mark.parametrize("when", ["before", "during", "after"])
    async def test_a_pick_ends_only_the_kept_modes_it_was_made_for(
        self, home: Path, monkeypatch, when: str, picked: str, back: set[str]
    ) -> None:
        """Also when it comes *when* the boot has not read the kept modes yet."""
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", _two_trusted())
        _new_process()
        monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
        state = _make_state(home / "sessions")
        chat_trust_restart.expect_record(state)
        loop, marked = asyncio.get_running_loop(), threading.Event()

        async def _answered() -> None:
            slot = state.get_or_create_slot(picked) if picked else None
            chat_trust_restart.note_mode_pick(state, slot)
            marked.set()
            await chat_trust_restart.overridden_record_removed(state)
            assert not _record(home).exists(), "answered while the old record was on disk"

        real, picks = kept_grants.read_record, []

        def _read(*args):
            body = real(*args)
            if when == "during":
                picks.append(asyncio.run_coroutine_threadsafe(_answered(), loop))
                assert marked.wait(30)
            return body

        monkeypatch.setattr(kept_grants, "read_record", _read)
        if when == "before":
            picks.append(asyncio.create_task(_answered()))
            await async_wait_until(marked.is_set)
        held = await asyncio.to_thread(chat_trust_restart.arm, state)
        if when == "after":
            picks.append(asyncio.create_task(_answered()))
        for pick in picks:
            await (pick if isinstance(pick, asyncio.Future) else asyncio.wrap_future(pick))
        slots = {key: state.get_or_create_slot(key) for key in ("chat-1", "chat-2")}
        await _restore_and_report(state, held)
        assert {key for key, slot in slots.items() if slot._trust} == back
        await _settle(state)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ends", ["fails", "never comes"])
    async def test_a_pick_is_answered_when_the_boot_never_reads_the_record(
        self, home: Path, monkeypatch, ends: str
    ) -> None:
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", _two_trusted())
        _new_process()
        state = _make_state(home / "sessions")
        state.begin_slot_list_rebuild()
        chat_trust_restart.expect_record(state)
        if ends == "never comes":
            monkeypatch.setattr("kiro_crew.dashboard.state._SLOT_LIST_PARTIAL_DEADLINE_S", 0)
        chat_trust_restart.note_mode_pick(state, state.get_or_create_slot("chat-9"))
        answer = asyncio.create_task(chat_trust_restart.overridden_record_removed(state))
        if ends == "fails":
            await asyncio.sleep(0)
            assert not answer.done() and _record(home).exists()
            arm = MagicMock(side_effect=RuntimeError("died"))
            monkeypatch.setattr(chat_trust_restart, "arm", arm)
            with pytest.raises(RuntimeError):
                await srv._restore_dashboard_sessions(state, _cfg())
        await await_until(answer, what="the pick's answer")
        assert not _record(home).exists()

    @pytest.mark.asyncio
    async def test_a_mode_that_ends_without_a_pick_is_off_the_disk_at_once(
        self, home: Path
    ) -> None:
        state = await _booted_with_mode(home, "trust")
        # A pick saved this Trust while the restore still ran.
        setattr(state, chat_trust_restart._RESTORED_ATTR, False)
        assert await asyncio.to_thread(chat_trust_restart.record_acknowledged, state)
        assert _record(home).exists()
        state.get_slot(KEY)._trust = False  # a policy, not a pick: nobody awaits a removal
        assert not _record(home).exists()
        await _settle(state)

    def test_a_pick_with_no_loop_to_run_a_thread_on_still_removes_it(self, home: Path) -> None:
        state = _make_state(home / "sessions")
        kept = frozenset({chat_trust_restart.HeldMode(KEY, "trust", "s", keep=True)})
        writer = chat_trust_restart._Writer(written=kept, pending=kept)
        setattr(state, chat_trust_restart._WRITER_ATTR, writer)
        chat_trust_restart.note_mode_pick(state, None)
        assert writer.removing is None
        assert writer.written == frozenset()


def _times(state) -> tuple[str, str, str]:
    """What the list orders the chat by, when it last moved, and the row that badges it."""
    row = state.get_slot(KEY).to_dict()
    return row["last_turn_ts"], row["last_activity_ts"], row["unread_ts"]


class TestTheNoticeIsNotActivity:
    """The restart's row reports on the chat; nobody wrote in it, so it moves nothing."""

    @pytest.mark.asyncio
    async def test_a_turned_off_chats_row_leaves_its_times_alone(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        idle = _times(before)
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )
        after = await _boot(home)
        try:
            [row] = _turned_off_rows(after)
            assert transcript_sort_key(row["ts"]) > transcript_sort_key(idle[0])
            assert _times(after) == idle
            assert after.get_slot(KEY).to_dict()["last_ts"] == row["ts"]
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_chat_trusted_before_its_first_message_stays_put(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # No row of anyone's yet: the restart's row is the whole transcript, and the
        # list must order the chat by its creation, not by the restart.
        empty = "chat-2-fresh"
        before = await _booted_with_mode(home, "trust")
        fresh = before.get_or_create_slot(empty)
        created = fresh.created_at
        # The birth record ``session_create`` writes: the only line on disk for a
        # chat made and then left idle.
        await asyncio.to_thread(
            before.conversation_log.update_metadata,
            _history_key_for(empty),
            {"_type": "metadata", "created_at": created},
        )
        fresh._trust = True
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )

        after = await _boot(home)
        try:
            slot = after.get_slot(empty)
            assert slot is not None and slot._trust is False
            [row] = [m for m in slot.messages if m.get("role") == "system"]
            d = slot.to_dict()
            assert d["created"] == created
            assert d["last_turn_ts"] == created
            assert (d["last_activity_ts"], d["unread_ts"]) == ("", "")
            assert d["last_ts"] == row["ts"]
        finally:
            await _settle(after)

    def test_a_crewmate_threads_row_moves_no_roster_recency(self, home: Path) -> None:
        # The Crewmates roster folds its recency from every row recorded on a DM
        # thread; a boot's Trust row is recorded as nothing, a reply as before.
        state = _make_state(home / "sessions")
        thread = member_slot_key("ada")
        recorded: list[object] = []
        with patch("kiro_crew.eventlog_hooks.submit", side_effect=recorded.append):
            for kind in (chat_trust_restart.KEPT_ROW_KIND, chat_trust_restart.ROW_KIND):
                state._record_member_row(
                    thread,
                    {
                        "role": "system",
                        "content": "Trust mode is still on: Kiro Crew restarted without being stopped.",
                        "ts": "1760000000.0",
                        "meta": {"kind": kind, "approval_mode": "trust"},
                    },
                )
            assert recorded == []
            state._record_member_row(
                thread, {"role": "assistant", "content": "The job passed.", "ts": "1760000001.0"}
            )
        assert len(recorded) == 1

    @pytest.mark.asyncio
    async def test_a_reply_after_the_row_still_moves_the_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )

        after = await _boot(home)
        try:
            [row] = _rows_about_mode(after)
            reply = after.get_slot(KEY).append(
                "assistant", "The job passed.", "msg", broadcast=False
            )
            assert transcript_sort_key(reply["ts"]) > transcript_sort_key(row["ts"])
            assert _times(after) == (reply["ts"], reply["ts"], reply["ts"])
        finally:
            await _settle(after)


async def _many_chats_rebooted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, *, deny: bool
):
    """*count* open trusted chats saved by one boot; returns the next boot's state.

    The next boot's restore is started, not awaited: the caller decides what to wait
    on. With *deny*, the policy in force at that boot denies Trust.
    """
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    keys = [f"chat-{i}-many" for i in range(1, count + 1)]
    seed = _make_state(tmp_path / "sessions")
    for key in keys:
        seed.conversation_log.append(_history_key_for(key), "user", "Keep going.")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": keys, "ts": 0.0}), encoding="utf-8"
    )
    _new_process()
    before = _make_state(tmp_path / "sessions")
    await await_until(
        asyncio.ensure_future(srv._restore_dashboard_sessions(before, _cfg())),
        what="dashboard restore",
    )
    for key in keys:
        before.get_slot(key)._trust = True
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    if deny:
        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
        )
    _new_process()
    after = _make_state(tmp_path / "sessions")
    boot = asyncio.ensure_future(srv._restore_dashboard_sessions(after, _cfg()))
    return after, keys, boot


def _restart_notes(state) -> list[dict]:
    return [n for n in state._notification_log if n.get("approval_mode")]


class TestManyChats:
    """A restart with a lot of chats in Trust: no flood, and the list does not wait."""

    @pytest.mark.asyncio
    async def test_a_hundred_and_fifty_kept_chats_post_no_note_and_no_row(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 150, deny=False)
        await await_until(boot, what="dashboard restore")
        try:
            assert all(after.get_slot(key)._trust is True for key in keys)
            assert chat_trust_restart.report_task(after) is None
            assert _restart_notes(after) == []
            assert not any(
                m.get("role") == "system" and "restarted" in m.get("content", "")
                for key in keys
                for m in after.get_slot(key).messages
            )
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_hundred_and_fifty_turned_off_chats_get_one_counted_note(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 150, deny=True)
        await await_until(boot, what="dashboard restore")
        report = chat_trust_restart.report_task(after)
        assert report is not None
        await await_until(report, what="restart report")
        try:
            [note] = _restart_notes(after)
            assert note["title"] == "Trust mode was turned off by a restart"
            assert note["i18n"] == {"id": "trust_turned_off_in_chats", "params": {"count": 150}}
            assert note["body"] == chat_trust_restart.chats_note_body("trust", 150)
            # The note opens a chat whose row carries the button.
            assert note["slot"] in keys
            for key in keys:
                [row] = [
                    m
                    for m in after.get_slot(key).messages
                    if m.get("meta", {}).get("kind") == chat_trust_restart.ROW_KIND
                ]
                assert row["meta"]["approval_mode"] == "trust"
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_the_session_list_is_complete_before_the_report_ends(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import state as dashboard_state

        release = asyncio.Event()
        real_load = dashboard_state.load_window_off_loop

        async def _slow_window(slot):
            await release.wait()
            await real_load(slot)

        monkeypatch.setattr(dashboard_state, "load_window_off_loop", _slow_window)
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 150, deny=True)
        try:
            # The boot finishes and the list is labelled complete while every
            # chat's report row is still held on its window read.
            await await_until(boot, what="dashboard restore")
            assert after.startup_tabs_rebuilt.is_set()
            report = chat_trust_restart.report_task(after)
            assert report is not None and not report.done()
            assert all(
                m.get("meta", {}).get("kind") != chat_trust_restart.ROW_KIND
                for key in keys
                for m in after.get_slot(key).messages
            )
        finally:
            release.set()
            report = chat_trust_restart.report_task(after)
            if report is not None:
                await await_until(report, what="restart report")
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_chat_that_gets_its_mode_back_meanwhile_is_not_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import state as dashboard_state

        release = asyncio.Event()
        real_load = dashboard_state.load_window_off_loop

        async def _slow_window(slot):
            await release.wait()
            await real_load(slot)

        monkeypatch.setattr(dashboard_state, "load_window_off_loop", _slow_window)
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 3, deny=True)
        await await_until(boot, what="dashboard restore")
        report = chat_trust_restart.report_task(after)
        assert report is not None
        try:
            # The owner turns Trust back on in one chat before its row lands.
            after.get_slot(keys[0])._trust = True
            release.set()
            await await_until(report, what="restart report")
            rows = {
                key: [
                    m
                    for m in after.get_slot(key).messages
                    if m.get("meta", {}).get("kind") == chat_trust_restart.ROW_KIND
                ]
                for key in keys
            }
            assert rows[keys[0]] == []
            assert all(len(rows[key]) == 1 for key in keys[1:])
            [note] = _restart_notes(after)
            assert note["i18n"] == {"id": "trust_turned_off_in_chats", "params": {"count": 2}}
            assert note["slot"] in keys[1:]
        finally:
            release.set()
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_chat_that_gets_its_mode_back_after_its_row_is_not_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import state as dashboard_state

        real_load = dashboard_state.load_window_off_loop
        loaded: list = []

        async def _window_then_retrust_first(slot):
            # While a later chat's window loads, the owner turns Trust back on in
            # the first chat, whose row has already landed.
            if loaded:
                loaded[0]._trust = True
            loaded.append(slot)
            await real_load(slot)

        monkeypatch.setattr(dashboard_state, "load_window_off_loop", _window_then_retrust_first)
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 3, deny=True)
        try:
            await await_until(boot, what="dashboard restore")
            report = chat_trust_restart.report_task(after)
            assert report is not None
            await await_until(report, what="restart report")
            assert len(loaded) == 3
            [note] = _restart_notes(after)
            assert note["i18n"] == {"id": "trust_turned_off_in_chats", "params": {"count": 2}}
            assert note["slot"] != loaded[0].key
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("crashed", [True, False])
    async def test_a_crash_before_any_rewrite_keeps_the_other_chats_modes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crashed: bool
    ) -> None:
        """No point between the restore and the report's end leaves the record without
        a chat that kept its mode: nothing there unlinks it, only renames replace it,
        whether or not the scheduled rewrites get to run."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.setattr(token_secret, "_SECRET", None)
        monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
        kept, lost, closed = "chat-1-kept", "chat-2-lost", "chat-3-closed"
        seed = _make_state(tmp_path / "sessions")
        for key in (kept, lost, closed):
            seed.conversation_log.append(_history_key_for(key), "user", "Keep going.")
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": [kept, lost, closed], "ts": 0.0}), encoding="utf-8"
        )
        _new_process()
        before = _make_state(tmp_path / "sessions")
        await await_until(
            asyncio.ensure_future(srv._restore_dashboard_sessions(before, _cfg())),
            what="dashboard restore",
        )
        before.get_slot(kept)._trust_reads = True
        before.get_slot(lost)._trust = True
        before.get_slot(closed)._trust = True
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        # The next boot: Read is still permitted, Trust is not, and one chat is closed.
        monkeypatch.setattr(
            "kiro_crew.approval_mode_policy.session_mode_permitted",
            lambda mode: mode != "trust",
        )
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": [kept, lost], "ts": 0.0}), encoding="utf-8"
        )
        _new_process()
        removed: list[str] = []
        real_remove = kept_grants.remove_record

        def _remove(name, *args, **kwargs):
            removed.append(name)
            return real_remove(name, *args, **kwargs)

        monkeypatch.setattr(kept_grants, "remove_record", _remove)
        if crashed:
            # The crash: no scheduled rewrite ever runs after the restore.
            monkeypatch.setattr(chat_trust_restart, "_launch_prompt_write", lambda target: None)
        after = _make_state(tmp_path / "sessions")
        await await_until(
            asyncio.ensure_future(srv._restore_dashboard_sessions(after, _cfg())),
            what="dashboard restore",
        )
        report = chat_trust_restart.report_task(after)
        assert report is not None
        try:
            # A mode change before the report's first write takes nothing live away.
            chat_trust_restart.note_trust_changed()
            assert kept_grants.CHATS_RECORD not in removed
            await await_until(report, what="restart report")
            assert after.get_slot(kept)._trust_reads is True
            assert kept_grants.CHATS_RECORD not in removed
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
            assert body is not None
            assert any(c["key"] == kept and c["keep"] for c in body["chats"])
            # The reported chat is gone from it, so the next boot does not report it again.
            assert not any(c["key"] == lost for c in body["chats"])
            # A later change that turns no mode off (here: any setter firing) does
            # not count the report-only entry that left the record as one turned off.
            chat_trust_restart.note_trust_changed()
            assert kept_grants.CHATS_RECORD not in removed
            assert kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") is not None
        finally:
            await _settle(after)

    @staticmethod
    async def _restarted_mid_report(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, permit_again: bool, pick_all: bool
    ):
        """One chat lost Trust; a restart lands while its report waits on the window."""
        from kiro_crew.dashboard import state as dashboard_state

        release = asyncio.Event()
        real_load = dashboard_state.load_window_off_loop

        async def _slow_window(slot):
            await release.wait()
            await real_load(slot)

        monkeypatch.setattr(dashboard_state, "load_window_off_loop", _slow_window)
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 1, deny=True)
        await await_until(boot, what="dashboard restore")
        report = chat_trust_restart.report_task(after)
        assert report is not None
        if pick_all:
            # The owner picks a mode on All chats while the report still waits.
            chat_trust_restart.note_mode_pick(after, None)
        # The stop cancels the report, then the restart's save runs.
        report.cancel()
        await asyncio.gather(report, return_exceptions=True)
        release.set()
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, after)
        monkeypatch.setattr(dashboard_state, "load_window_off_loop", real_load)
        if permit_again:
            monkeypatch.setattr(
                "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: True
            )
        _new_process()
        again = _make_state(tmp_path / "sessions")
        await await_until(
            asyncio.ensure_future(srv._restore_dashboard_sessions(again, _cfg())),
            what="dashboard restore",
        )
        return again, keys[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("permit_again", [False, True])
    async def test_a_restart_during_the_report_leaves_the_next_boot_to_report_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, permit_again: bool
    ) -> None:
        again, key = await self._restarted_mid_report(
            tmp_path, monkeypatch, permit_again=permit_again, pick_all=False
        )
        second = chat_trust_restart.report_task(again)
        assert second is not None
        try:
            await await_until(second, what="restart report")
            # Reported, never restored: the boot before had already refused it.
            assert again.get_slot(key)._trust is not True
            rows = [
                m
                for m in again.get_slot(key).messages
                if m.get("meta", {}).get("kind") == chat_trust_restart.ROW_KIND
            ]
            assert len(rows) == 1
            assert len(_restart_notes(again)) == 1
        finally:
            await _settle(again)

    @pytest.mark.asyncio
    async def test_a_pick_during_the_report_drops_the_chat_from_the_next_boot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        again, key = await self._restarted_mid_report(
            tmp_path, monkeypatch, permit_again=True, pick_all=True
        )
        try:
            assert chat_trust_restart.report_task(again) is None
            assert again.get_slot(key)._trust is not True
        finally:
            await _settle(again)

    @pytest.mark.asyncio
    async def test_a_restart_after_the_report_reports_nothing_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        after, keys, boot = await _many_chats_rebooted(tmp_path, monkeypatch, 1, deny=True)
        await await_until(boot, what="dashboard restore")
        report = chat_trust_restart.report_task(after)
        assert report is not None
        await await_until(report, what="restart report")
        await _settle(after)
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, after)
        _new_process()
        again = _make_state(tmp_path / "sessions")
        await await_until(
            asyncio.ensure_future(srv._restore_dashboard_sessions(again, _cfg())),
            what="dashboard restore",
        )
        try:
            # The note and row of the boot before load back; nothing new is written.
            assert chat_trust_restart.report_task(again) is None
            assert len(_restart_notes(again)) == 1
            rows = [
                m
                for m in again.get_slot(keys[0]).messages
                if m.get("meta", {}).get("kind") == chat_trust_restart.ROW_KIND
            ]
            assert len(rows) == 1
        finally:
            await _settle(again)


def _wake_follows(slot, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Whether a job's wake turn in *slot* takes the chat's Trust under the Shared Crew
    preview, the one place its wake mark decides that."""
    from kiro_crew.dashboard import background_tasks

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    wake = SimpleNamespace(_kas_wake=True)
    return background_tasks.wake_takes_no_grant(wake, slot) is False


async def _clean_trusted(home: Path):
    """A booted owner chat on Trust in which nobody else wrote since it opened."""
    before = await _booted_with_mode(home, "trust")
    before.get_slot(KEY)._wake_foreign_wrote = False
    return before


class TestAKeptTrustKeepsItsCleanWakeMark:
    @pytest.mark.asyncio
    async def test_a_restart_keeps_the_owners_trust_on_its_job_wakes(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _clean_trusted(home)
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        envelope = json.loads(_record(home).read_text(encoding="utf-8"))
        assert envelope["body"]["chats"][0]["wake_clean"] is True

        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is True and slot._others_wrote is True
            assert slot._wake_foreign_wrote is False
            assert _wake_follows(slot, monkeypatch) is True
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_a_user_stop_ends_the_clean_mark_with_the_trust(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _clean_trusted(home)
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        # Ctrl+C on the gateway is a stop the user chose.
        assert kept_grants.mark_user_stop("ctrl_c")

        after = await _boot(home)
        slot = after.get_slot(KEY)
        assert slot._trust is False and slot._wake_foreign_wrote is True
        assert _wake_follows(slot, monkeypatch) is False

    @pytest.mark.asyncio
    async def test_a_forged_session_file_mark_without_a_kept_record_still_asks(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _clean_trusted(home)
        before.get_slot(KEY)._trust = False
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        assert not _record(home).exists()
        await asyncio.to_thread(
            before.conversation_log.update_metadata,
            _history_key_for(KEY),
            {"_wake_foreign_wrote": False, "wake_foreign_wrote": False, "wake_clean": True},
        )

        after = await _boot(home)
        slot = after.get_slot(KEY)
        slot._trust = True
        assert slot._wake_foreign_wrote is True
        assert _wake_follows(slot, monkeypatch) is False

    @pytest.mark.asyncio
    async def test_a_tampered_clean_mark_keeps_nothing(self, home: Path) -> None:
        before = await _booted_with_mode(home, "trust")
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
        envelope = json.loads(_record(home).read_text(encoding="utf-8"))
        assert envelope["body"]["chats"][0]["wake_clean"] is False
        envelope["body"]["chats"][0]["wake_clean"] = True
        _record(home).write_text(json.dumps(envelope), encoding="utf-8")

        after = await _boot(home)
        slot = after.get_slot(KEY)
        assert slot._trust is False and slot._wake_foreign_wrote is True

    @pytest.mark.asyncio
    async def test_a_crash_after_a_flush_keeps_the_clean_mark_too(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = await _clean_trusted(home)
        # No shutdown save: the process dies after a flush tick.
        before._flush_dirty_slots()

        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is True and slot._wake_foreign_wrote is False
            assert _wake_follows(slot, monkeypatch) is True
        finally:
            await _settle(after)

    @pytest.mark.asyncio
    async def test_someone_elses_write_before_the_save_keeps_it_marked(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.deny_override import mark_wake_foreign

        before = await _clean_trusted(home)
        mark_wake_foreign(before.get_slot(KEY))
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)

        after = await _boot(home)
        try:
            slot = after.get_slot(KEY)
            assert slot._trust is True and slot._wake_foreign_wrote is True
            assert _wake_follows(slot, monkeypatch) is False
        finally:
            await _settle(after)


def test_a_write_since_the_boot_read_keeps_the_chat_marked() -> None:
    from kiro_crew.dashboard.deny_override import mark_wake_foreign

    entry = chat_trust_restart.HeldMode(KEY, "trust", "s", True, wake_clean=True)
    restored = SimpleNamespace(key=KEY, _wake_foreign_wrote=True, _wake_mark_restored=True)
    chat_trust_restart._restore_wake_mark(restored, entry)
    assert restored._wake_foreign_wrote is False
    written = SimpleNamespace(key=KEY, _wake_foreign_wrote=True, _wake_mark_restored=True)
    # A third chat's send between the open-tab restore and the kept-mode restore.
    mark_wake_foreign(written)
    chat_trust_restart._restore_wake_mark(written, entry)
    assert written._wake_foreign_wrote is True


def _entry(chat: dict) -> chat_trust_restart.HeldMode:
    base = {"key": KEY, "mode": "trust", "session": f"dashboard:{KEY}", "keep": True}
    (entry,) = chat_trust_restart._parse_chats([{**base, **chat}], signed=True)
    return entry


def test_a_record_from_before_wake_marks_were_kept_restores_the_owners_chat_clean() -> None:
    # A record an older release wrote has no ``wake_clean`` key at all.
    assert _entry({}).wake_clean is True
    assert _entry({"wake_clean": False}).wake_clean is False
    assert _entry({"keep": False}).wake_clean is False
    # Others write in a Bot's chat, so its entry with no key stays marked.
    assert _entry({"session": "dashboard:member-alice"}).wake_clean is False
    restored = SimpleNamespace(key=KEY, _wake_foreign_wrote=True, _wake_mark_restored=True)
    chat_trust_restart._restore_wake_mark(restored, _entry({}))
    assert restored._wake_foreign_wrote is False


def test_a_wake_mark_never_waits_on_the_record_writer(monkeypatch) -> None:
    from kiro_crew.dashboard.deny_override import mark_wake_foreign

    drops: list[object] = []
    monkeypatch.setattr(chat_trust_restart, "_drop_record_if_narrowed", drops.append)
    scheduled: list[object] = []
    loop = SimpleNamespace(call_soon_threadsafe=lambda fn, target: scheduled.append(target))
    target = SimpleNamespace(loop=loop)
    monkeypatch.setattr(chat_trust_restart, "_prompt_target", target)
    slot = SimpleNamespace(_wake_foreign_wrote=False)
    mark_wake_foreign(slot)
    assert slot._wake_foreign_wrote is True
    # Only scheduled, off the loop: the commit lock a write holds is never taken here.
    assert scheduled == [target] and drops == []

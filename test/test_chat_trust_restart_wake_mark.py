"""A chat's clean job-wake mark is kept across a restart, with or without a kept mode.

A restored chat comes back marked as one someone else wrote in (``metadata_codec``),
so its job wakes take neither its Trust nor a gateway YOLO
(``background_tasks.wake_follows_chat_mode``). The signed kept-grant record clears
the mark again for a chat that was clean before the exit: one on a kept mode, and
also one that holds no mode (it runs on the gateway's grant) and a worker whose
posture its creator handed it. A chat someone else wrote in still comes back marked,
and an entry that is not kept gets no mode back.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from test_chat_trust_restart_notice import home  # noqa: F401 -- the shared fixture
from test_chat_trust_restart_notice import (
    KEY,
    _arm_startup_grant,
    _boot,
    _notes_for,
    _record,
    _settle,
    _turned_off_rows,
    _wake_follows,
)

from kiro_crew import kept_grants, members
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, token_secret
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.deny_override import mark_wake_foreign

OTHER = "chat-3-other"
WORKER = "chat-2-worker"


def _two_chats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str) -> Path:
    """A data home holding two open chats with transcripts, and its own signing key."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    seed = _make_state(tmp_path / "sessions")
    for key in (KEY, second):
        seed.conversation_log.append(_history_key_for(key), "user", "Keep going.")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY, second], "ts": 0.0}), encoding="utf-8"
    )
    return tmp_path


def _entries(data: Path) -> dict[str, dict]:
    assert _record(data).exists(), "no chat was recorded"
    envelope = json.loads(_record(data).read_text(encoding="utf-8"))
    return {chat["key"]: chat for chat in envelope["body"]["chats"]}


@pytest.mark.asyncio
async def test_a_chat_with_no_mode_keeps_its_clean_mark_and_a_marked_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _two_chats(tmp_path, monkeypatch, OTHER)
    before = await _boot(data)
    # Neither holds a mode: both run on the gateway's grant. Nobody but the owner
    # wrote in the first since it opened; someone else wrote in the second.
    before.get_slot(KEY)._wake_foreign_wrote = False
    assert before.get_slot(OTHER)._wake_foreign_wrote is True
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    entries = _entries(data)
    assert entries[KEY]["mode"] == "" and entries[KEY]["wake_clean"] is True
    assert entries[KEY]["keep"] is False
    assert OTHER not in entries

    _arm_startup_grant(before, "declared")
    after = await _boot(data)
    try:
        clean, marked = after.get_slot(KEY), after.get_slot(OTHER)
        assert clean._wake_foreign_wrote is False
        assert _wake_follows(clean, monkeypatch) is True
        assert marked._wake_foreign_wrote is True
        assert _wake_follows(marked, monkeypatch) is False
        # The mark alone came back: no mode, no row, no note.
        assert clean._trust is False and clean._trust_reads is False
        assert _turned_off_rows(after) == [] and _notes_for(after) == []
    finally:
        await _settle(after)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "trust"])
async def test_an_inherited_worker_keeps_its_clean_mark_but_not_its_own_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    data = _two_chats(tmp_path, monkeypatch, WORKER)
    before = await _boot(data)
    lead, worker = before.get_slot(KEY), before.get_slot(WORKER)
    # A worker created before this boot, whose creator handed it its posture.
    worker._created_by = KEY
    worker._posture_inherited = True
    for slot in (lead, worker):
        slot._wake_foreign_wrote = False
        slot._trust = mode == "trust"
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    assert _entries(data)[WORKER]["keep"] is False
    assert _entries(data)[WORKER]["wake_clean"] is True

    after = await _boot(data)
    try:
        lead, worker = after.get_slot(KEY), after.get_slot(WORKER)
        assert lead._wake_foreign_wrote is False and worker._wake_foreign_wrote is False
        assert _wake_follows(lead, monkeypatch) is True
        assert _wake_follows(worker, monkeypatch) is True
        assert lead._trust is (mode == "trust")
        # Its own entry is not kept, so it gives no mode back.
        assert worker._trust is False
    finally:
        await _settle(after)


async def _restored_with(data: Path, entry_for, before=None):
    """A boot that restores the one recorded entry ``entry_for(slot)`` builds for KEY."""
    state = await _boot(data)
    slot = state.get_slot(KEY)
    assert slot._wake_foreign_wrote is True and slot._wake_mark_restored is True
    if before is not None:
        before(slot)
    await chat_trust_restart.restore_or_report(state, (entry_for(slot),))
    report = chat_trust_restart.report_task(state)
    if report is not None:
        await report
    await _settle(state)
    return state, slot


def _clean_mark(slot) -> chat_trust_restart.HeldMode:
    """An entry for *slot*'s session with no mode and a clean mark."""
    session = chat_trust_restart._session_of(slot)
    return chat_trust_restart.HeldMode(KEY, "", session, wake_clean=True)


@pytest.mark.asyncio
async def test_an_entry_with_no_kept_mode_clears_the_mark_only_for_its_own_session(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def elsewhere(slot) -> chat_trust_restart.HeldMode:
        # The chat now addresses another session than the one recorded.
        return chat_trust_restart.HeldMode(KEY, "", "another-session", wake_clean=True)

    _, slot = await _restored_with(home, elsewhere)
    assert slot._wake_foreign_wrote is True
    # Someone else wrote in it between the open-tab restore and this one.
    _, slot = await _restored_with(home, _clean_mark, before=mark_wake_foreign)
    assert slot._wake_foreign_wrote is True
    state, slot = await _restored_with(home, _clean_mark)
    assert slot._wake_foreign_wrote is False
    assert _wake_follows(slot, monkeypatch) is True
    assert _turned_off_rows(state) == [] and _notes_for(state) == []


@pytest.mark.asyncio
async def test_a_mode_that_is_not_kept_gives_back_the_clean_mark_and_no_mode(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def inherited_trust(slot):
        session = chat_trust_restart._session_of(slot)
        return chat_trust_restart.HeldMode(KEY, "trust", session, False, wake_clean=True)

    state, slot = await _restored_with(home, inherited_trust)
    assert slot._wake_foreign_wrote is False and slot._trust is False
    assert _wake_follows(slot, monkeypatch) is True
    # Nothing grants it Trust again, so it is told the restart turned Trust off.
    assert len(_turned_off_rows(state)) == 1


@pytest.mark.asyncio
async def test_a_bots_chat_gets_its_clean_mark_back_and_its_wakes_still_ask(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def to_bot(slot) -> None:
        slot.mode = members.DM_SLOT_MODE

    _, slot = await _restored_with(home, _clean_mark, before=to_bot)
    assert slot._wake_foreign_wrote is False
    assert _wake_follows(slot, monkeypatch) is False


def test_a_signed_entry_with_no_mode_carries_only_its_clean_mark() -> None:
    def parse(chat: dict, *, signed: bool = True):
        return chat_trust_restart._parse_chats([chat], signed=signed, versioned=True)

    [entry] = parse({"key": KEY, "mode": "", "session": "s", "keep": True, "wake_clean": True})
    # Nothing to keep: no mode comes back, only the mark.
    assert entry == chat_trust_restart.HeldMode(KEY, "", "s", False, wake_clean=True)
    [entry] = parse({"key": KEY, "mode": "trust", "session": "s", "wake_clean": True})
    assert entry == chat_trust_restart.HeldMode(KEY, "trust", "s", False, wake_clean=True)
    # An entry with no mode is only there for a clean mark on a named session.
    assert parse({"key": KEY, "mode": "", "session": "s", "wake_clean": False}) == ()
    assert parse({"key": KEY, "mode": "", "session": "", "wake_clean": True}) == ()
    # An unsigned legacy record keeps no mark.
    assert parse({"key": KEY, "mode": "", "session": "s", "wake_clean": True}, signed=False) == ()


@pytest.mark.asyncio
async def test_an_older_records_report_only_row_restores_no_clean_mark(
    home: Path,  # noqa: F811
) -> None:
    before = await _boot(home)
    session = chat_trust_restart._session_of(before.get_slot(KEY))
    await _settle(before)
    # A pending lost-mode report as an older release saved it: no body version, and
    # the clean mark of the kept entry it replaced left on a row that is not kept.
    row = {"key": KEY, "mode": "trust", "session": session, "keep": False}
    body = {"chats": [{**row, "owner_set": False, "own_pick": False, "wake_clean": True}]}
    written = kept_grants.commit_then_publish(
        kept_grants.CHATS_RECORD, "chats", lambda: body, lock=threading.Lock(), still=lambda: True
    )
    assert written is True

    after = await _boot(home)
    try:
        assert after.get_slot(KEY)._wake_foreign_wrote is True
    finally:
        await _settle(after)


def test_the_record_stays_inside_its_read_bound_and_keeps_every_mode() -> None:
    long = "x" * 230
    marks = frozenset(
        chat_trust_restart.HeldMode(f"chat-{i}-{long}", "", f"s-{i}-{long}", wake_clean=True)
        for i in range(500)
    )
    trusted = chat_trust_restart.HeldMode(KEY, "trust", "s", True, wake_clean=True)
    body = chat_trust_restart._chats_body(chat_trust_restart._fit(marks | {trusted}))
    text = kept_grants._envelope_text(b"k" * 32, "chats", body)
    # Past the bound the boot would reject the record and every mode in it.
    assert len(text.encode("utf-8")) <= kept_grants._MAX_RECORD_BYTES
    assert [c["mode"] for c in body["chats"] if c["key"] == KEY] == ["trust"]
    assert 0 < len(body["chats"]) < 501


async def _trust_beside_a_mark_that_does_not_fit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A booted Trust chat beside a clean chat with no mode, with room for Trust alone."""
    data = _two_chats(tmp_path, monkeypatch, OTHER)
    before = await _boot(data)
    before.get_slot(KEY)._trust = True
    before.get_slot(OTHER)._wake_foreign_wrote = False
    trusted = chat_trust_restart._held_now(before)
    room = sum(len(json.dumps(chat_trust_restart._row(h))) + 2 for h in trusted if h.mode)
    monkeypatch.setattr(kept_grants, "_MAX_RECORD_BYTES", chat_trust_restart._ENVELOPE_ROOM + room)
    return data, before


@pytest.mark.asyncio
async def test_a_saved_record_logs_once_how_many_clean_marks_it_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data, before = await _trust_beside_a_mark_that_does_not_fit(tmp_path, monkeypatch)
    caplog.set_level("WARNING", logger=chat_trust_restart.__name__)
    before._flush_dirty_slots()
    # Unchanged since: no second write, so no second line.
    before._flush_dirty_slots()
    lines = [r.getMessage() for r in caplog.records if "clean wake marks" in r.getMessage()]
    assert lines == ["Kept chats record: left out 1 clean wake marks to stay inside its size bound"]
    await _settle(before)


@pytest.mark.asyncio
async def test_a_write_to_a_mark_left_out_of_the_record_keeps_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, before = await _trust_beside_a_mark_that_does_not_fit(tmp_path, monkeypatch)
    left_out = before.get_slot(OTHER)
    before._flush_dirty_slots()
    assert OTHER not in _entries(data) and _entries(data)[KEY]["mode"] == "trust"
    # Someone else writes in the chat the record never held clean: nothing to revoke.
    mark_wake_foreign(left_out)
    assert _record(data).exists()
    await _settle(before)


@pytest.mark.asyncio
async def test_a_user_stop_ends_a_clean_mark_and_reports_no_mode_turned_off(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    before = await _boot(home)
    before.get_slot(KEY)._wake_foreign_wrote = False
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, before)
    assert _entries(home)[KEY]["wake_clean"] is True
    audits: list[tuple[str, str, str]] = []
    monkeypatch.setattr(chat_trust_restart, "_audit", lambda *a: audits.append(a))
    # Ctrl+C on the gateway is a stop the user chose.
    assert kept_grants.mark_user_stop("ctrl_c")

    after = await _boot(home)
    assert after.get_slot(KEY)._wake_foreign_wrote is True
    assert [a for a in audits if KEY in a[2]] == []


@pytest.mark.asyncio
async def test_someone_elses_write_removes_the_clean_mark_before_it_returns(
    home: Path,  # noqa: F811
) -> None:
    before = await _boot(home)
    slot = before.get_slot(KEY)
    slot._wake_foreign_wrote = False
    before._flush_dirty_slots()
    assert _entries(home)[KEY]["wake_clean"] is True
    # A peer chat's send. Nothing yields before the check: a crash here, before the
    # scheduled rewrite, must not find a record that clears the mark again.
    mark_wake_foreign(slot)
    assert not _record(home).exists()

    after = await _boot(home)
    assert after.get_slot(KEY)._wake_foreign_wrote is True


@pytest.mark.asyncio
async def test_a_write_before_the_kept_mark_is_applied_removes_it(
    home: Path,  # noqa: F811
) -> None:
    before = await _boot(home)
    before.get_slot(KEY)._wake_foreign_wrote = False
    before._flush_dirty_slots()
    state = await _boot(home)
    slot = state.get_slot(KEY)
    assert _entries(home)[KEY]["wake_clean"] is True
    # Restored and still waiting on its kept clean mark, as in the boot window.
    slot._wake_foreign_wrote = slot._wake_mark_restored = True
    # A cron's or a peer chat's turn starts in it before the restore applies the mark.
    mark_wake_foreign(slot)
    assert not _record(home).exists()


@pytest.mark.asyncio
async def test_a_steer_waits_while_the_record_still_holds_the_chat_clean(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_delivery

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    state._flush_dirty_slots()
    assert _entries(home)[KEY]["wake_clean"] is True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    try:
        with monkeypatch.context() as m:
            # The kept-grants folder takes neither the unlink nor the rewrite.
            m.setattr(kept_grants, "remove_record", lambda *a, **k: False)
            m.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
            outcome = await chat_delivery.steer_into_running_turn(state, slot, "rebase first")
            # The caller queues it; the record would clear the mark at the next boot.
            assert outcome == chat_delivery.STEER_UNAVAILABLE
            client.steer.assert_not_awaited()
            assert _entries(home)[KEY]["wake_clean"] is True
        # Once the record can go, the same text goes in.
        await chat_delivery.steer_into_running_turn(state, slot, "rebase first")
        client.steer.assert_awaited_once()
        assert not _record(home).exists()
    finally:
        await _settle(state)


@pytest.mark.asyncio
async def test_a_steer_waits_until_the_records_removal_is_on_disk(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_delivery

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    state._flush_dirty_slots()
    assert _entries(home)[KEY]["wake_clean"] is True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    real_sync = kept_grants._sync_dir

    def refused(directory: Path, *, best_effort: bool = True) -> None:
        if not best_effort:
            raise OSError("the disk did not confirm the sync")
        real_sync(directory, best_effort=best_effort)

    try:
        with monkeypatch.context() as m:
            # The unlink lands, but the disk confirms neither it nor a rewrite: a power
            # loss could bring the record, and the chat's clean mark, back.
            m.setattr(kept_grants, "_sync_dir", refused)
            for _ in range(2):  # sending it again waits too
                outcome = await chat_delivery.steer_into_running_turn(state, slot, "rebase first")
                assert outcome == chat_delivery.STEER_UNAVAILABLE
            client.steer.assert_not_awaited()
        # Once the directory sync lands, the same text goes in.
        await chat_delivery.steer_into_running_turn(state, slot, "rebase first")
        client.steer.assert_awaited_once()
    finally:
        await _settle(state)


@pytest.mark.asyncio
async def test_a_steer_is_not_sent_into_a_turn_that_started_during_the_records_sync(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_delivery

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    state._flush_dirty_slots()
    assert _entries(home)[KEY]["wake_clean"] is True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    aimed_at = slot.task
    next_turn = asyncio.get_running_loop().create_future()

    async def turn_ends_and_the_next_starts() -> bool:
        # The steer was aimed at the running turn; the next queued one replaces it while
        # the directory sync runs, and that turn has no audience fence of this steer's.
        slot.task = next_turn
        return True

    try:
        monkeypatch.setattr(kept_grants, "settle", turn_ends_and_the_next_starts)
        outcome = await chat_delivery.steer_into_running_turn(
            state, slot, "rebase first", channel_origin=True
        )
        # The caller's queue path admits it to the new turn instead.
        assert outcome == chat_delivery.STEER_UNAVAILABLE
        client.steer.assert_not_awaited()
        assert "rebase first" not in slot._pending_steers
        assert "rebase first" not in slot._steer_delivery_ids
    finally:
        slot.task = aimed_at
        next_turn.cancel()
        await _settle(state)


@pytest.mark.asyncio
async def test_a_workflow_run_of_unknown_origin_waits_while_the_record_holds_its_chat_clean(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import kas_workflow_triggers
    from kiro_crew.kas_workflows import router as router_mod

    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    state._flush_dirty_slots()
    assert _entries(home)[KEY]["wake_clean"] is True
    kas_workflow_triggers.install_kas_workflow_triggers(state)
    try:
        # The router asks this before it drives a run read back from Kiro Agent.
        drive_ok = getattr(router_mod._HOOKS, "drive_ok", None)
        assert drive_ok is not None
        with monkeypatch.context() as m:
            m.setattr(kept_grants, "remove_record", lambda *a, **k: False)
            m.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
            # Its end would reach the chat with no turn of the gateway's to hold.
            assert await drive_ok(KEY) is False
            assert slot._wake_foreign_wrote is True
        assert await drive_ok(KEY) is True
        assert not _record(home).exists()
    finally:
        kas_workflow_triggers.uninstall_kas_workflow_triggers()
        await _settle(state)


@pytest.mark.asyncio
async def test_a_turn_from_someone_else_does_not_run_while_the_record_holds_the_chat_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(kept_grants, "remove_record", lambda *a, **k: False)
    seen: dict = {}

    def setup(ctx) -> None:
        entry = chat_trust_restart.HeldMode(ctx.slot.key, "", "", wake_clean=True)
        writer = chat_trust_restart._Writer(written=frozenset({entry}), pending=frozenset())
        setattr(ctx.state, chat_trust_restart._WRITER_ATTR, writer)
        seen["slot"] = ctx.slot

    # A peer chat's send, a cron's or an app's: the record would clear its mark.
    record = await run_turn(
        TurnScript(
            message="go",
            user_row=False,
            run_kwargs={"_sound_automation": True},
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            setup=setup,
        )
    )
    assert record.calls("stream") == []
    errors = [m for m in seen["slot"].messages if m.get("role") == "error"]
    assert [m["content"] for m in errors] == [chat_trust_restart.FOREIGN_WRITE_SAVE_FAILED_ROW]
    # The dashboard shows it in the reader's language from its notice token.
    assert (errors[0].get("meta") or {}).get("notice") == "foreign_write_save_failed"


@pytest.mark.asyncio
async def test_a_saved_pick_records_the_wake_mark_the_chat_holds_now(
    home: Path,  # noqa: F811
) -> None:
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    slot._wake_mark_restored = False
    writer = getattr(state, "_chat_trust_record")
    saved = chat_trust_restart.HeldMode(
        KEY, "trust", chat_trust_restart._session_of(slot), True, wake_clean=True
    )
    with writer.commit:
        writer.proposed[KEY] = saved
    try:
        # Someone else writes in it while the pick is still saved, not yet applied.
        mark_wake_foreign(slot)
        with writer.commit:
            held = chat_trust_restart._held_or_pending(state, writer)
        assert [(h.key, h.mode, h.wake_clean) for h in held] == [(KEY, "trust", False)]
    finally:
        with writer.commit:
            writer.proposed.pop(KEY, None)
        await _settle(state)


@pytest.mark.asyncio
async def test_a_chat_that_lost_its_mode_is_held_for_its_report_without_a_clean_mark(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    state = await _boot(home)
    slot = state.get_slot(KEY)
    entry = chat_trust_restart.HeldMode(
        KEY, "trust", chat_trust_restart._session_of(slot), True, wake_clean=True
    )
    monkeypatch.setattr(
        "kiro_crew.approval_mode_policy.session_mode_permitted", lambda mode: mode == "normal"
    )
    await chat_trust_restart.restore_or_report(state, (entry,))
    try:
        assert slot._trust is False and slot._wake_foreign_wrote is True
        # Report-only until its report is done: a write meanwhile must not save a
        # clean mark for a chat this boot left marked.
        pending = getattr(state, "_chat_trust_record").pending
        assert [p.key for p in pending] == [KEY]
        assert all(p.wake_clean is False and p.keep is False for p in pending)
    finally:
        report = chat_trust_restart.report_task(state)
        if report is not None:
            await report
        await _settle(state)


@pytest.mark.asyncio
async def test_a_clean_chat_owed_a_report_is_recorded_with_the_mode_it_lost(
    home: Path,  # noqa: F811
) -> None:
    state = await _boot(home)
    slot = state.get_slot(KEY)
    entry = chat_trust_restart.HeldMode(
        KEY, "trust", chat_trust_restart._session_of(slot), False, wake_clean=True
    )
    await chat_trust_restart.restore_or_report(state, (entry,))
    try:
        assert slot._trust is False and slot._wake_foreign_wrote is False
        # Its clean mark alone must not replace the entry that reports the lost
        # Trust, so a restart before the report ends still reports it.
        writer = getattr(state, "_chat_trust_record")
        with writer.commit:
            held = chat_trust_restart._held_or_pending(state, writer)
        # The report-only entry carries the chat's live clean mark, not a stale one.
        assert [(h.key, h.mode, h.wake_clean) for h in held] == [(KEY, "trust", True)]
    finally:
        report = chat_trust_restart.report_task(state)
        if report is not None:
            await report
        await _settle(state)

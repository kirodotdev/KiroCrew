from __future__ import annotations

import asyncio
import json

import pytest
from test_chat_title_bulk import _NOTICE, _slot, _state

from kiro_crew.dashboard import chat_title, chat_title_bulk, create_rate_limit
from kiro_crew.dashboard.chat_title_bulk import plan_bulk_titles, run_bulk_titles
from kiro_crew.dashboard.transcript_binding import TranscriptBinding
from kiro_crew.history import ConversationLog
from kiro_crew.members import DM_SLOT_MODE
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _fresh_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


class TestRealSave:
    def _setup(self, tmp_path, monkeypatch, *keys: str):
        log = ConversationLog(base_dir=tmp_path)
        log.append("dashboard:t", "user", "seed")
        monkeypatch.setattr(chat_title, "slot_history_key", lambda _slot: "dashboard:t")
        writes: list[dict] = []
        real_update = log.update_metadata_if

        def counted(key, fields, *args, **kwargs):
            writes.append(dict(fields))
            return real_update(key, fields, *args, **kwargs)

        log.update_metadata_if = counted
        binding = TranscriptBinding()
        slots = []
        for key in keys:
            slot = _slot(key)
            slot.title = f"Old {key}"
            slot._titled = True
            slot._binding = binding
            slots.append(slot)
        state = _state(*slots)
        state.conversation_log = log
        pushed: list[tuple[str, str]] = []
        state.push_slot_title = lambda key, title, **kw: pushed.append((key, title))
        generated: list[str] = []

        async def generate(state, slot):
            generated.append(slot.key)
            return "New title"

        monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate)
        return log, state, slots, writes, pushed, generated

    @pytest.mark.asyncio
    async def test_the_notice_is_cleared_in_the_title_write(self, tmp_path, monkeypatch):
        log, state, (slot,), writes, _pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:t", {"session_title_notice": dict(_NOTICE)}
        )
        slot.session_title_notice = dict(_NOTICE)
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert len(writes) == 1
        assert writes[0]["title"] == "New title"
        assert writes[0]["session_title_notice"] is None
        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["session_title_notice"]) == ("New title", None)
        assert slot.session_title_notice is None
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_a_title_renamed_on_disk_by_a_closed_tab_is_kept(self, tmp_path, monkeypatch):
        log, state, (slot,), writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:t", {"title": "Hand name", "title_origin": "user"}
        )
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("Hand name", "user")
        assert slot.title == "Old a"
        assert slot._dirty is False
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_disk_rename_is_replaced_when_renamed_are_included(self, tmp_path, monkeypatch):
        log, state, (slot,), _writes, _pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:t", {"title": "Hand name", "title_origin": "user"}
        )
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("New title", "auto")
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_tabs_on_one_transcript_get_one_title(self, tmp_path, monkeypatch):
        _log, state, slots, writes, pushed, generated = self._setup(tmp_path, monkeypatch, "a", "b")
        plan = plan_bulk_titles(state, include_renamed=False)
        assert [s.key for s in plan.queued] == ["a"]
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, plan.queued, include_renamed=False, run=run)

        assert generated == ["a"]
        assert len(writes) == 1
        assert [(s.title, s._title_origin) for s in slots] == [("New title", "auto")] * 2
        assert sorted(pushed) == [("a", "New title"), ("b", "New title")]
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_a_crewmate_thread_joining_with_no_log_keeps_every_title(
        self, tmp_path, monkeypatch
    ):
        _log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        state.conversation_log = None
        thread = _slot("thread", origin="member")
        thread.mode = DM_SLOT_MODE
        thread.title = "Crewmate"
        thread._binding = slot._binding

        async def generate_then_join(state, slot):
            state._slots["thread"] = thread
            return "New title"

        monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate_then_join)

        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert (slot.title, thread.title) == ("Old a", "Crewmate")
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_skipped_write_on_a_message_first_file_is_not_shown(
        self, tmp_path, monkeypatch
    ):
        log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        path = log._path("dashboard:t")
        path.write_text(json.dumps({"role": "user", "content": "seed"}) + "\n")
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert path.read_text().splitlines() == [json.dumps({"role": "user", "content": "seed"})]
        assert slot.title == "Old a"
        assert slot._dirty is True
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 0, 1)

    @pytest.mark.asyncio
    async def test_a_peer_renamed_before_the_lock_refuses_the_write(self, tmp_path, monkeypatch):
        log, state, (slot, peer), _writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )
        real_update = log.update_metadata_if

        def rename_peer(*args, **kwargs):
            peer.title = "Peer name"
            peer._title_origin = "user"
            peer._title_epoch += 1
            return real_update(*args, **kwargs)

        log.update_metadata_if = rename_peer
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t").get("title") is None
        assert (slot.title, peer.title, peer._title_origin) == ("Old a", "Peer name", "user")
        assert slot._dirty is False
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_peer_renamed_after_the_write_keeps_its_name(self, tmp_path, monkeypatch):
        log, state, (slot, peer, other), _writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b", "c"
        )
        real_update = log.update_metadata_if

        def rename_peer_after(*args, **kwargs):
            landed = real_update(*args, **kwargs)
            peer.title = "Peer name"
            peer._title_origin = "user"
            peer._title_epoch += 1
            return landed

        log.update_metadata_if = rename_peer_after
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert (slot.title, peer.title, other.title) == ("Old a", "Peer name", "Old c")
        assert peer._title_origin == "user"
        assert (
            ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")["title"] == "New title"
        )
        assert (slot._dirty, peer._dirty, other._dirty) == (False, True, False)
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_tab_that_joins_during_the_save_takes_the_title(self, tmp_path, monkeypatch):
        log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        joiner = _slot("b")
        joiner.title = slot.title
        joiner._titled = True
        joiner._binding = slot._binding
        real_update = log.update_metadata_if

        def join_before_write(*args, **kwargs):
            state._slots["b"] = joiner
            return real_update(*args, **kwargs)

        log.update_metadata_if = join_before_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert (slot.title, joiner.title, joiner._title_origin) == (
            "New title",
            "New title",
            "auto",
        )
        assert joiner._dirty is True
        assert sorted(pushed) == [("a", "New title"), ("b", "New title")]
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_a_joined_tab_showing_the_line_title_takes_the_title(self, tmp_path, monkeypatch):
        log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:t", {"title": "Line name", "title_origin": "auto"}
        )
        joiner = _slot("b")
        joiner.title = "Line name"
        joiner._titled = True
        joiner._binding = slot._binding
        real_update = log.update_metadata_if

        def join_before_write(*args, **kwargs):
            state._slots["b"] = joiner
            return real_update(*args, **kwargs)

        log.update_metadata_if = join_before_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert (slot.title, joiner.title) == ("New title", "New title")
        assert sorted(pushed) == [("a", "New title"), ("b", "New title")]
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_a_joined_tab_with_its_own_title_keeps_it(self, tmp_path, monkeypatch):
        log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        joiner = _slot("b")
        joiner.title = "Joiner name"
        joiner._titled = True
        joiner._binding = slot._binding
        real_update = log.update_metadata_if

        def join_before_write(*args, **kwargs):
            state._slots["b"] = joiner
            return real_update(*args, **kwargs)

        log.update_metadata_if = join_before_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert (slot.title, joiner.title) == ("Old a", "Joiner name")
        assert (slot._dirty, joiner._dirty) == (False, True)
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_joined_tab_renamed_to_the_old_title_keeps_it(self, tmp_path, monkeypatch):
        log, state, (slot,), _writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        joiner = _slot("b")
        joiner.title = slot.title
        joiner._titled = True
        joiner._title_origin = "user"
        joiner._title_epoch = 1
        joiner._binding = slot._binding
        real_update = log.update_metadata_if

        def join_before_write(*args, **kwargs):
            state._slots["b"] = joiner
            return real_update(*args, **kwargs)

        log.update_metadata_if = join_before_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert (slot.title, joiner.title, joiner._title_origin) == ("Old a", "Old a", "user")
        assert ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t").get("title") is None
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_peer_renamed_after_the_write_counts_unchanged_for_the_same_title(
        self, tmp_path, monkeypatch
    ):
        log, state, (slot, peer), _writes, _pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )
        slot.title = "New title"
        real_update = log.update_metadata_if

        def rename_peer_after(*args, **kwargs):
            landed = real_update(*args, **kwargs)
            peer.title = "Peer name"
            peer._title_origin = "user"
            peer._title_epoch += 1
            return landed

        log.update_metadata_if = rename_peer_after
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert (slot._dirty, peer._dirty) == (False, True)
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_notice_only_on_disk_is_cleared(self, tmp_path, monkeypatch):
        log, state, (slot,), writes, _pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:t", {"session_title_notice": dict(_NOTICE)}
        )
        assert slot.session_title_notice is None
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert writes[-1]["session_title_notice"] is None
        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["session_title_notice"]) == ("New title", None)
        assert run.retitled == 1

    @pytest.mark.asyncio
    async def test_a_peer_renamed_before_the_save_stops_the_transcript(self, tmp_path, monkeypatch):
        _log, state, (slot, peer), writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )

        async def generate(state, slot):
            peer.title = "Peer name"
            peer._title_origin = "user"
            peer._title_epoch += 1
            return "New title"

        monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate)
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert writes == []
        assert (slot.title, peer.title) == ("Old a", "Peer name")
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_tab_opened_and_renamed_during_the_run_stops_the_transcript(
        self, tmp_path, monkeypatch
    ):
        _log, state, (slot,), writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")

        async def generate(state, slot):
            peer = _slot("b")
            peer._binding = slot._binding
            state._slots["b"] = peer
            peer.title = "Peer name"
            peer._title_origin = "user"
            peer._title_epoch += 1
            return "New title"

        monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate)
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert writes == []
        assert (slot.title, state._slots["b"].title) == ("Old a", "Peer name")
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_tab_reopened_under_a_known_key_and_renamed_stops_the_transcript(
        self, tmp_path, monkeypatch
    ):
        _log, state, (slot, peer), writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )
        peer._title_epoch = 1

        async def generate(state, slot):
            reopened = _slot("b")
            reopened._binding = slot._binding
            state._slots["b"] = reopened
            reopened.title = "Peer name"
            reopened._title_origin = "user"
            reopened._title_epoch += 1
            return "New title"

        monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate)
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=True, run=run)

        assert writes == []
        assert (slot.title, state._slots["b"].title) == ("Old a", "Peer name")
        assert pushed == []
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_turn_before_the_lock_leaves_the_slot_clean(self, tmp_path, monkeypatch):
        log, state, (slot,), writes, pushed, _gen = self._setup(tmp_path, monkeypatch, "a")
        real_update = log.update_metadata_if

        def turn_first(*args, **kwargs):
            slot._turn_admission_reserved = True
            return real_update(*args, **kwargs)

        log.update_metadata_if = turn_first
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t").get("title") is None
        assert (slot.title, slot._dirty) == ("Old a", False)
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_peer_takes_the_title_when_the_slot_closes_after_the_write(
        self, tmp_path, monkeypatch
    ):
        log, state, (slot, peer), writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )
        peer.session_title_notice = dict(_NOTICE)
        real_update = log.update_metadata_if

        def close_after_write(*args, **kwargs):
            landed = real_update(*args, **kwargs)
            del state._slots["a"]
            return landed

        log.update_metadata_if = close_after_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert (
            ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")["title"] == "New title"
        )
        assert (slot.title, peer.title) == ("Old a", "New title")
        assert peer.session_title_notice is None
        assert slot._dirty is False
        assert pushed == [("b", "New title")]
        assert (run.retitled, run.unchanged, run.failed) == (0, 1, 0)

    @pytest.mark.asyncio
    async def test_a_closing_peer_keeps_its_title(self, tmp_path, monkeypatch):
        _log, state, (slot, closing, peer), _writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b", "c"
        )
        closing._closing = 1
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)

        await run_bulk_titles(state, [slot], include_renamed=False, run=run)

        assert [s.title for s in (slot, closing, peer)] == ["New title", "Old b", "New title"]
        assert closing._dirty is False
        assert sorted(pushed) == [("a", "New title"), ("c", "New title")]

    @pytest.mark.asyncio
    async def test_a_cancel_after_the_write_pushes_the_landed_title(self, tmp_path, monkeypatch):
        log, state, (slot, peer), _writes, pushed, _gen = self._setup(
            tmp_path, monkeypatch, "a", "b"
        )
        real_update = log.update_metadata_if
        loop = asyncio.get_running_loop()
        holder: dict[str, asyncio.Future] = {}

        def cancel_after_write(*args, **kwargs):
            landed = real_update(*args, **kwargs)
            loop.call_soon_threadsafe(holder["task"].cancel)
            return landed

        log.update_metadata_if = cancel_after_write
        run = chat_title_bulk._BulkTitleRun(id=1, total=1)
        holder["task"] = asyncio.ensure_future(
            run_bulk_titles(state, [slot], include_renamed=False, run=run)
        )

        with pytest.raises(asyncio.CancelledError):
            await await_until(holder["task"], what="the cancelled bulk run")

        assert (slot.title, peer.title) == ("New title", "New title")
        assert sorted(pushed) == [("a", "New title"), ("b", "New title")]
        assert run.failed == 1

    def test_a_closing_tab_holding_the_title_is_not_pushed(self):
        binding = TranscriptBinding()
        slot = _slot("a")
        closing = _slot("b")
        for tab in (slot, closing):
            tab._binding = binding
            tab.title = "New title"
        closing._closing = 1
        state = _state(slot, closing)
        pushed: list[str] = []
        state.push_slot_title = lambda key, title, **kw: pushed.append(key)

        chat_title_bulk._push_binding(state, slot, "New title")

        assert pushed == ["a"]

    def test_a_running_peer_holds_back_its_transcript(self):
        binding = TranscriptBinding()
        idle = _slot("idle")
        busy = _slot("busy", running=True)
        idle._binding = binding
        busy._binding = binding
        state = _state(idle, busy)

        plan = plan_bulk_titles(state, include_renamed=False)

        assert plan.queued == []
        assert plan.skipped_running == ["idle"]


class TestStagedPersist:
    def _log_and_slot(self, tmp_path, monkeypatch):
        log = ConversationLog(base_dir=tmp_path)
        log.append("dashboard:t", "user", "seed")
        monkeypatch.setattr(chat_title, "slot_history_key", lambda _slot: "dashboard:t")
        slot = _slot("t", origin="user")
        slot.title = "Old title"
        slot._title_low_signal = True
        slot._title_epoch = 3
        state = _state(slot)
        state.conversation_log = log
        slot._title_staged = (
            3,
            {"title": "New title", "title_origin": "auto", "title_low_signal": False},
        )
        return log, state, slot

    def test_the_staging_write_carries_its_stage(self, tmp_path, monkeypatch):
        _log, state, slot = self._log_and_slot(tmp_path, monkeypatch)

        assert asyncio.run(chat_title._persist_title(state, slot, stage=slot._title_staged))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("New title", "auto")
        assert persisted["title_low_signal"] is False
        assert (slot.title, slot._title_origin) == ("Old title", "user")

    def test_another_write_leaves_out_a_stage_not_on_disk(self, tmp_path, monkeypatch):
        _log, state, slot = self._log_and_slot(tmp_path, monkeypatch)

        assert asyncio.run(chat_title._persist_title(state, slot))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("Old title", "user")

    def test_another_write_carries_a_stage_after_it_lands(self, tmp_path, monkeypatch):
        _log, state, slot = self._log_and_slot(tmp_path, monkeypatch)
        stage = slot._title_staged

        assert asyncio.run(chat_title._persist_title(state, slot, stage=stage))
        assert slot._title_staged_landed is stage
        assert asyncio.run(chat_title._persist_title(state, slot))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("New title", "auto")
        assert persisted["title_low_signal"] is False

    def test_a_disk_title_equal_to_the_stage_does_not_land_it(self, tmp_path, monkeypatch):
        log, state, slot = self._log_and_slot(tmp_path, monkeypatch)
        log.update_metadata("dashboard:t", {"title": "New title", "title_origin": "auto"})

        assert asyncio.run(chat_title._persist_title(state, slot))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("Old title", "user")
        assert slot._title_staged_landed is None

    def test_a_rename_during_the_write_replaces_the_staged_title(self, tmp_path, monkeypatch):
        log, state, slot = self._log_and_slot(tmp_path, monkeypatch)
        stage = slot._title_staged
        real_update = log.update_metadata_if

        def _rename_first(*args, **kwargs):
            slot.title = "Renamed"
            slot._title_origin = "user"
            slot._title_epoch += 1
            return real_update(*args, **kwargs)

        log.update_metadata_if = _rename_first

        assert asyncio.run(chat_title._persist_title(state, slot, stage=stage))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("Renamed", "user")

    def test_a_stage_cleared_before_the_lock_is_not_written(self, tmp_path, monkeypatch):
        log, state, slot = self._log_and_slot(tmp_path, monkeypatch)
        stage = slot._title_staged
        real_update = log.update_metadata_if

        def _clear_first(*args, **kwargs):
            slot._title_staged = None
            return real_update(*args, **kwargs)

        log.update_metadata_if = _clear_first

        assert asyncio.run(chat_title._persist_title(state, slot, stage=stage))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["title_origin"]) == ("Old title", "user")

    def test_a_rename_during_the_write_keeps_the_notice(self, tmp_path, monkeypatch):
        log, state, slot = self._log_and_slot(tmp_path, monkeypatch)
        stage = slot._title_staged
        log.update_metadata("dashboard:t", {"session_title_notice": dict(_NOTICE)})
        slot._title_staged[1]["session_title_notice"] = None
        real_update = log.update_metadata_if

        def _rename_first(*args, **kwargs):
            slot.title = "Renamed"
            slot._title_epoch += 1
            return real_update(*args, **kwargs)

        log.update_metadata_if = _rename_first

        assert asyncio.run(chat_title._persist_title(state, slot, stage=stage))

        persisted = ConversationLog(base_dir=tmp_path).get_metadata("dashboard:t")
        assert (persisted["title"], persisted["session_title_notice"]) == ("Renamed", _NOTICE)

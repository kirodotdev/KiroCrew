"""The open-tab registry is read once per start, and the restore builds what it says."""

from __future__ import annotations

import asyncio
import json
import os
import threading

import pytest
from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from kiro_crew.dashboard import boot_tabs, chat_persistence, owed_tabs, slot_retention
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.testing.wait import async_wait_until, await_until, finished

#: Newest transcript first once :func:`_home` has stamped them.
NAMES = ["chat-1-a", "chat-2-b", "chat-3-c", "chat-4-d"]


@pytest.fixture(autouse=True)
def _no_running_loop_service(_floor_monkeypatch):
    """The start reads the loop store from disk: no auto-nudge service runs yet."""
    _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)


def _home(tmp_path, monkeypatch, names=NAMES, *, closed=(), registry=None):
    """A data home whose registry lists *names*, and the state of its next start."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    for age, name in enumerate(names):
        _seed_session(seed, name, closed=name in closed)
        path = seed.conversation_log._path(slot_transcript_key(name))
        os.utime(path, (2_000_000 - age, 2_000_000 - age))
    _write_registry(tmp_path, registry or {"keys": list(names)})
    return _make_state(tmp_path / "sessions")


def _write_registry(home, registry) -> None:
    text = registry if isinstance(registry, str) else json.dumps(registry)
    (home / "open_slots.json").write_text(text, encoding="utf-8")


def _read(state) -> boot_tabs.BootTabs:
    return asyncio.run(boot_tabs.tabs_for_restore(state))


def _count_reads(monkeypatch) -> list[int]:
    reads: list[int] = []
    real = chat_persistence._read_open_slots_snapshot

    def _spy():
        reads.append(1)
        return real()

    monkeypatch.setattr(chat_persistence, "_read_open_slots_snapshot", _spy)
    return reads


class _HeldRead:
    """The registry read, parked in its worker thread until the test lets it go."""

    def __init__(self, monkeypatch) -> None:
        self.entered = threading.Event()
        self._go = threading.Event()
        real = chat_persistence._read_open_slots_snapshot

        def _parked():
            self.entered.set()
            self._go.wait()
            return real()

        monkeypatch.setattr(chat_persistence, "_read_open_slots_snapshot", _parked)

    async def __aenter__(self) -> _HeldRead:
        return self

    async def __aexit__(self, *_exc) -> None:
        self.release()

    def release(self) -> None:
        self._go.set()


# ── What the fields say ──


def test_keys_are_focus_then_visible_then_newest_and_only_slot_keys(tmp_path, monkeypatch):
    raw = ["chat-3-c", 7, "../../etc/passwd", "dashboard:chat-1-a", *NAMES]
    registry = {"keys": raw, "focus": "chat-4-d", "visible": ["chat-3-c", None]}
    tabs = _read(_home(tmp_path, monkeypatch, registry=registry))

    assert tabs.raw_keys == raw
    assert tabs.keys == ("chat-4-d", "chat-3-c", "chat-1-a", "chat-2-b")
    assert set(tabs.stamps) == set(tabs.keys)
    assert (tabs.known, tabs.looped) == (True, frozenset())


def test_a_stamp_is_the_files_identity_and_none_without_a_file(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, registry={"keys": ["chat-1-a", "chat-9-gone"]})
    log = state.conversation_log
    tabs = _read(state)

    key = tabs.transcript_key("chat-1-a")
    assert tabs.stamps == {"chat-1-a": log.file_identity(key), "chat-9-gone": None}
    # A metadata-only write keeps the mtime, and the identity still tells it apart.
    before = log.session_mtime(key)
    log.update_metadata(key, {"title": "renamed"})
    assert log.session_mtime(key) == before
    assert log.file_identity(key) != tabs.stamps["chat-1-a"]


def test_a_result_tab_names_the_transcript_the_registry_recorded(tmp_path, monkeypatch):
    name, linked = "task-review-abc123", "taskrunner:job-1:chat:abc123"
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_ownership.task_review_own_key",
        lambda tab, key: key if (tab, key) == (name, linked) else "",
    )
    state = _home(tmp_path, monkeypatch, ["chat-1-a"])
    state.conversation_log.append(linked, "user", "hello")
    _write_registry(tmp_path, {"keys": [name, "chat-1-a"], "transcripts": {name: linked}})
    tabs = _read(state)

    assert tabs.transcripts == {name: linked}
    assert tabs.transcript_key(name) == linked
    assert tabs.transcript_key("chat-1-a") == slot_transcript_key("chat-1-a")
    assert tabs.stamps[name] == state.conversation_log.file_identity(linked)


@pytest.mark.parametrize(
    ("current", "previous", "keys"),
    [
        (None, None, ()),
        ("", None, ()),
        ('{"keys": [', '{"keys": ["chat-2-b"]}', ("chat-2-b",)),
        ('{"keys": "chat-1-a"}', None, ()),
    ],
    ids=["missing", "empty file", "damaged beside a previous one", "wrong shape"],
)
def test_a_missing_or_damaged_registry_is_an_answer(tmp_path, monkeypatch, current, previous, keys):
    state = _home(tmp_path, monkeypatch)
    (tmp_path / "open_slots.json").unlink()
    if current is not None:
        _write_registry(tmp_path, current)
    if previous is not None:
        (tmp_path / "open_slots.json.prev").write_text(previous, encoding="utf-8")
    tabs = _read(state)

    assert (tabs.keys, tabs.kept, tabs.known) == (keys, keys, True)


def test_a_registry_that_cannot_be_read_is_not_known(tmp_path, monkeypatch):
    from kiro_crew.dashboard.slot_persistence import restore_inputs

    state = _home(tmp_path, monkeypatch)
    (tmp_path / "open_slots.json.prev").write_text('{"keys": ["chat-2-b"]}', encoding="utf-8")
    real = restore_inputs.open_slot_snapshot_in

    def _refuse_current(path):
        if path.name == restore_inputs.OPEN_SLOTS_FILE:
            raise restore_inputs.OpenSlotsUnreadable("held")
        return real(path)

    monkeypatch.setattr(restore_inputs, "open_slot_snapshot_in", _refuse_current)
    tabs = _read(state)

    # The previous generation's tabs, with the warning that some may be missing.
    assert (tabs.keys, tabs.known) == (("chat-2-b",), False)


def test_a_process_that_persists_nothing_owes_nothing(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.conversation_log = None
    reads = _count_reads(monkeypatch)
    tabs = _read(state)

    assert (tabs.raw_keys, tabs.keys, tabs.kept, tabs.known) == ([], (), (), True)
    assert state.owed_slot_keys_known.is_set() and not reads


# ── The budget ──


def _set_budget(monkeypatch, budget: int) -> None:
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", budget)


def test_within_the_budget_every_tab_is_kept_and_no_transcript_is_opened(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, closed=["chat-2-b"])
    _set_budget(monkeypatch, len(NAMES))
    opened: list[str] = []
    monkeypatch.setattr(
        state.conversation_log, "get_metadata_status", lambda key: opened.append(key) or ({}, True)
    )
    tabs = _read(state)

    assert tabs.kept == tabs.keys == tuple(NAMES)
    assert opened == []


def _over_budget_home(tmp_path, monkeypatch):
    """A budget of two, and one tab of every kind that is exempt from it or takes no place."""
    names = [
        "chat-1-shut",  # closed: takes no place
        "chat-2-open",
        "chat-3-open",
        "chat-4-left",
        "chat-5-pinned",
        "chat-6-filed",
        "chat-7-looped",
        "chat-8-unreadable",
        "chat-9-left",
    ]
    state = _home(
        tmp_path,
        monkeypatch,
        names,
        closed=["chat-1-shut"],
        registry={"keys": [*names, "chat-10-gone"]},
    )
    log = state.conversation_log
    log.update_metadata(slot_transcript_key("chat-5-pinned"), {"pinned": True})
    log.update_metadata(slot_transcript_key("chat-6-filed"), {"folder_id": "f1"})
    (tmp_path / "autonudge.json").write_text(
        json.dumps({"version": 1, "loops": [{"slot_key": "chat-7-looped", "active": True}]})
    )
    unreadable = slot_transcript_key("chat-8-unreadable")
    real = log.get_metadata_status
    monkeypatch.setattr(
        log, "get_metadata_status", lambda key: ({}, False) if key == unreadable else real(key)
    )
    _set_budget(monkeypatch, 2)
    return state, names


def test_past_the_budget_only_the_exempt_tabs_are_kept(tmp_path, monkeypatch):
    state, names = _over_budget_home(tmp_path, monkeypatch)
    tabs = _read(state)

    left = {"chat-4-left", "chat-9-left"}
    assert tabs.keys == (*names, "chat-10-gone")
    assert tabs.kept == tuple(key for key in tabs.keys if key not in left)
    assert tabs.looped == {"chat-7-looped"}


def test_the_restore_builds_the_kept_tabs_and_no_other(tmp_path, monkeypatch):
    state, _names = _over_budget_home(tmp_path, monkeypatch)
    tried: list[str] = []
    real = chat_persistence._apply_restored_open_slot

    def _spy(st, key, **kwargs):
        tried.append(key)
        return real(st, key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_apply_restored_open_slot", _spy)

    async def _start() -> boot_tabs.BootTabs | None:
        boot_tabs.kick(state)
        await chat_persistence.restore_open_slots_async(state)
        return await boot_tabs.boot_tabs_of(state, 0)

    tabs = asyncio.run(_start())
    assert tabs is not None and tried == list(tabs.kept)
    assert set(state._slots) == {
        "chat-2-open",
        "chat-3-open",
        "chat-5-pinned",
        "chat-6-filed",
        "chat-7-looped",
    }
    # The unreadable one stays in the reopen seed; the two left in history do not.
    assert set(state.unrestored_slot_keys) == {"chat-8-unreadable"}


def test_an_unreadable_loop_store_keeps_every_tab(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    (tmp_path / "autonudge.json").write_text("{not json")
    _set_budget(monkeypatch, 1)
    tabs = _read(state)

    assert tabs.looped is None
    assert tabs.kept == tabs.keys == tuple(NAMES)


# ── A snoozed tab past the budget ──

#: A due time far ahead, for a tab that stays snoozed through the test.
_DUE = 4_000_000_000.0


def _snooze(state, name: str, fields: dict) -> None:
    """Put *fields* on *name*'s line and give its file back the mtime :func:`_home` set."""
    log = state.conversation_log
    key = slot_transcript_key(name)
    mtime = log.session_mtime(key)
    log.update_metadata(key, fields)
    os.utime(log._path(key), (mtime, mtime))


def test_a_woken_tab_ranks_from_its_wake_time_only_when_the_budget_cuts(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    # Later than every file time, and in the past.
    _snooze(state, "chat-3-c", {"snooze_woke_at": 2_000_010.0})
    _set_budget(monkeypatch, len(NAMES))
    assert _read(state).keys == tuple(NAMES)

    _set_budget(monkeypatch, 1)
    assert _read(state).keys == ("chat-3-c", "chat-1-a", "chat-2-b", "chat-4-d")


def test_past_the_budget_a_snoozed_tab_is_kept_only_while_there_is_room(tmp_path, monkeypatch):
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    state = _home(tmp_path, monkeypatch)
    _snooze(state, "chat-3-c", {"snoozed_until": _DUE})
    _set_budget(monkeypatch, 1)
    tabs = _read(state)
    assert (tabs.kept, tabs.past_budget) == (("chat-1-a", "chat-3-c"), {"chat-3-c"})

    monkeypatch.setattr(state, "live_slot_count", lambda: MAX_LIVE_SLOTS)
    tabs = _read(state)
    assert (tabs.kept, tabs.past_budget) == (("chat-1-a",), frozenset())


def test_a_snoozed_tab_someone_asks_for_is_built_after_the_room_goes(tmp_path, monkeypatch):
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    state = _home(tmp_path, monkeypatch)
    _snooze(state, "chat-3-c", {"snoozed_until": _DUE})
    _set_budget(monkeypatch, 1)
    snoozed = slot_transcript_key("chat-3-c")
    real = chat_persistence._prefetch_open_slot_inputs

    def _read_then_fill(log, history_key, **kwargs):
        out = real(log, history_key, **kwargs)
        if history_key == snoozed:
            # A chat made during the read takes the last place.
            state.live_slot_count = lambda: MAX_LIVE_SLOTS
        return out

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _read_then_fill)

    async def _start() -> None:
        boot_tabs.kick(state)
        await boot_tabs.saved_screen(state)
        owed_tabs.ask(state, "chat-3-c")
        await chat_persistence.restore_open_slots_async(state)

    asyncio.run(_start())
    assert set(state._slots) == {"chat-1-a", "chat-3-c"}


def test_a_snoozed_tab_the_room_skipped_is_built_when_asked_for_later_in_the_restore(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    state = _home(tmp_path, monkeypatch)
    _snooze(state, "chat-3-c", {"snoozed_until": _DUE})
    _set_budget(monkeypatch, 1)
    snoozed = slot_transcript_key("chat-3-c")
    real_read = chat_persistence._prefetch_open_slot_inputs
    real_room = chat_persistence.snooze_room
    loops: list[asyncio.AbstractEventLoop] = []
    skipped: list[str] = []

    def _read_then_fill(log, history_key, **kwargs):
        out = real_read(log, history_key, **kwargs)
        if history_key == snoozed:
            state.live_slot_count = lambda: MAX_LIVE_SLOTS
        return out

    def _room_then_ask(state_):
        room = real_room(state_)
        if not room and not skipped:
            # The click lands once the restore has passed the tab over.
            skipped.append("chat-3-c")
            loops[0].call_soon_threadsafe(owed_tabs.ask, state_, "chat-3-c")
        return room

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _read_then_fill)
    monkeypatch.setattr(chat_persistence, "snooze_room", _room_then_ask)

    async def _start() -> None:
        loops.append(asyncio.get_running_loop())
        boot_tabs.kick(state)
        await boot_tabs.saved_screen(state)
        await chat_persistence.restore_open_slots_async(state)

    asyncio.run(_start())
    assert skipped == ["chat-3-c"]
    assert set(state._slots) == {"chat-1-a", "chat-3-c"}


def test_a_snoozed_tab_the_room_skips_beside_the_others_is_answered_at_once(tmp_path, monkeypatch):
    import functools

    from kiro_crew.dashboard.restore_files import RestoreFiles
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    state = _home(tmp_path, monkeypatch)
    for name in ("chat-3-c", "chat-4-d"):
        _snooze(state, name, {"snoozed_until": _DUE})
    _set_budget(monkeypatch, 1)
    beside, held = slot_transcript_key("chat-3-c"), slot_transcript_key("chat-4-d")
    skipped = threading.Event()
    real_read = chat_persistence._prefetch_open_slot_inputs
    real_room = chat_persistence.snooze_room
    answered_at_skip: list[bool] = []

    def _read(log, history_key, **kwargs):
        if history_key == held:
            # The queue waits on this tab until the room has skipped the one beside it.
            assert skipped.wait(30), "the tab beside the others was never skipped"
        out = real_read(log, history_key, **kwargs)
        if history_key == beside:
            state.live_slot_count = lambda: MAX_LIVE_SLOTS
        return out

    def _room(state_):
        room = real_room(state_)
        if not room and not skipped.is_set():
            skipped.set()
            asyncio.get_running_loop().call_soon(
                lambda: answered_at_skip.append(not owed_tabs.owes(state_, "chat-3-c"))
            )
        return room

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _read)
    monkeypatch.setattr(chat_persistence, "snooze_room", _room)
    # chat-3-c's files kept the others waiting before: its build goes on beside them.
    monkeypatch.setattr(
        chat_persistence, "RestoreFiles", functools.partial(RestoreFiles, slow={"chat-3-c"})
    )

    async def _start() -> None:
        boot_tabs.kick(state)
        await boot_tabs.saved_screen(state)
        await chat_persistence.restore_open_slots_async(state)

    asyncio.run(_start())
    assert answered_at_skip == [True]
    assert set(state._slots) == {"chat-1-a"}


# ── One read, shared ──


@pytest.mark.asyncio
async def test_the_restore_reads_nothing_again_after_a_kick(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    reads = _count_reads(monkeypatch)
    boot_tabs.kick(state)
    boot_tabs.kick(state)
    tabs = await boot_tabs.boot_tabs_of(state, 60)
    assert tabs is not None and tabs.kept == tuple(NAMES)
    # What the registry says from here on is this process's own writes.
    (tmp_path / "open_slots.json").unlink()

    assert await chat_persistence.restore_open_slots_async(state) == len(NAMES)
    assert set(state._slots) == set(NAMES)
    assert reads == [1]
    assert await boot_tabs.boot_tabs_of(state, 0) is tabs


@pytest.mark.asyncio
async def test_the_tabs_are_owed_before_they_are_ordered(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.begin_slot_list_rebuild()
    seen: list[tuple[frozenset[str], bool, int]] = []
    real = chat_persistence._open_slot_restore_plan

    def _plan(*args, **kwargs):
        seen.append(
            (
                state.restoring_open_slot_keys,
                state.owed_slot_keys_known.is_set(),
                state._slot_counter,
            )
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_open_slot_restore_plan", _plan)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None

    # A chat made now takes no owed tab's number.
    assert seen == [(frozenset(NAMES), True, 4)]
    assert await owed_tabs.wait_for_tab(state, "chat-2-b", 0) == owed_tabs.LOADING


@pytest.mark.asyncio
@pytest.mark.parametrize("wants", ["a second kick", "a reader", "the restore"])
async def test_a_staged_start_orders_the_tabs_once_somebody_wants_that(
    tmp_path, monkeypatch, wants
):
    state = _home(tmp_path, monkeypatch, registry={"keys": NAMES, "focus": NAMES[1]})
    state.begin_slot_list_rebuild()
    boot_tabs.kick(state, all_of_it=False)
    assert (await boot_tabs.saved_screen(state)).keys == (NAMES[1],)
    boot = boot_tabs._boot_of(state)
    await async_wait_until(lambda: boot.wanted._waiters)
    assert state.restoring_open_slot_keys == frozenset(NAMES)
    assert boot_tabs.landed(state) is None

    if wants == "a second kick":
        boot_tabs.kick(state)
        await finished(boot.landed.wait(), "the second half")
    elif wants == "a reader":
        assert await boot_tabs.boot_tabs_of(state, 60) is not None
    else:
        assert (await finished(boot_tabs.tabs_for_restore(state), "the tabs")).kept
    assert boot_tabs.landed(state).keys[0] == NAMES[1]


@pytest.mark.asyncio
async def test_a_reader_that_asks_before_the_kick_waits_for_it(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.begin_slot_list_rebuild()
    early = asyncio.create_task(boot_tabs.boot_tabs_of(state, 60))
    await asyncio.sleep(0)
    assert not early.done()
    boot_tabs.kick(state)
    tabs = await await_until(early, what="the early reader")
    assert tabs is not None and tabs.keys == tuple(NAMES)


@pytest.mark.asyncio
async def test_a_reader_out_of_time_gets_none_and_the_read_goes_on(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    async with _HeldRead(monkeypatch) as held:
        boot_tabs.kick(state)
        await async_wait_until(held.entered.is_set)
        assert await boot_tabs.boot_tabs_of(state, 0) is None
        held.release()
        assert await finished(boot_tabs.boot_tabs_of(state, 60), "the read") is not None


@pytest.mark.asyncio
async def test_a_state_no_restore_fills_answers_none_at_once(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    assert await finished(boot_tabs.boot_tabs_of(state, float("inf")), "the answer") is None


@pytest.mark.asyncio
async def test_a_cancelled_restore_leaves_the_kicked_read_to_the_others(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    async with _HeldRead(monkeypatch) as held:
        boot_tabs.kick(state)
        await async_wait_until(held.entered.is_set)
        restore = asyncio.create_task(chat_persistence.restore_open_slots_async(state))
        await async_wait_until(lambda: state.restoring_open_slots)
        restore.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(restore, what="the restore")
        held.release()
        tabs = await finished(boot_tabs.boot_tabs_of(state, 60), "the read")
    assert tabs is not None and tabs.keys == tuple(NAMES)
    # Nothing was enumerated, so the next flush merges instead of pruning.
    assert state.open_slots_restored is False


@pytest.mark.asyncio
async def test_a_failed_early_read_leaves_the_restore_to_read(tmp_path, monkeypatch, caplog):
    state = _home(tmp_path, monkeypatch)
    real = chat_persistence._read_open_slots_snapshot
    answers = [RuntimeError("no luck")]

    def _fail_once():
        if answers:
            raise answers.pop()
        return real()

    monkeypatch.setattr(chat_persistence, "_read_open_slots_snapshot", _fail_once)
    boot_tabs.kick(state)
    assert await chat_persistence.restore_open_slots_async(state) == len(NAMES)
    assert "ahead of the restore" in caplog.text


@pytest.mark.asyncio
async def test_a_read_that_lands_after_the_restore_ended_owes_nothing(tmp_path, monkeypatch):
    """The end of the restore clears the owed set for good, whether it raised or not."""
    state = _home(tmp_path, monkeypatch)
    async with _HeldRead(monkeypatch) as held:
        boot_tabs.kick(state)
        await async_wait_until(held.entered.is_set)
        state.restoring_open_slot_keys = frozenset()
        state.owed_slot_keys_known.set()
        held.release()
        assert await finished(boot_tabs.boot_tabs_of(state, 60), "the read") is not None
    assert state.restoring_open_slot_keys == frozenset()
    assert await state.session_still_loading("chat-1-a") is False


@pytest.mark.asyncio
async def test_a_tab_closed_after_the_read_is_not_built(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    tabs = await boot_tabs.boot_tabs_of(state, 60)
    assert tabs is not None and "chat-2-b" in tabs.kept
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        slot_transcript_key("chat-2-b"),
        {"closed": True},
    )
    await chat_persistence.restore_open_slots_async(state)
    assert set(state._slots) == set(NAMES) - {"chat-2-b"}


@pytest.mark.asyncio
async def test_a_tab_focused_before_the_restore_is_built_first(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    tabs = await boot_tabs.boot_tabs_of(state, 60)
    slot_retention.note_foreground(state, 1, "chat-3-c")
    await chat_persistence.restore_open_slots_async(state)
    assert next(iter(state._slots)) == "chat-3-c"
    # The restore reorders its own copy, never the shared result.
    assert tabs is not None and tabs.keys == tuple(NAMES)

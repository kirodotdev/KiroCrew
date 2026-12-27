"""A chat the restore skipped comes back in Normal, kept as the owner's own pick, whatever
it held: no start moves it to a looser mode before the owner presses one."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_chat_trust_restart_notice import (  # noqa: F401
    KEY,
    _cfg,
    _make_state,
    _new_process,
    _record,
    _settle,
    home,
)
from test_security_modes_restart_state import afm_permitted  # noqa: F401

from kiro_crew import kept_grants, platform_compat, safety_override
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, chat_yolo, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import yolo_migration
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_trust_restart import HeldMode
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.effective_mode import effective_chat_mode
from kiro_crew.history import ConversationLog
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT
from kiro_crew.testing.wait import await_until

MODES = ["trust", "trust_reads", "approve_for_me", "normal-own-pick", "normal"]
# One byte that is not UTF-8, in a row (the read raises) or in the first line (it does not).
DAMAGE = {"row": (b"On it.", b"On \xffit."), "first-line": (b"{", b"{\xff")}
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("afm_permitted")]


@pytest.fixture
def data_home(home: Path) -> Path:  # noqa: F811
    return home


async def _start(base: Path):
    _new_process()
    yolo_migration._reset_for_tests()
    chat_yolo._reset_for_tests()
    _invalidate_config_cache()
    state = _make_state(base / "sessions")
    restore = asyncio.ensure_future(srv._restore_dashboard_sessions(state, _cfg()))
    await await_until(restore, what="dashboard restore")
    report = chat_trust_restart.report_task(state)
    if report is not None:
        await await_until(report, what="restart report")
    return state


async def _stop(state) -> None:
    await asyncio.to_thread(chat_trust_restart.record, state)
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, state)
    await _settle(state)


async def _started_holding(base: Path, mode: str) -> Path:
    state = await _start(base)
    slot = state.get_slot(KEY)
    slot._trust = mode == "trust"
    slot._trust_owner_set = mode == "trust"
    slot._trust_reads = mode == "trust_reads"
    slot._mode_own_pick = mode == "normal-own-pick"
    if mode == "approve_for_me":
        approve_for_me_keys(state).add(effective_session_key(slot))
    await _stop(state)
    return next(p for p in (base / "sessions").glob("*.jsonl") if KEY in p.name)


OTHER = "chat-1-other"


async def _started_beside_a_trust_chat(base: Path, mode: str) -> Path:
    """As :func:`_started_holding`, with a second open chat that holds Trust."""
    log = _make_state(base / "sessions").conversation_log
    log.append(_history_key_for(OTHER), "user", "x")
    (base / "open_slots.json").write_text(json.dumps({"keys": [KEY, OTHER], "ts": 0.0}))
    state = await _start(base)
    state.get_slot(KEY)._trust = mode == "trust"
    state.get_slot(KEY)._mode_own_pick = mode == "normal-own-pick"
    state.get_slot(OTHER)._trust = True
    await _stop(state)
    return next(p for p in (base / "sessions").glob("*.jsonl") if KEY in p.name)


def _entries(base: Path) -> list[dict]:
    return json.loads(_record(base).read_text())["body"]["chats"] if _record(base).exists() else []


@pytest.mark.parametrize("damage", list(DAMAGE))
@pytest.mark.parametrize("mode", MODES)
async def test_a_skipped_chat_comes_back_normal_as_the_owners_pick(
    data_home: Path, mode: str, damage: str
) -> None:
    path = await _started_holding(data_home, mode)
    good = path.read_bytes()
    path.write_bytes(good.replace(*DAMAGE[damage], 1))
    assert path.read_bytes() != good
    for _ in range(2):  # the file is not repaired before the second of these starts
        skipped = await _start(data_home)
        assert skipped.get_slot(KEY) is None
        await _stop(skipped)
        (entry,) = _entries(data_home)
        assert (entry["key"], entry["mode"], entry["own_pick"]) == (KEY, "normal", True)
    path.write_bytes(good)
    # A one-time move to Trust on all chats that is still owed at the next start.
    assert yolo_migration.mark("test")

    state = await _start(data_home)

    slot = state.get_slot(KEY)
    assert KiroCrewConfig.load().dashboard.default_approval_mode == "trust", "the move did not run"
    assert effective_chat_mode(state, slot).mode == "normal"
    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, True)
    assert effective_session_key(slot) not in approve_for_me_keys(state)
    # The owner's own All chats press still reaches it; a move with no press does not.
    assert slot in mode_scope.all_chats_targets(state)
    assert slot not in mode_scope.all_chats_targets(state, own_picks=False)


async def test_a_chat_made_again_under_a_skipped_key_gets_no_more_than_normal(
    data_home: Path,
) -> None:
    path = await _started_holding(data_home, "trust")
    path.write_bytes(path.read_bytes().replace(b"On it.", b"On \xffit.", 1))
    await _stop(await _start(data_home))
    path.unlink()
    remade = _make_state(data_home / "sessions")
    remade.conversation_log.append(_history_key_for(KEY), "user", "A new chat under the old name.")

    state = await _start(data_home)

    slot = state.get_slot(KEY)
    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, True)


@pytest.mark.parametrize("ended", [False, True], ids=["yolo-still-running", "yolo-ended"])
async def test_a_skipped_chat_has_the_yolo_its_own_record_holds_and_no_more(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    monkeypatch.setattr(safety_override, "sel", MagicMock())
    monkeypatch.setattr(safety_override, "resolve_configured_duration", lambda: (3600, False))
    state = await _start(data_home)
    session = effective_session_key(state.get_slot(KEY))
    assert chat_yolo.set_available(True) and chat_yolo.arm(session, KEY)
    end = chat_yolo.grants()[0].expires_at
    await _stop(state)
    path = next(p for p in (data_home / "sessions").glob("*.jsonl") if KEY in p.name)
    good = path.read_bytes()
    path.write_bytes(good.replace(*DAMAGE["row"], 1))
    skipped = await _start(data_home)
    assert skipped.get_slot(KEY) is None
    await _stop(skipped)
    path.write_bytes(good)
    if ended:  # the next start is after the grant's own end
        clock = SimpleNamespace(time=lambda: end + 1, monotonic=lambda: end + 1)
        monkeypatch.setattr(chat_yolo, "time", clock)
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: end + 1)

    state = await _start(data_home)

    slot = state.get_slot(KEY)
    assert [g.session for g in chat_yolo.grants()] == ([] if ended else [session])
    assert effective_chat_mode(state, slot).mode == ("normal" if ended else "yolo")
    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, True)


# Minted keys fill the count, 256 more at each start; under long keys the record's size stops them.
MANY = [(20, 1, 300), (20, 1, 600), (220, 240, 256), (220, 1, 600)]


@pytest.mark.parametrize(("width", "healthy", "skipped"), MANY)
async def test_many_skipped_chats_leave_a_record_every_next_start_reads(
    data_home: Path, caplog: pytest.LogCaptureFixture, width: int, healthy: int, skipped: int
) -> None:
    good = [f"chat-1-{n:03d}".ljust(width, "g") for n in range(healthy)]
    bad = [f"chat-2-{n:03d}".ljust(width, "b") for n in range(skipped)]
    last = "chat-9".ljust(width, "z")  # had an entry, and sorts after every chat that had none
    log = _make_state(data_home / "sessions").conversation_log
    for name in [*good, last]:
        log.append(_history_key_for(name), "user", "x")
    state = await _start(data_home)
    for name in [*good, last]:
        state.get_slot(name)._trust = True
    await _stop(state)
    for name in [last, *bad]:
        (data_home / "sessions" / f"dashboard_{name}.jsonl").write_bytes(b"\xff\n")

    counts = []
    for _ in range(5):  # each start reads the record the one before it wrote
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=chat_trust_restart.logger.name):
            state = await _start(data_home)
        await _stop(state)
        assert [name for name in good if state.get_slot(name)._trust is not True] == []
        assert _record(data_home).stat().st_size < kept_grants._MAX_RECORD_BYTES
        modes = {entry["key"]: entry["mode"] for entry in _entries(data_home)}
        assert modes[last] == "normal" and all(modes[name] == "trust" for name in good)
        counts.append(sum(key in modes for key in bad))
        warned = [r.args for r in caplog.records if "keep no entry" in r.getMessage()]
        assert warned == ([(skipped - counts[-1],)] if counts[-1] < skipped else [])
    if width == 20:  # the count: 256 with no entry at each start, on top of those kept
        assert counts == [min(skipped, chat_trust_restart._SKIPPED_CAP * n) for n in range(1, 6)]
    else:  # the size: the kept set grows to what fits, then stays
        assert counts == sorted(counts) and counts[2] == counts[4] < skipped


# (skipped chats the last record held, skipped chats it did not, what pads each key). The last
# case's record is too large for a start to read, so none of its chats counts as held.
LEFT_OUT = [
    (0, 257, ""),
    (257, 0, ""),
    (600, 600, ""),
    (0, 600, "\u6f22" * 70),
    (300, 300, "\u6f22" * 20),
    (3000, 0, "k" * 200),
]


@pytest.mark.parametrize(("had", "new", "pad"), LEFT_OUT)
async def test_skipped_chats_left_without_an_entry_are_counted_in_one_warning(
    data_home: Path, caplog: pytest.LogCaptureFixture, had: int, new: int, pad: str
) -> None:
    async def start() -> tuple:
        _new_process()
        state = _make_state(data_home / "sessions")
        return state, await asyncio.to_thread(chat_trust_restart.arm, state)

    names = [f"chat-{n:04d}{pad}" for n in range(had + new)]
    state, _ = await start()
    held = (HeldMode(k, "trust", f"dashboard:{k}", True) for k in names[:had])
    chat_trust_restart._set_pending(state, frozenset(held))
    await asyncio.to_thread(chat_trust_restart.record, state)
    state, last = await start()
    for name in names:
        chat_trust_restart.note_restore_skipped(state, name)
    with caplog.at_level(logging.WARNING, logger=chat_trust_restart.logger.name):
        await chat_trust_restart.restore_or_report(state, last)
    await asyncio.to_thread(chat_trust_restart.record, state)

    kept = {entry.key for entry in (await start())[1]}  # what the next start reads
    assert kept and kept <= set(names) and (len(last) == had or had == 3000 and not last)
    assert all(name in kept for name in names[: len(last)] if not pad)
    warned = [r.args for r in caplog.records if "keep no entry" in r.getMessage()]
    assert warned == ([(len(names) - len(kept),)] if len(kept) < len(names) else [])


def _count_sizing(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One item for each time the record module serializes: it does so only to size the record."""
    sized: list[int] = []
    spy = SimpleNamespace(loads=json.loads, dumps=lambda *a: sized.append(1) or json.dumps(*a))
    monkeypatch.setattr(chat_trust_restart, "json", spy)
    return sized


async def test_a_start_with_no_skipped_chat_never_sizes_the_record(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"chat-3-{n}" for n in range(6)]
    log = _make_state(data_home / "sessions").conversation_log
    for name in names:
        log.append(_history_key_for(name), "user", "x")
    state = await _start(data_home)
    for name in names:
        state.get_slot(name)._trust = True
    await _stop(state)
    sized = _count_sizing(monkeypatch)

    state = await _start(data_home)

    assert all(state.get_slot(name)._trust for name in names) and sized == []


# (pending entries, key width): none, some, many, about seven eighths of what a start reads, over it.
NO_SKIP = [(0, 20), (3, 20), (600, 20), (400, 220), (600, 220)]


@pytest.mark.parametrize(("pending", "width"), NO_SKIP)
async def test_with_no_skipped_chat_the_record_holds_what_it_always_did(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, pending: int, width: int
) -> None:
    state = await _start(data_home)
    state.get_slot(KEY)._trust = True
    writer = getattr(state, chat_trust_restart._WRITER_ATTR)
    names = [f"chat-7-{n:03d}".ljust(width, "p") for n in range(pending)]
    entries = [HeldMode(k, "trust", f"dashboard:{k}", True) for k in [*names, KEY]]
    chat_trust_restart._set_pending(state, frozenset(entries))
    sized = _count_sizing(monkeypatch)
    with writer.commit:
        held = chat_trust_restart._held_or_pending(state, writer)
    # The live modes, and each pending entry of a chat that holds none: the live chat's own wins.
    assert held == chat_trust_restart._held_now(state) | frozenset(entries[:-1]) and sized == []


class _Died(BaseException):
    """The process dies: nothing after this point runs, and no shutdown save."""


# Where the process dies in the start that skips the chat, and what the disk then holds for it.
CRASHES = {
    "before-the-entry-is-saved": "trust",  # the last record, untouched: that start never ended
    "as-the-restore-ends": "normal",
    "the-disk-refuses-the-write": None,  # no record at all
}


@pytest.mark.parametrize("damage", list(DAMAGE))
@pytest.mark.parametrize("crash", list(CRASHES))
async def test_a_crash_at_any_point_never_gives_a_skipped_chat_its_trust_back(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, crash: str, damage: str
) -> None:
    path = await _started_holding(data_home, "trust")
    good = path.read_bytes()
    path.write_bytes(good.replace(*DAMAGE[damage], 1))

    with monkeypatch.context() as patch:
        if crash == "before-the-entry-is-saved":
            patch.setattr(chat_trust_restart, "record_acknowledged", MagicMock(side_effect=_Died))
            with pytest.raises(_Died):
                await _start(data_home)
        else:
            if crash == "the-disk-refuses-the-write":
                patch.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
            # No ``_stop``: the process dies right after the restore, before any later write.
            assert (await _start(data_home)).get_slot(KEY) is None

    on_disk = [(e["key"], e["mode"], e["own_pick"]) for e in _entries(data_home)]
    assert (
        on_disk
        == {
            "trust": [(KEY, "trust", False)],
            "normal": [(KEY, "normal", True)],
            None: [],
        }[CRASHES[crash]]
    )
    if crash == "before-the-entry-is-saved":
        # The file is as damaged as it was: the next start skips the chat again and saves.
        assert (await _start(data_home)).get_slot(KEY) is None
        assert [(e["mode"], e["own_pick"]) for e in _entries(data_home)] == [("normal", True)]
    path.write_bytes(good)

    slot = (await _start(data_home)).get_slot(KEY)

    marked = crash != "the-disk-refuses-the-write"  # no record: a chat with no entry, as on main
    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, marked)


async def _skipped_then_died_before_the_move(data_home: Path, monkeypatch, damage: str, during):
    """Blind check 3's steps: a Trust chat is skipped at a start that owes a one-time move to
    Trust on all chats and dies before it, with *during* landing while the chat's entry is
    saved. The file is then repaired. Returns the chat after the next start."""
    path = await _started_holding(data_home, "trust")
    good = path.read_bytes()
    path.write_bytes(good.replace(*DAMAGE[damage], 1))
    assert yolo_migration.mark("test")
    with monkeypatch.context() as patch:
        during(patch)
        patch.setattr(yolo_migration, "apply_pending", MagicMock(side_effect=_Died))
        with pytest.raises(_Died):
            await _start(data_home)
    path.write_bytes(good)
    return (await _start(data_home)).get_slot(KEY)


@pytest.mark.parametrize("damage", list(DAMAGE))
async def test_pick_on_other_chat_during_save_then_crash_then_move(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    save = chat_trust_restart._save_skipped

    def pick_lands_first(state, *rest) -> None:
        # As an owner pick on ANOTHER chat that lands while the restore awaits this hop.
        chat_trust_restart.note_mode_pick(state, SimpleNamespace(key="chat-2-other"))
        save(state, *rest)

    def during(patch: pytest.MonkeyPatch) -> None:
        patch.setattr(chat_trust_restart, "_save_skipped", pick_lands_first)

    slot = await _skipped_then_died_before_the_move(data_home, monkeypatch, damage, during)

    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, True)


@pytest.mark.parametrize("damage", list(DAMAGE))
async def test_disk_refuses_then_crash_before_move_then_move(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, damage: str
) -> None:
    """A stated limit, pinned on purpose: no code can keep a mark the disk refuses. The
    refusal names the chat, which comes back as a chat with no entry: the move reaches it."""

    def during(patch: pytest.MonkeyPatch) -> None:
        patch.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)

    with caplog.at_level(logging.WARNING, logger=chat_trust_restart.logger.name):
        slot = await _skipped_then_died_before_the_move(data_home, monkeypatch, damage, during)

    named = [r.args for r in caplog.records if "Could not save the Normal entry" in r.getMessage()]
    assert named == [(1, KEY)] and (slot._trust, slot._mode_own_pick) == (True, False)


def _pick(state, save: bool, **change: bool) -> None:
    """A pick on the OTHER chat, as ``apply_approval_mode`` makes it; *save*: it widens."""
    other = state.get_slot(OTHER)
    chat_trust_restart.note_mode_pick(state, other)
    saved = chat_trust_restart.propose(state, [other], "trust", owner_set=True) if save else None
    for name, value in change.items():
        setattr(other, name, value)
    if saved is not None:
        saved()


# What lands between the failed save and its cleanup, and the chat after a crash right there,
# a repair and an owed one-time move: Normal and marked while its entry is on disk.
KEPT, LOST = (False, True), (True, False)
GAP = {
    "nothing": (lambda state: None, KEPT),
    "a-pick-that-moves-no-mode": (lambda state: _pick(state, False, _mode_own_pick=True), KEPT),
    "a-widening-pick-as-the-move-makes-it": (lambda s: _pick(s, True, _trust_owner_set=True), KEPT),
    # Main's own rule removes the whole record at once (see the parity test below).
    "trust-turned-off": (lambda state: _pick(state, False, _trust=False), LOST),
}


@pytest.mark.parametrize("damage", [*DAMAGE, "twin"])
@pytest.mark.parametrize("lands", list(GAP))
async def test_a_record_written_after_a_failed_save_stays_as_main_keeps_its_twins(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, lands: str, damage: str
) -> None:
    """The save of a skipped chat's entry fails, a write from another path then commits, and
    something lands before the cleanup takes its lock. The cleanup leaves that record alone,
    whatever landed. ``twin``: a healthy chat with its own Normal and no failed save, through
    the same events; it passes on main, and the skipped chat ends as it does."""
    (event, after), gap = GAP[lands], [True]
    twin = damage == "twin"
    path = await _started_beside_a_trust_chat(data_home, "normal-own-pick" if twin else "trust")
    good = path.read_bytes()

    save = chat_trust_restart.record_acknowledged

    def failed_then_a_write_lands(state) -> bool:
        if not gap:
            return save(state)  # a pick's own save, later
        gap.clear()
        assert chat_trust_restart.record(state)  # the timer's write, after the failed save
        event(state)
        return False  # the save itself failed and wrote nothing

    if twin:
        failed_then_a_write_lands(await _start(data_home))
    else:
        path.write_bytes(good.replace(*DAMAGE[damage], 1))
        with monkeypatch.context() as patch:
            patch.setattr(chat_trust_restart, "record_acknowledged", failed_then_a_write_lands)
            assert (await _start(data_home)).get_slot(KEY) is None
    # The process dies here: no later write.
    on_disk = {(e["key"], e["mode"], e["own_pick"]) for e in _entries(data_home)}
    assert ((KEY, "normal", True) in on_disk) is (after == KEPT)
    path.write_bytes(good)
    assert yolo_migration.mark("test")

    slot = (await _start(data_home)).get_slot(KEY)

    assert (slot._trust, slot._mode_own_pick) == after


# What is on disk when the save fails, and what the cleanup then leaves for the skipped chat.
SAVE_FAILS = {
    "after-a-flush-in-the-boot-window": None,  # that record holds the old Trust: removed
    "with-no-signing-key": None,  # the write path removed the record and told nobody
    "as-the-sync-fails-after-the-rename": None,  # the record is gone, ``written`` not cleared yet
    "and-the-unlink-is-refused-too": "trust",  # a stated limit: the last record stays
}


@pytest.mark.parametrize("case", list(SAVE_FAILS))
async def test_a_failed_save_leaves_no_record_that_holds_the_skipped_chats_old_mode(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    path = await _started_beside_a_trust_chat(data_home, "trust")
    path.write_bytes(path.read_bytes().replace(*DAMAGE["row"], 1))
    save, entries = chat_trust_restart.record_acknowledged, chat_trust_restart._skipped_entries

    def flush_lands_first(state, held):
        # Before the skipped chats' entries replace their old ones, a flush finds another
        # chat's entry changed and writes: a record of this start that holds the old Trust.
        state.get_slot(OTHER)._trust_owner_set = True
        assert chat_trust_restart.record(state)
        assert (KEY, "trust") in {(e["key"], e["mode"]) for e in _entries(data_home)}
        return entries(state, held)

    def fails(state) -> bool:
        if case == "with-no-signing-key":
            with monkeypatch.context() as no_key:
                no_key.setattr(kept_grants, "_mac_key", lambda: None)
                return save(state)
        if case == "as-the-sync-fails-after-the-rename":
            assert chat_trust_restart.record(state)
            _record(data_home).unlink()
        return False

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(chat_trust_restart, "record_acknowledged", fails)
        if case == "after-a-flush-in-the-boot-window":
            patch.setattr(chat_trust_restart, "_skipped_entries", flush_lands_first)
        if case == "and-the-unlink-is-refused-too":
            patch.setattr(kept_grants, "remove_record", lambda name: False)
        assert (await _start(data_home)).get_slot(KEY) is None

    assert [e["mode"] for e in _entries(data_home) if e["key"] == KEY] == [
        mode for mode in [SAVE_FAILS[case]] if mode
    ]
    named = [r.args for r in caplog.records if "Could not save the Normal entry" in r.getMessage()]
    assert named == ([] if case == "as-the-sync-fails-after-the-rename" else [(1, KEY)])


@pytest.mark.parametrize("chat", ["twin", "skipped"])
async def test_an_entry_this_release_cannot_read_stays_on_disk_as_it_does_on_main(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, chat: str
) -> None:
    """The one entry the disk can hold that the writer does not know of: a mode of a later
    release. No start of this release gives it back. A healthy ``twin`` leaves the record as
    it is (this case passes on main), and so does a skipped chat whose save fails."""
    path = await _started_beside_a_trust_chat(data_home, "trust")
    body = json.loads(_record(data_home).read_text())["body"]
    next(e for e in body["chats"] if e["key"] == KEY)["mode"] = "a-later-mode"
    always = {"lock": threading.Lock(), "still": lambda: True}
    assert kept_grants.commit_then_publish(
        kept_grants.CHATS_RECORD, "chats", lambda: body, **always
    )
    if chat == "skipped":
        path.write_bytes(path.read_bytes().replace(*DAMAGE["row"], 1))
        monkeypatch.setattr(chat_trust_restart, "record_acknowledged", lambda state: False)

    state = await _start(data_home)

    assert (state.get_slot(KEY) is None) is (chat == "skipped") and state.get_slot(OTHER)._trust
    assert {(e["key"], e["mode"]) for e in _entries(data_home)} == {
        (KEY, "a-later-mode"),
        (OTHER, "trust"),
    }


async def test_a_pick_during_the_restore_keeps_a_place_for_a_chat_the_last_record_held(
    data_home: Path,
) -> None:
    await _started_holding(data_home, "trust")
    _new_process()
    state = _make_state(data_home / "sessions")
    assert [entry.key for entry in await asyncio.to_thread(chat_trust_restart.arm, state)] == [KEY]
    # Before the restore ends, a pick on any chat empties the record's unresolved entries.
    chat_trust_restart.note_mode_pick(state, SimpleNamespace(key="chat-2-other"))

    for n in range(chat_trust_restart._SKIPPED_CAP):
        chat_trust_restart.note_restore_skipped(state, f"chat-3-{n}")
    chat_trust_restart.note_restore_skipped(state, KEY)

    assert KEY in getattr(state, chat_trust_restart._SKIPPED_ATTR)
    assert getattr(state, chat_trust_restart._SKIPPED_LEFT_ATTR, 0) == 0


# What the chat is at the second start, and what it held at the first.
PARITY = {
    "healthy": "normal-own-pick",
    "skipped": "normal-own-pick",
    "skipped-after-trust": "trust",
}


@pytest.mark.parametrize("chat", list(PARITY))
async def test_a_record_main_removes_ends_a_skipped_chat_as_it_ends_a_healthy_one(
    data_home: Path, chat: str
) -> None:
    """Parity with main, pinned on purpose (from blind check 4). Trust turned off on ANOTHER
    chat removes the whole record until its rewrite 50 ms later: main's own rule, fewer modes
    after a crash and never more. A crash in between leaves no entry for any chat. A healthy
    chat then loses its own pick of Normal (the ``healthy`` case passes on main too), and a
    skipped chat loses its kept entry the same way: an owed one-time move reaches both."""
    path = await _started_beside_a_trust_chat(data_home, PARITY[chat])
    good = path.read_bytes()
    if chat != "healthy":
        path.write_bytes(good.replace(*DAMAGE["row"], 1))

    state = await _start(data_home)

    assert (state.get_slot(KEY) is None) is (chat != "healthy")
    assert (KEY, "normal", True) in [
        (e["key"], e["mode"], e["own_pick"]) for e in _entries(data_home)
    ]
    other = state.get_slot(OTHER)
    chat_trust_restart.note_mode_pick(state, other)
    other._trust = False
    assert not _record(data_home).exists()
    # The process dies here, before the rewrite. The file is repaired; a one-time move is owed.
    path.write_bytes(good)
    assert yolo_migration.mark("test")

    slot = (await _start(data_home)).get_slot(KEY)

    assert (slot._trust, slot._mode_own_pick) == (True, False)


@pytest.mark.parametrize("mode", ["trust", "normal-own-pick"])
async def test_a_first_line_read_error_that_passes_leaves_the_chat_as_main_does(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    """Not damage, so not a skip (this passes on main too): the chat is left out of that
    start with no warning and no kept entry, and comes back as a chat with no entry."""
    await _started_holding(data_home, mode)
    real = ConversationLog._read_metadata_state

    def state_of(log: ConversationLog, key: str) -> tuple[dict, str]:
        return ({}, METADATA_LINE_TRANSIENT) if KEY in key else real(log, key)

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(ConversationLog, "_read_metadata_state", state_of)
        state = await _start(data_home)
        assert state.get_slot(KEY) is None
        assert KEY not in getattr(state, "_chat_trust_skipped", ())
        assert [r for r in caplog.records if "skipped" in r.getMessage()] == []
        await _stop(state)
    assert _entries(data_home) == []

    slot = (await _start(data_home)).get_slot(KEY)

    assert (slot._trust, slot._trust_reads, slot._mode_own_pick) == (False, False, False)


async def test_an_entry_that_does_not_fit_takes_no_room_from_a_later_one(data_home: Path) -> None:
    state = await _start(data_home)
    state.get_slot(KEY)._trust = True
    writer = getattr(state, chat_trust_restart._WRITER_ATTR)

    def entry(key: str) -> HeldMode:
        return HeldMode(key, "normal", f"dashboard:{key}", True, own_pick=True)

    def size(*entries: HeldMode) -> int:
        return len(json.dumps(chat_trust_restart._chats_body(frozenset(entries))))

    small = entry("chat-9-small")
    room = kept_grants._MAX_RECORD_BYTES * 7 // 8 - size(*chat_trust_restart._held_now(state))
    each = size(entry("chat-8-000".ljust(220, "f")))
    fill = [entry(f"chat-8-{n:03d}".ljust(220, "f")) for n in range((room - size(small)) // each)]
    # The record is full: this one is larger than the room the others left, the last is not.
    wide = entry("chat-8-wide".ljust(220 + each, "w"))
    assert size(small) <= room - len(fill) * each < size(wide)
    chat_trust_restart._set_pending(state, frozenset(), skipped=(*fill, wide, small))

    with writer.commit:
        held = chat_trust_restart._held_or_pending(state, writer)

    assert {wide} == {*fill, wide, small} - held
    assert size(*held) <= kept_grants._MAX_RECORD_BYTES * 7 // 8


@pytest.mark.parametrize("mode", MODES[:4])
async def test_a_chat_that_was_not_skipped_keeps_its_mode_and_its_entry(
    data_home: Path, mode: str
) -> None:
    await _started_holding(data_home, mode)
    before = _entries(data_home)

    state = await _start(data_home)
    await _stop(state)

    assert _entries(data_home) == before and [e["key"] for e in before] == [KEY]
    slot = state.get_slot(KEY)
    assert slot._trust is (mode == "trust") and slot._trust_reads is (mode == "trust_reads")
    assert slot._mode_own_pick is (mode == "normal-own-pick")
    assert (effective_session_key(slot) in approve_for_me_keys(state)) is (mode == "approve_for_me")

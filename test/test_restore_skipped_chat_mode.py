"""A chat the restore skipped comes back in Normal, kept as the owner's own pick, whatever
it held: no start moves it to a looser mode before the owner presses one."""

from __future__ import annotations

import asyncio
import json
import logging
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

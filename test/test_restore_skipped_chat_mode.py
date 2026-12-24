"""A chat the restore skipped comes back in Normal, kept as the owner's own pick, whatever
it held: no start moves it to a looser mode before the owner presses one."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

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

from kiro_crew import kept_grants
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import yolo_migration
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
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


# Minted keys fill the count cap; under long keys the record's size stops the entries.
@pytest.mark.parametrize(("width", "healthy", "skipped"), [(20, 1, 300), (220, 240, 256)])
async def test_many_skipped_chats_leave_a_record_the_next_start_reads(
    data_home: Path, width: int, healthy: int, skipped: int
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

    for _ in range(2):  # the second start reads the record the first one wrote
        state = await _start(data_home)
        await _stop(state)
        assert [name for name in good if state.get_slot(name)._trust is not True] == []
        assert _record(data_home).stat().st_size < kept_grants._MAX_RECORD_BYTES
        modes = {entry["key"]: entry["mode"] for entry in _entries(data_home)}
        assert modes[last] == "normal" and all(modes[name] == "trust" for name in good)
        added = sorted(key for key in modes if key in bad)
        assert added == bad[: len(added)] and 0 < len(added) < skipped
        if width == 20:
            assert len(added) == chat_trust_restart._SKIPPED_CAP - 1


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

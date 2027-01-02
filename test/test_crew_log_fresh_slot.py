"""A slot whose key this process minted takes the store's empty answer without listing it.

``_slot_predecessor_store`` lists the crew log store for a slot's units before its
first claim. A key this process minted new (a new chat, or a session an agent or a
work dispatch created) has none, so its first read takes the answer the listing gives
for an empty store; every other slot, and every later read, lists as before.
"""

from __future__ import annotations

import asyncio
import unittest.mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_app_with_agent_routes, _make_state
from test_crew_log_previous_latch import PREDECESSOR, SLOT, _Sessions
from test_crew_log_previous_latch import _store as crew_store  # noqa: F401 -- fixture

from kiro_crew import fabric_slot_directory as slot_directory_fabric
from kiro_crew.crew_log import session_tree
from kiro_crew.crew_log.store_paths import crew_log_root
from kiro_crew.dashboard import chat_runner, create_rate_limit
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_runner import _slot_predecessor_store
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.state_parts import slot_directory

#: The fresh-slot mark is the runtime fabric's: it runs only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _recording():
    calls: list[str] = []
    real = chat_runner.crew_log_emit.slot_previous_store

    def record(slot: str):
        calls.append(slot)
        return real(slot)

    return calls, unittest.mock.patch.object(
        chat_runner.crew_log_emit, "slot_previous_store", record
    )


def _marked() -> _ChatSlot:
    slot = _ChatSlot(SLOT)
    slot._crew_log_fresh = True
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("mapped", ["", PREDECESSOR])
async def test_a_marked_slot_answers_what_the_read_answers_for_an_empty_store(
    crew_store, mapped  # noqa: F811
):
    calls, patch = _recording()
    with patch:
        read = await _slot_predecessor_store(_Sessions(mapped), _ChatSlot(SLOT), SLOT)
        assert calls == [SLOT], "the unmarked slot did not read"
        calls.clear()
        skipped = await _slot_predecessor_store(_Sessions(mapped), _marked(), SLOT)

    assert calls == [], "the marked slot listed the store"
    assert skipped == read
    assert (skipped.sid, skipped.undecided, skipped.from_mapping) == (
        read.sid,
        read.undecided,
        read.from_mapping,
    )


@pytest.mark.asyncio
async def test_the_mark_is_spent_by_the_first_read_so_a_retry_after_a_failed_open_reads(
    crew_store,  # noqa: F811
):
    slot = _marked()
    calls, patch = _recording()
    with patch:
        await _slot_predecessor_store(_Sessions(""), slot, SLOT)
        # The first open failed: nothing recorded on the slot, so the next claim asks again.
        await _slot_predecessor_store(_Sessions(""), slot, SLOT)

    assert slot._crew_log_fresh is False
    assert calls == [SLOT]


@pytest.mark.asyncio
async def test_a_second_claim_after_an_open_answers_from_the_slot_s_own_record(
    crew_store,  # noqa: F811
):
    slot = _marked()
    calls, patch = _recording()
    with patch:
        await _slot_predecessor_store(_Sessions(""), slot, SLOT)
        slot._crew_log_opened_sid = "sid-opened"
        again = await _slot_predecessor_store(_Sessions(PREDECESSOR), slot, SLOT)

    assert calls == []
    assert (again.sid, again.undecided) == ("", False)


def test_only_a_minted_key_is_marked(tmp_path):
    state = _make_state(tmp_path)

    with slot_directory_fabric.fresh_scope():
        minted = state.get_or_create_slot(None)
    unflagged = state.get_or_create_slot(None)
    # Revive, restore and channel-born slots pass the key they were given.
    with slot_directory_fabric.fresh_scope():
        given = state.get_or_create_slot("chat-7-1700000000")

    assert (minted._crew_log_fresh, unflagged._crew_log_fresh, given._crew_log_fresh) == (
        True,
        False,
        False,
    )


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_the_mint_scope_marks_a_slot_only_with_the_switch_on(tmp_path, monkeypatch, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)

    with slot_directory.mint_scope():
        asked = slot_directory_fabric.fresh_requested()

    assert asked is (fabric == "1")
    assert slot_directory_fabric.fresh_requested() is False


def _record_creates(state) -> list[tuple[str, bool]]:
    """Every slot ``get_or_create_slot`` returns, with its mark as it is handed back."""
    made: list[tuple[str, bool]] = []
    real = state.get_or_create_slot

    def recording(*args, **kwargs):
        slot = real(*args, **kwargs)
        made.append((slot.key, slot._crew_log_fresh))
        return slot

    state.get_or_create_slot = recording
    return made


@pytest.mark.asyncio
async def test_the_new_chat_create_route_marks_its_slot(tmp_path):
    state = _make_state(tmp_path / "sessions")
    made = _record_creates(state)
    async with TestClient(TestServer(_make_app_with_agent_routes(state))) as client:
        resp = await client.post("/api/chat/slots", json={})
        assert resp.status == 200, await resp.text()
        key = (await resp.json())["key"]
    assert (key, True) in made


@pytest.mark.asyncio
async def test_a_send_that_creates_its_slot_marks_it(tmp_path):
    state = _make_state(tmp_path / "sessions")
    made = _record_creates(state)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat", json={"message": "hello"})
        await resp.read()
    minted = [entry for entry in made if entry[0].startswith("chat-")]
    assert minted and all(fresh is True for _, fresh in minted), made


@pytest.mark.asyncio
async def test_a_fork_does_not_mark_its_child(tmp_path):
    state = _make_state(tmp_path / "sessions")
    parent = state.get_or_create_slot("parent")
    parent.append("user", "hello")
    parent.append("assistant", "hi")
    made = _record_creates(state)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{parent.key}/fork", json={})
        assert resp.status == 200, await resp.text()
    children = [entry for entry in made if entry[0] != parent.key]
    assert children and all(fresh is False for _, fresh in children), made


def test_a_session_an_agent_creates_is_marked(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    create_rate_limit.reset_for_tests()
    try:
        state = _make_state(tmp_path)
        caller = state.get_or_create_slot("chat-1")
        made = asyncio.run(sc.create_session(state, caller_session_key=slot_history_key(caller)))
    finally:
        create_rate_limit.reset_for_tests()
    assert state.get_slot(made["target"])._crew_log_fresh is True
    assert caller._crew_log_fresh is False


def test_a_repeated_key_names_the_old_head_for_one_unit_then_reads_undecided(
    crew_store,  # noqa: F811
):
    """The accepted limit: a restart and a backward clock step repeat a minted key whose
    old units are still on disk. The marked slot's first unit states it starts the chain."""
    crew_store("sid-old-start")
    crew_store("sid-old-next", previous="sid-old-start")

    crew_store("sid-new-start")  # previous_none, what the skip's answer writes
    # One unit of the new chat: two uncited units, only the old head records an edge.
    assert session_tree.slot_chain_head(SLOT) == session_tree.SlotHead(
        sid="sid-old-next", decided=True, complete=True
    )

    crew_store("sid-new-next", previous="sid-new-start")
    # Its second unit: two uncited units both record an edge, and the read refuses.
    assert session_tree.slot_chain_head(SLOT) == session_tree.UNDECIDED


@pytest.mark.asyncio
async def test_an_unreadable_unit_of_another_slot_leaves_a_marked_slot_decided(
    crew_store,  # noqa: F811
):
    """The one answer the skip changes: a unit the listing cannot prove refuses the read
    for every slot, while a marked slot does not list and states it starts its chain,
    which is true of a key this process minted."""
    crew_store("sid-other", slot="chat-other")
    pending = crew_log_root("session") / "sid-pending-unit"
    pending.mkdir()
    (pending / "log.jsonl").write_text('not-json\n{"e":1}\n', encoding="utf-8")

    unmarked = await _slot_predecessor_store(_Sessions(""), _ChatSlot(SLOT), SLOT)
    marked = await _slot_predecessor_store(_Sessions(""), _marked(), SLOT)

    assert unmarked.undecided is True
    assert (marked.sid, marked.undecided) == ("", False)


async def _prefetch_then_admission(slot, *, at_admission: str):
    """The eager prefetch's read and latch, then turn admission's read and latch."""
    first = await _slot_predecessor_store(_Sessions(""), slot, SLOT)
    slot.latch_crew_log_previous(
        first.sid, undecided=first.undecided, from_mapping=first.from_mapping
    )
    second = await _slot_predecessor_store(_Sessions(at_admission), slot, SLOT)
    slot.latch_crew_log_previous(
        second.sid, undecided=second.undecided, from_mapping=second.from_mapping
    )
    return slot.take_crew_log_previous(now_writing="sid-the-turn-opens", replay_pending=False)


@pytest.mark.asyncio
async def test_after_the_prefetch_took_the_mark_turn_admission_lists_nothing(
    crew_store,  # noqa: F811
):
    calls, patch = _recording()
    with patch:
        await _prefetch_then_admission(_marked(), at_admission="sid-the-prefetch-opened")

    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("at_admission", ["", "sid-the-prefetch-opened"])
async def test_the_answer_recorded_is_the_one_the_listing_would_record(
    crew_store, at_admission  # noqa: F811
):
    listed_slot = _marked()
    calls, patch = _recording()
    with patch:
        first = await _slot_predecessor_store(_Sessions(""), listed_slot, SLOT)
        listed_slot.latch_crew_log_previous(
            first.sid, undecided=first.undecided, from_mapping=first.from_mapping
        )
        if hasattr(type(listed_slot), "_crew_log_fresh_answered"):
            listed_slot._crew_log_fresh_answered = False  # the base's path: admission lists
        second = await _slot_predecessor_store(_Sessions(at_admission), listed_slot, SLOT)
        listed_slot.latch_crew_log_previous(
            second.sid, undecided=second.undecided, from_mapping=second.from_mapping
        )
        listed = listed_slot.take_crew_log_previous(
            now_writing="sid-the-turn-opens", replay_pending=False
        )
        assert calls == [SLOT]
        calls.clear()
        skipped = await _prefetch_then_admission(_marked(), at_admission=at_admission)

    assert calls == []
    assert skipped == listed


@pytest.mark.asyncio
async def test_a_slot_never_marked_with_a_decided_latch_still_lists(crew_store):  # noqa: F811
    slot = _ChatSlot(SLOT)
    slot.latch_crew_log_previous("", undecided=False, from_mapping=False)
    calls, patch = _recording()
    with patch:
        await _slot_predecessor_store(_Sessions(""), slot, SLOT)

    assert calls == [SLOT]

"""The card store keeps room for a Bot's own change until its finished card is saved.

``dashboard.card_store_room``: the room is kept from the check before the goal write until
the card is saved or refused. A proposal that would take it is refused, what the owner does
to another card never is, and every way the change ends gives the room back.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _goal,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_member_self_apply import (  # noqa: F401 -- fixtures
    GOAL_ASK,
    OLD_GOAL,
    _allow,
    _propose,
    _run_plan,
    _Sel,
    _State,
    audit,
    owner_browser,
)

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.handlers import member_goals as goal_routes

NEW_GOAL = GOAL_ASK["params"]["long_term"]
CAP = 1_000_000
#: Free bytes the self-applied card and small proposals share, beside ``OWNER_ROOM``.
SPARE = 40_000


def _record() -> dict[str, Any]:
    return member_goals.read_goals(_slug(ORDINARY), ORDINARY)


def _raise_card(store: cards.CardStore, slot: str, size: int) -> dict[str, Any]:
    """A setting card of about *size* bytes, proposed in the chat *slot*."""
    params, before = {"path": "chat.verbosity", "value": "brief"}, {"value": "standard"}
    return store.propose(
        slot_key=slot,
        session_key=f"dashboard:{slot}",
        kind="setting.change",
        params=params,
        reason="x" * size,
        preview=catalog.build_preview("setting.change", params, before, {}),
        before=before,
        context={},
    )


async def _raise_and_save(store: cards.CardStore, slot: str, size: int) -> bool:
    """Propose and save as the propose route does; whether the card is there now."""
    try:
        rec = _raise_card(store, slot, size)
    except cards.CardError as exc:
        assert (exc.status, exc.code) == (429, "too_many_cards")
        return False
    try:
        await store.flush(strict=True)
    except cards.CardError:
        store.discard(rec["id"])
        return False
    return True


async def _fill(store: cards.CardStore) -> int:
    """Raise ever smaller cards in other chats until none fits; how many were kept."""
    kept = 0
    for size in (60_000, 20_000, 6_000, 1_000, 100, 1):
        while await _raise_and_save(store, f"other-{size}-{kept}", size):
            kept += 1
    return kept


def _before_the_write(patch: pytest.MonkeyPatch, act: Any) -> None:
    """Await *act* after the store was checked and before the goal changes."""
    real = goal_routes.locked_goal_write

    async def locked_goal_write(*a: Any, **kw: Any) -> Any:
        await act()
        return await real(*a, **kw)

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


@pytest.fixture
def state(tmp_path: Path, audit: _Sel, monkeypatch) -> _State:  # noqa: F811
    """A Bot that may change its goal, and a card store that is almost full."""
    monkeypatch.setattr(cards, "STORE_FILE_MAX", CAP)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    store = state._change_card_store

    async def almost_fill() -> None:
        store._store_key()
        i = 0
        while (left := CAP - 262_144 - SPARE - len(store.serialize().encode())) > 3_000:
            _raise_card(store, f"old-{i}", min(left - 2_000, 60_000))
            i += 1
        await store.flush(strict=True)

    asyncio.run(almost_fill())
    return state


def _after_restart(tmp_path: Path, card_id: str) -> dict[str, Any]:
    store = cards.CardStore(tmp_path / "cards.json")
    asyncio.run(store.warm())
    return store.get(card_id)


def test_proposals_between_the_check_and_the_write_leave_the_card_its_undo(
    state: _State, tmp_path: Path, monkeypatch, owner_browser  # noqa: F811
) -> None:
    store = state._change_card_store
    kept: list[int] = []

    async def fill() -> None:
        kept.append(await _fill(store))

    with monkeypatch.context() as patch:
        _before_the_write(patch, fill)
        status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "applied"), body
    assert body["self_applied"] is True and _goal(_record()) == NEW_GOAL
    assert kept[0] > 0  # what still fits beside the kept room is not refused
    for rec in (store.get(body["id"]), _after_restart(tmp_path, body["id"])):
        assert rec["status"] == "applied" and rec["plan"]["undo"] and not rec["error"]
    # The room is given back: the next proposal may use it.
    assert asyncio.run(_raise_and_save(store, "later", 60_000))
    assert _run_plan(state, body["id"], "undo") == [200]
    assert _goal(_record()) == OLD_GOAL


def test_what_the_owner_does_meanwhile_is_never_refused(state: _State, monkeypatch) -> None:
    store = state._change_card_store
    declined, applied = list(store._cards.values())[:2]

    async def owner() -> None:
        await _fill(store)
        store.cancel(declined, revision=1)
        await store.flush(strict=True)
        store.begin_step(applied, revision=1, op="apply", index=0)
        await store.flush(strict=True)
        store.record_success(applied, op="apply", index=0, evidence={"ok": True})
        after = {"value": "y" * 60_000}
        store.complete_apply(applied, after=after, undo=applied["plan"]["apply"], undo_reason=None)
        await store.flush(strict=True)
        store.begin_step(applied, revision=1, op="undo", index=0)
        store.record_success(applied, op="undo", index=0, evidence={"ok": True})
        store.complete_undo(applied)
        await store.flush(strict=True)

    _before_the_write(monkeypatch, owner)
    status, body = _propose(state, GOAL_ASK)
    assert (declined["status"], applied["status"]) == ("cancelled", "undone")
    assert (status, body.get("self_applied")) == (200, True), body
    assert body["plan"]["undo"]


@pytest.mark.parametrize("lost", ["taken", "save-failed"])
def test_a_goal_does_not_change_once_the_kept_room_is_gone(
    state: _State, tmp_path: Path, monkeypatch, lost: str
) -> None:
    store = state._change_card_store
    grown = list(store._cards.values())[:6]
    real = cards._write_locked

    def full(*_a: Any) -> None:
        raise OSError("disk full")

    async def lose() -> None:
        if lost == "taken":
            for rec in grown:
                store.add_result_data(rec["id"], "x", {"v": "y" * 50_000})
            await store.flush(strict=True)
            return
        monkeypatch.setattr(cards, "_write_locked", full)
        store.cancel(grown[0], revision=1)
        await store.flush()
        monkeypatch.setattr(cards, "_write_locked", real)

    _before_the_write(monkeypatch, lose)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "pending"), body
    assert _goal(_record()) == OLD_GOAL
    assert _after_restart(tmp_path, body["id"])["status"] == "pending"
    assert store.room._kept == {}


def _refused(patch: pytest.MonkeyPatch) -> None:
    async def locked_goal_write(*_a: Any, **_kw: Any) -> Any:
        raise member_goals.GoalError("goal_not_found", "no such goal")

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


def _broken(patch: pytest.MonkeyPatch) -> None:
    async def locked_goal_write(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("broken")

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


def _cancelled(patch: pytest.MonkeyPatch) -> None:
    async def locked_goal_write(*_a: Any, **_kw: Any) -> Any:
        raise asyncio.CancelledError

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


def _cancelled_after_the_write(patch: pytest.MonkeyPatch) -> None:
    real = goal_routes.locked_goal_write

    async def locked_goal_write(*a: Any, **kw: Any) -> Any:
        await real(*a, **kw)
        raise asyncio.CancelledError

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


def _finished_card_not_saved(patch: pytest.MonkeyPatch) -> None:
    real = goal_routes.locked_goal_write

    def full(*_a: Any) -> None:
        raise OSError("disk full")

    async def locked_goal_write(*a: Any, **kw: Any) -> Any:
        out = await real(*a, **kw)
        patch.setattr(cards, "_write_locked", full)
        return out

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)


@pytest.mark.parametrize(
    "end", [_refused, _broken, _cancelled, _cancelled_after_the_write, _finished_card_not_saved]
)
def test_every_other_end_gives_the_room_back(state: _State, monkeypatch, end) -> None:
    from kiro_crew.dashboard import card_store_room as room_mod

    store = state._change_card_store
    held: list[str] = []
    real = room_mod.StoreRoom.keep

    def keep(self: Any, card_id: str, **kw: Any) -> bool:
        held.append(card_id)
        return real(self, card_id, **kw)

    monkeypatch.setattr(room_mod.StoreRoom, "keep", keep)
    with pytest.MonkeyPatch.context() as patch:
        end(patch)
        with contextlib.suppress(BaseException):
            _propose(state, GOAL_ASK)
    assert len(held) == 1 and store.room._kept == {}
    assert asyncio.run(_raise_and_save(store, "later", 60_000))


def test_two_changes_at_once_each_keep_their_own_room() -> None:
    from kiro_crew.dashboard import card_store_room as room_mod

    room = room_mod.StoreRoom()
    cap = room_mod.OWNER_ROOM + 1_000
    assert room.keep("cc_a", size=100, seq=0, need=400, cap=cap)
    assert not room.keep("cc_b", size=100, seq=0, need=600, cap=cap)
    assert room.keep("cc_b", size=100, seq=0, need=400, cap=cap)
    assert not room.fits({"text": "x" * 200}, 1)
    room.release("cc_b")
    assert room.fits({"text": "x" * 200}, 1)
    assert not room.fits({"text": "x" * 200}, 2)  # the first one counts before its save
    room.release("cc_a")
    assert room.fits({"text": "x" * 10_000}, 3)


def test_with_no_room_kept_nothing_is_measured(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.dashboard import card_store_room as room_mod

    room = room_mod.StoreRoom()

    def measured(*_a: Any, **_kw: Any) -> str:
        raise AssertionError("measured")

    with monkeypatch.context() as patch:
        patch.setattr(room_mod.json, "dumps", measured)
        assert room.fits({"text": "x"}, 1)
    # No file is there to measure, and the write did not make one.
    asyncio.run(room.write(lambda _path, _text: None, tmp_path / "none.json", "{}", 1))
    assert room.intact and room._added == []


def test_a_save_that_began_before_the_measure_does_not_replace_it(tmp_path: Path) -> None:
    from kiro_crew.dashboard import card_store_room as room_mod

    room = room_mod.StoreRoom()
    assert room.keep("cc_a", size=900, seq=5, need=50, cap=room_mod.OWNER_ROOM + 1_000)
    asyncio.run(room.write(lambda _path, _text: None, tmp_path / "none.json", "{}", 4))
    assert not room.fits({"text": "x"}, 6)
    asyncio.run(room.write(lambda _path, _text: None, tmp_path / "none.json", "{}", 6))
    assert room.fits({"text": "x"}, 7)


def test_room_given_back_counts_at_once_for_the_other_change(tmp_path: Path) -> None:
    from kiro_crew.dashboard import card_store_room as room_mod

    def full(*_a: Any) -> None:
        raise OSError("disk full")

    room = room_mod.StoreRoom()
    path, cap = tmp_path / "none.json", room_mod.OWNER_ROOM + 1_000
    assert room.keep("cc_a", size=0, seq=0, need=400, cap=cap)
    assert room.keep("cc_b", size=0, seq=0, need=400, cap=cap)
    asyncio.run(room.write(lambda _path, _text: None, path, "x" * (cap - 500), 1))
    assert not room.intact
    room.release("cc_a")
    assert room.intact
    # A failed save is another matter: only the next save that works ends it.
    with pytest.raises(OSError):
        asyncio.run(room.write(full, path, "{}", 2))
    room.release("cc_a")
    assert not room.intact
    asyncio.run(room.write(lambda _path, _text: None, path, "{}", 3))
    assert room.intact


@pytest.mark.parametrize("kept", [False, True])
def test_text_that_cannot_be_saved_is_refused_by_the_save(state: _State, kept: bool) -> None:
    """The refusal a caller already rolls back, also while room is kept."""
    store = state._change_card_store
    if kept:
        assert store.room.keep("cc_a", size=0, seq=0, need=1, cap=cards.STORE_FILE_MAX)
    _raise_card(store, "bad \ud800", 1)
    with pytest.raises(cards.CardError) as refused:
        asyncio.run(store.flush(strict=True))
    assert (refused.value.status, refused.value.code) == (503, "checkpoint_failed")


def test_a_saved_finished_card_gives_its_room_back_before_it_is_published(
    state: _State, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    store = state._change_card_store
    seen: list[dict[str, int]] = []
    real = card_routes._broadcast

    async def broadcast(st: Any, public: dict[str, Any]) -> Any:
        if public["status"] == "applied":
            seen.append(dict(store.room._kept))
        return await real(st, public)

    monkeypatch.setattr(card_routes, "_broadcast", broadcast)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("self_applied")) == (200, True), body
    assert seen == [{}]


def test_a_proposal_that_replaces_a_larger_card_takes_no_room(state: _State, monkeypatch) -> None:
    store = state._change_card_store
    oldest = next(iter(store._cards.values()))
    store.cancel(oldest, revision=1)
    monkeypatch.setattr(cards, "MAX_STORED_CARDS", len(store._cards))
    size = len(store.serialize().encode())
    cap = size + 262_144 + 1_000
    assert store.room.keep("cc_a", size=size, seq=store.change_mark(), need=500, cap=cap)
    rec = _raise_card(store, "new", 30_000)
    assert rec["id"] in store._cards and oldest["id"] not in store._cards
    # The next card in line is still open, so nothing makes place for another one.
    with pytest.raises(cards.CardError) as refused:
        _raise_card(store, "newer", 30_000)
    assert refused.value.code == "too_many_cards"

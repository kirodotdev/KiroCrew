"""Crew's own store in the provider benchmark keeps each item's own time.

``ScratchBuiltinTarget`` writes a unit through ``ingest_instance``, which dates a row by
its session. Items of one session (or with no session id, which all fall into one) that
carry different times must still reach the store with their own times, or the store's
recency decay ranks a fact's superseded value level with its update.
"""

from __future__ import annotations

import asyncio
import sqlite3

from kiro_crew.eval.bench.item_corpus import BenchItem, ItemQuery, ItemUnit
from kiro_crew.eval.bench.target_builtin import ScratchBuiltinTarget, _instance, _stamp
from kiro_crew.eval.bench.toy_embedder import toy_embed_fn

EMBED = toy_embed_fn()
DAY = 86_400.0
T0 = 1_760_000_000.0


def _rows(target: ScratchBuiltinTarget, unit: ItemUnit) -> dict[str, str]:
    con = sqlite3.connect(target._db(unit))
    try:
        return dict(
            con.execute("SELECT text, created_at FROM episodic_memories WHERE is_deleted = 0")
        )
    finally:
        con.close()


def _drive(tmp_path, unit: ItemUnit, query: str):
    target = ScratchBuiltinTarget(tmp_path, embed_fn=EMBED)

    async def go():
        try:
            await target.prepare(unit)
            await target.write(unit, unit.items)
            return _rows(target, unit), await target.query(unit, query, 1, None)
        finally:
            await target.reset(unit)
            await target.close()

    return asyncio.run(go())


def test_items_with_no_session_keep_their_own_times(tmp_path) -> None:
    # The own-memory builder's P3 probe: a fact's update and its old value, 60 days
    # apart, both with the fact's (empty) session key.
    unit = ItemUnit(
        "own",
        (
            BenchItem(
                "default:fact:user.city", "The owner lives in Portland now.", "fact", T0 + 60 * DAY
            ),
            BenchItem(
                "default:fact:user.editor", "The owner edits code in Neovim.", "fact", T0 + 30 * DAY
            ),
            BenchItem("old0:default:fact:user.city", "The owner lives in Denver.", "fact", T0),
        ),
        (),
    )
    rows, top = _drive(tmp_path, unit, "user city owner lives")
    # Three items 30 days apart: three different dates in the store.
    assert len({created[:10] for created in rows.values()}) == len(unit.items), rows
    # The store's decay now sees the update as the newer value.
    assert [h.origin_id for h in top] == ["default:fact:user.city"]


def test_items_of_one_named_session_keep_their_own_times(tmp_path) -> None:
    unit = ItemUnit(
        "seed",
        (
            BenchItem(
                "b1", "Alice moved from Denver to Portland for a new job.", at=T0, session_id="seed"
            ),
            BenchItem(
                "b2",
                "Alice now lives in Seattle after leaving Portland.",
                at=T0 + 45 * DAY,
                session_id="seed",
            ),
        ),
        (ItemQuery("q", "Where does Alice live now?", gold_ids=("b2",)),),
    )
    rows, _ = _drive(tmp_path, unit, "Where does Alice live now?")
    assert len({created[:10] for created in rows.values()}) == len(unit.items), rows


def test_a_unit_whose_sessions_carry_one_time_each_is_written_as_before() -> None:
    # LongMemEval and LoCoMo items take their session's time: one session each, as on the pin.
    items = (
        BenchItem("t1", "first", at=T0, session_id="s1"),
        BenchItem("t2", "second", at=T0, session_id="s1"),
        BenchItem("t3", "third", at=T0 + DAY, session_id="s2"),
        BenchItem("t4", "fourth", at=T0, session_id="s1"),
    )
    inst = _instance(ItemUnit("u", items, ()), items)
    assert [(s.session_id, s.timestamp, [t.turn_id for t in s.turns]) for s in inst.sessions] == [
        ("s1", _stamp(T0), ["t1", "t2", "t4"]),
        ("s2", _stamp(T0 + DAY), ["t3"]),
    ]


def test_a_later_part_never_takes_another_sessions_id() -> None:
    items = (
        BenchItem("a", "first", at=T0, session_id="s1"),
        BenchItem("b", "a real session named like a part", at=T0, session_id="s1#1"),
        BenchItem("c", "a day later", at=T0 + DAY, session_id="s1"),
    )
    inst = _instance(ItemUnit("u", items, ()), items)
    assert [(s.session_id, [t.turn_id for t in s.turns]) for s in inst.sessions] == [
        ("s1", ["a"]),
        ("s1#1", ["b"]),
        ("s1#2", ["c"]),
    ]


def test_an_old_value_of_unknown_time_stays_in_its_sessions_first_part() -> None:
    # The own-memory builder writes 0.0 for a replaced value whose time it does not know.
    items = (
        BenchItem("cur", "current value", at=T0, session_id="s1"),
        BenchItem("old", "replaced value", at=0.0, session_id="s1"),
    )
    inst = _instance(ItemUnit("u", items, ()), items)
    assert [(s.session_id, s.timestamp, [t.turn_id for t in s.turns]) for s in inst.sessions] == [
        ("s1", _stamp(T0), ["cur", "old"]),
    ]


def test_an_undated_item_stays_in_its_sessions_first_part() -> None:
    items = (
        BenchItem("a", "dated", at=T0, session_id="s1"),
        BenchItem("b", "undated", at=None, session_id="s1"),
        BenchItem("c", "no time at all", at=None),
        BenchItem("d", "also none", at=None),
    )
    inst = _instance(ItemUnit("u", items, ()), items)
    assert [(s.session_id, s.timestamp, [t.turn_id for t in s.turns]) for s in inst.sessions] == [
        ("s1", _stamp(T0), ["a", "b"]),
        ("s", "", ["c", "d"]),
    ]

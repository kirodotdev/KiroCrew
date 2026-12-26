"""The recency baseline returns the latest items newest first, also inside one session.

LongMemEval and LoCoMo give every turn of a session its session's time, so a session's
turns tie on ``at``. "Most recent turns" must still start from the session's last turn.
"""

from __future__ import annotations

import asyncio

from kiro_crew.eval.bench.corpus import BenchInstance, BenchQuery, BenchSession, BenchTurn
from kiro_crew.eval.bench.item_corpus import BenchItem, ItemUnit, unit_from_instance
from kiro_crew.eval.bench.target import RecencyBaseline

DAY = 86_400.0
T0 = 1_690_000_000.0


def _ask(unit: ItemUnit, k: int, as_of: float | None = None, **kw) -> list[str | None]:
    target = RecencyBaseline(**kw)

    async def go():
        await target.prepare(unit)
        await target.write(unit, unit.items)
        hits = await target.query(unit, "anything", k, as_of)
        await target.reset(unit)
        return [h.origin_id for h in hits]

    return asyncio.run(go())


def _session(sid: str, stamp: str, texts: list[str]) -> BenchSession:
    roles = ("user", "assistant")
    turns = tuple(BenchTurn(f"{sid}#{n}", sid, roles[n % 2], t, stamp) for n, t in enumerate(texts))
    return BenchSession(sid, turns, stamp)


def test_a_sessions_last_turn_is_its_most_recent() -> None:
    old = _session("s_old", "2023/05/01 (Mon) 09:00", ["I bought a bike.", "Nice, enjoy it."])
    new = _session(
        "s_new",
        "2023/05/20 (Sat) 18:30",
        ["Suggest a pasta recipe?", "Try carbonara.", "I moved to Lisbon.", "Congratulations!"],
    )
    query = BenchQuery("q", "Where did I move?", "knowledge_update", gold_turn_ids=("s_new#2",))
    unit = unit_from_instance(BenchInstance("lme-demo", (old, new), (query,)))
    got = _ask(unit, 3)
    assert got[:3] == ["s_new#3", "s_new#2", "s_new#1"], got


def test_the_budget_keeps_the_newest_turns_of_a_tied_session() -> None:
    items = tuple(BenchItem(f"t{n}", "x" * 100, at=T0, session_id="s") for n in range(5))
    assert _ask(ItemUnit("u", items, ()), 5, budget_chars=250) == ["t4", "t3"]


def test_undated_items_put_the_last_written_first() -> None:
    items = tuple(BenchItem(f"t{n}", f"note {n}") for n in range(3))
    assert _ask(ItemUnit("u", items, ()), 3) == ["t2", "t1", "t0"]


def test_distinct_times_and_as_of_rank_as_before() -> None:
    items = (
        BenchItem("b", "second", at=T0 + DAY),
        BenchItem("a", "first", at=T0),
        BenchItem("c", "third", at=T0 + 2 * DAY),
        BenchItem("u", "undated"),
    )
    unit = ItemUnit("u", items, ())
    assert _ask(unit, 4) == ["c", "b", "a", "u"]
    assert _ask(unit, 4, as_of=T0 + DAY) == ["b", "a", "u"]


def test_a_run_planned_before_the_tie_order_is_not_resumed() -> None:
    from kiro_crew.dashboard.handlers import memory_provider_bench as bench

    current = {"providers": [RecencyBaseline().info.to_dict()]}
    # A plan written while tied items kept their written order.
    planned = {"providers": [{**current["providers"][0], "version": ""}]}
    assert bench._provider_changed(current, current) == ""
    assert bench._provider_changed(planned, current) == "baseline:recency"

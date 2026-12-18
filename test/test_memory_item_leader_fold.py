"""``leader_fold`` gives the groups one ``leader_of`` call per row gives, without a call per pair."""

from __future__ import annotations

import random
from typing import Any

import numpy as np
import pytest

from kiro_crew import memory_item_identity as mii
from kiro_crew.memory_item_identity import SAME_ITEM_COSINE, Item, leader_fold, leader_of

Groups = list[tuple[Item, list[Item]]]


def _reference(items: list[Item]) -> Groups:
    """One ``leader_of`` call per row, over every leader kept so far."""
    groups: Groups = []
    for item in items:
        leader = leader_of(item, [kept for kept, _ in groups])
        if leader is None:
            groups.append((item, []))
        else:
            next(folded for kept, folded in groups if kept is leader).append(item)
    return groups


def _ids(groups: Groups) -> list[tuple[str, list[str]]]:
    return [(leader.key, [item.key for item in folded]) for leader, folded in groups]


def _unit(rng: np.random.Generator, dim: int) -> Any:
    vector = rng.standard_normal(dim)
    return vector / np.sqrt(vector @ vector)


def _at(rng: np.random.Generator, base: Any, cosine: float) -> Any:
    """A unit vector whose cosine with unit vector *base* is *cosine*."""
    other = rng.standard_normal(len(base))
    other -= (other @ base) * base
    other /= np.sqrt(other @ other)
    return cosine * base + np.sqrt(1.0 - cosine * cosine) * other


#: Cosines on both sides of the bar; four of them inside the nominate margin.
COSINES = (0.90, 0.949, 0.95 - 2e-6, 0.95 - 1e-7, 0.95 - 1e-9, 0.95 + 1e-9, 0.95 + 1e-7, 0.97, 1.0)


def _sample(seed: int, size: int) -> list[Item]:
    """Rows with near copies, equal texts, scopes, tiers, spaces, widths and odd vectors."""
    rng, pick = np.random.default_rng(seed), random.Random(seed)
    items: list[Item] = []
    for number in range(size):
        scope, tier = pick.choice([None, None, "a", "b"]), pick.choice(["rule", "rule", "findings"])
        space: Any = pick.choice(["s1", "s1", "s1", "s2", None])
        text = f"rule {seed} {number}"
        vector: Any = _unit(rng, pick.choice([8, 8, 8, 5]))
        roll = pick.random()
        arrays = [row for row in items if isinstance(row.vector, np.ndarray)]
        if roll < 0.45 and arrays:  # a near copy of an earlier row, usually in its own group
            base = pick.choice(arrays)
            unit = base.vector / np.sqrt(base.vector @ base.vector)
            vector = _at(rng, unit.astype(np.float64), pick.choice(COSINES))
            if pick.random() < 0.8:
                scope, tier, space = base.scope, base.tier, base.space
        elif roll < 0.60 and items:  # the text of an earlier row, in another case and spacing
            text = pick.choice(items).text.upper().replace(" ", "  ")
        elif roll < 0.66:
            vector = None
        shape = pick.random()
        if vector is not None and shape < 0.08:
            vector = tuple(float(value) for value in vector)  # the vector shape without numpy
        elif vector is not None and shape < 0.14:
            vector = vector.astype(np.float32)
        elif vector is not None and shape < 0.20:
            vector = vector * pick.choice([0.5, 3.0])  # not a unit vector
        taught = pick.random() < 0.12
        items.append(Item(f"k{number}", text, scope, tier, vector, space, user_taught=taught))
    return items


def test_unrelated_rows_fold_without_a_same_item_call_per_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(7)
    items = [Item(f"k{n}", f"rule {n}", None, "rule", _unit(rng, 32), "s") for n in range(300)]
    calls: list[int] = []
    real = mii.same_item
    monkeypatch.setattr(mii, "same_item", lambda a, b: calls.append(1) or real(a, b))

    groups = leader_fold(items)

    assert _ids(groups) == [(item.key, []) for item in items]
    assert not calls, f"{len(calls)} same_item calls for {len(items)} rows no two of which match"


@pytest.mark.parametrize("block", [1, 2, 3, 7, 256])
@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_the_groups_are_the_ones_a_scan_of_every_leader_gives(
    monkeypatch: pytest.MonkeyPatch, seed: int, block: int
) -> None:
    """A control: the reference is the fold's definition, so it holds on every tree."""
    monkeypatch.setattr(mii, "_FOLD_BLOCK", block, raising=False)
    items = _sample(seed, 320)

    want = _reference(items)

    assert _ids(leader_fold(items)) == _ids(want)
    assert sum(len(folded) for _, folded in want) > 40, "the sample folds too little to compare"


def test_a_vector_no_product_covers_is_compared_with_every_leader() -> None:
    stacked = getattr(mii, "_stacked", None)
    assert stacked is not None
    rng = np.random.default_rng(11)
    unit = _unit(rng, 8)
    vectors = [unit, tuple(unit), unit.astype(np.float32), unit * 3.0, None, _unit(rng, 8)]
    items = [Item(f"k{n}", f"rule {n}", None, "rule", v, "s") for n, v in enumerate(vectors)]
    items.append(Item("no-space", "rule", None, "rule", unit, None))

    placed, scanned = stacked(items)

    assert scanned == {1, 2} and sorted(placed) == [0, 3, 5]


def test_without_numpy_every_leader_is_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    items = _sample(9, 150)
    want = _reference(items)
    monkeypatch.setattr(mii, "_np", None)

    assert _ids(leader_fold(items)) == _ids(want)


def test_a_pair_inside_the_margin_is_decided_by_same_item() -> None:
    rng = np.random.default_rng(3)
    base = _unit(rng, 16)
    under, over = _at(rng, base, SAME_ITEM_COSINE - 1e-8), _at(rng, base, SAME_ITEM_COSINE + 1e-8)
    rows = [("base", base), ("under", under), ("over", over)]
    items = [Item(key, key, None, "rule", vector, "s") for key, vector in rows]

    assert _ids(leader_fold(items)) == [("base", ["over"]), ("under", [])]


def test_a_pair_just_under_the_bar_is_still_asked_of_same_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The product may round a pair at the bar one ulp under, so the nominating bar sits lower."""
    rng = np.random.default_rng(13)
    base = _unit(rng, 16)
    items = [
        Item("a", "a", None, "rule", base, "s"),
        Item("b", "b", None, "rule", _at(rng, base, SAME_ITEM_COSINE - 5e-7), "s"),
    ]
    asked: list[tuple[str, str]] = []
    real = mii.same_item
    monkeypatch.setattr(mii, "same_item", lambda a, b: asked.append((a.key, b.key)) or real(a, b))

    assert _ids(leader_fold(items)) == [("a", []), ("b", [])]
    assert asked == [("b", "a")]


def test_the_first_leader_in_order_wins_whether_it_matches_by_text_or_by_vector() -> None:
    rng = np.random.default_rng(5)
    base = _unit(rng, 16)
    text_first = [
        Item("text", "Same Rule", None, "rule", None, "s"),
        Item("vector", "other", None, "rule", base, "s"),
        Item("row", "same  rule", None, "rule", _at(rng, base, 0.99), "s"),
    ]
    vector_first = [text_first[1], text_first[0], text_first[2]]

    assert _ids(leader_fold(text_first)) == [("text", ["row"]), ("vector", [])]
    assert _ids(leader_fold(vector_first)) == [("vector", ["row"]), ("text", [])]

"""Fold near-duplicate rules out of the session-start rule block at render time.

A store can hold several rows that state one rule: the same words in another case
or spacing, or a rewording whose stored vector sits at cosine 0.95 or more. Each
copy takes room in the capped rule block, so a copy can push a different rule out.
``memory.lesson_fold`` picks the mode:

* ``off`` -- nothing is read; every copy stays in the block.
* ``enforce`` (default) -- each folded row is left out of the block before the budget is
  applied, and the block says how many were folded and that ``learn_list`` shows
  all. A folded row is not a budget omission and is not counted as one. The
  injection receipt records each ``(leader, folded)`` id pair.

``shadow`` is not one of these modes, so a stored one reads as the default.

Rows are grouped with :func:`kiro_crew.memory_item_identity.same_item`, the one
rule every stage uses: same scope and tier, then equal normalized text or stored
vectors at cosine 0.95 or more. Rows are visited by authority level (user-taught
first, :func:`kiro_crew.memory_rule_authority.authority`), then newest first, and
each is compared only with leaders already kept, so a chain of near pairs never
joins two different rules. A user-taught row is always a leader. A row with a
NOT-clause folds only into the first matching leader with that same clause, and
stays a leader when none has it, so no clause leaves the prompt. A
missing, zero, mismatched or unattributed vector never matches, so a store without
vectors folds textual copies only.

Render only: no row is written, retired or re-tiered.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Final, Hashable

from kiro_crew.config.memory_sections import lesson_fold_mode_from
from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
from kiro_crew.memory_item_identity import (
    SAME_ITEM_COSINE,
    TIER_RULE,
    Item,
    leader_of,
    normalize_text,
    same_item,
    unit_vector,
)
from kiro_crew.memory_rule_authority import authority

_np: Any
try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy is a declared dependency
    _np = None

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger(__name__)

MODE_OFF: Final = "off"
MODE_ENFORCE: Final = "enforce"

#: Bump when what folds, or the visit order, changes, so receipts taken under the
#: old policy can be told from the new.
POLICY_VERSION: Final = 2

#: The line the rule block carries under ``enforce`` when it folded any row.
FOLD_NOTICE: Final = "[Folded {count} near-duplicate rules; learn_list shows all.]"


def configured_mode() -> str:
    """``memory.lesson_fold`` from the live config; the default when unreadable."""
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        raw = load_memo.memoized(
            "memory.lesson_fold",
            KiroCrewConfig.load,
            lambda c: getattr(c.memory, "lesson_fold", None),
        )
    except Exception:
        logger.debug("Could not read memory.lesson_fold; using the default", exc_info=True)
        raw = None
    return lesson_fold_mode_from(raw)


def store_space(store: "VectorMemoryStore") -> tuple[Hashable | None, int]:
    """``(space, dim)`` for *store*'s stored vectors; space is ``None`` when unrecorded."""
    signature = store.recorded_embedding_space()
    space = (signature, store._space_generation) if signature is not None else None
    return space, int(store._embedding_dim)


def _clause(value: object, key: str) -> str:
    """The NOT-clause of stored lesson *value*, normalized; ``""`` when it has none.

    A legacy string row carries its clause in-band and is split by the lesson
    codec. One whose separator the codec cannot place is read as all clause, so
    it stays a leader rather than lose a clause nobody can read back.
    """
    # Imported here: the lesson renderer imports this module.
    from kiro_crew.vector_memory_runtime import lessons as _lessons

    fields = _lessons._lesson_fields_for_row(value, key)
    if fields is not None and fields[1]:
        return normalize_text(fields[1])
    if isinstance(value, str) and _lessons._LESSON_NEGATIVE_SEP in value:
        return normalize_text(value)
    return ""


def _item(row: dict, value: object, space: Hashable | None, dim: int) -> Item | None:
    # Imported here: the lesson renderer imports this module.
    from kiro_crew.vector_memory_runtime import lessons as _lessons

    text = _lessons._lesson_embed_text(value)
    if not text:
        return None
    return Item(
        key=str(row.get("key") or ""),
        text=text,
        scope=_lessons._lesson_scope(value),
        tier=TIER_RULE,
        vector=unit_vector(row.get("embedding"), dim),
        space=space,
        user_taught=row.get("source") == "user_explicit",
    )


#: Rules per block of the visit order; a block's rules of one scope and tier are
#: scored against that group's kept leaders, and against each other, in one product.
_BLOCK = 256


def _pair_products(rows: Any, others: Any) -> Any:
    """The dot product of every row of *rows* with every row of *others*.

    One matrix product, which differs from the dot
    :func:`kiro_crew.memory_item_identity.cosine` takes by rounding at most, and costs a
    quarter of one dot per pair on the one BLAS thread the gateway has
    (:mod:`kiro_crew.numpy_blas_pool`).
    """
    return rows @ others.T


class _Leaders:
    """The leaders kept so far in one scope and tier, with their vectors stacked.

    :meth:`first` answers what ``leader_of`` answers over the leaders it accepts. :meth:`score`
    compares a block of rules with every leader kept before it, and with every rule
    of the block itself, in one product, so deciding a rule reads answers and
    multiplies nothing. The products only nominate: :func:`same_item` still decides
    each candidate, in leader order. A rule whose vector cannot be compared can only
    match a leader's text, so that leader is looked up rather than scanned for.
    """

    def __init__(self, size: int, dim: int, space: Hashable | None) -> None:
        self._dim = dim
        self._items: list[Item] = []
        self._texts: dict[str, list[int]] = {}
        # Vectors of an unrecorded space never compare (memory_item_identity.cosine).
        stacked = _np is not None and dim > 0 and space is not None
        # A leader per rule at most, so a block's rules always fit after the leaders.
        self._matrix: Any = _np.zeros((size, dim)) if stacked else None
        self._sims: Any = None
        self._before = 0
        # A scored block's row -> the leader it became.
        self._added: dict[int, int] = {}

    def _usable(self, vector: Any) -> bool:
        return (
            self._matrix is not None
            and isinstance(vector, _np.ndarray)
            and len(vector) == self._dim
        )

    def score(self, block: Sequence[Item]) -> None:
        """Compare *block*'s vectors with the leaders kept so far and with each other."""
        self._before = len(self._items)
        self._added = {}
        if self._matrix is None:
            return
        # The block's vectors sit after the leaders' for the product only: a rule that
        # becomes a leader is written to its own place by :meth:`add`.
        stop = self._before + len(block)
        staged = self._matrix[self._before : stop]
        staged[:] = 0.0
        for row, item in enumerate(block):
            if self._usable(item.vector):
                staged[row] = item.vector
        self._sims = _pair_products(staged, self._matrix[:stop])

    def first(self, item: Item, row: int, accepts: Callable[[Item], bool]) -> Item | None:
        """The leader of *item*, the *row*-th rule of the last :meth:`score` block.

        The first leader, in leader order, that is the same item as *item* and
        that *accepts* returns true for; ``None`` when there is none.
        """
        if item.user_taught:
            return None
        if _np is None:  # pragma: no cover - numpy is a declared dependency
            return leader_of(item, (lead for lead in self._items if accepts(lead)))
        texts = self._texts.get(item.normalized, ()) if item.normalized else ()
        if not self._usable(item.vector):
            return next((self._items[i] for i in texts if accepts(self._items[i])), None)
        candidates = set(texts)
        # same_item below decides each pair; the margin only widens what it is asked.
        for near in _np.nonzero(self._sims[row] >= SAME_ITEM_COSINE - 1e-6)[0]:
            column = int(near)
            if column < self._before:
                candidates.add(column)
            elif column - self._before in self._added:
                candidates.add(self._added[column - self._before])
        for index in sorted(candidates):
            if same_item(item, self._items[index]) and accepts(self._items[index]):
                return self._items[index]
        return None

    def add(self, item: Item, row: int) -> None:
        """Keep *item*, the *row*-th rule of the last :meth:`score` block, as a leader."""
        index = len(self._items)
        self._items.append(item)
        self._texts.setdefault(item.normalized, []).append(index)
        self._added[row] = index
        if self._matrix is not None:
            self._matrix[index] = item.vector if self._usable(item.vector) else 0.0


def fold_pairs(
    entries: Sequence[tuple[dict, str]],
    newest_first: Sequence[tuple[dict, str]],
    *,
    space: Hashable | None,
    dim: int,
) -> list[tuple[str, str]]:
    """``(leader key, folded key)`` for every rule-block row the fold leaves out.

    *entries* are the rule block's ``(row, text)`` pairs; *newest_first* is the
    store's recency order of the same rows (or a superset), which breaks ties
    inside an authority level. Every row is a rule-tier row, so tier never
    separates two of them.
    """
    position = {id(row): index for index, (row, _) in enumerate(newest_first)}
    visit = sorted(
        entries, key=lambda entry: (authority(entry[0]), position.get(id(entry[0]), len(position)))
    )
    rows: list[tuple[Item, Any]] = []
    sizes: dict[tuple[str | None, str], int] = {}
    for row, _ in visit:
        try:
            stored = row["value_json"]
        except (KeyError, TypeError):
            continue
        value = decode_lesson_value(stored)
        if value is UNREADABLE:
            continue
        item = _item(row, value, space, dim)
        if item is None or not item.key:
            continue
        rows.append((item, value))
        sizes[(item.scope, item.tier)] = sizes.get((item.scope, item.tier), 0) + 1
    # A row is only ever folded into a leader of its own scope and tier.
    leaders = {group: _Leaders(size, dim, space) for group, size in sizes.items()}
    clauses: dict[str, str] = {}
    pairs: list[tuple[str, str]] = []
    for start in range(0, len(rows), _BLOCK):
        block = rows[start : start + _BLOCK]
        # Each group's rules in the block are scored together before any is decided;
        # they are then decided one at a time, in visit order.
        members: dict[tuple[str | None, str], list[Item]] = {}
        slots: list[int] = []
        for item, _ in block:
            group = members.setdefault((item.scope, item.tier), [])
            slots.append(len(group))
            group.append(item)
        for key, items in members.items():
            leaders[key].score(items)
        for (item, value), slot in zip(block, slots, strict=True):
            kept = leaders[(item.scope, item.tier)]
            clause = _clause(value, item.key)
            # A row with a NOT-clause folds only into a leader that states the same
            # clause, so no clause leaves the prompt; a leader without it is passed
            # over for a later one that has it.
            leader = kept.first(item, slot, lambda lead: clause in ("", clauses[lead.key]))
            if leader is None:
                kept.add(item, slot)
                clauses[item.key] = clause
                continue
            pairs.append((leader.key, item.key))
    return pairs

"""Whether two memory rows are the same item: one rule for every stage that folds rows.

:func:`same_item` is the only definition. Write-time dedup in a private store
(:mod:`kiro_crew.memory_lesson_dedup`) calls it today; a render-time fold and the
offline maintenance pass are meant to call the same function, so the three can
never disagree about what a duplicate is.

Two rows are the same item when, in order:

1. they share scope and tier, or they are never the same;
2. their normalized texts are equal (NFKC, case folded, whitespace collapsed);
3. otherwise both carry a stored vector of the same width, neither zero, from the
   same embedding space, and their cosine is at least :data:`SAME_ITEM_COSINE`.

A missing, zero, mismatched or unattributed vector is never a match, so an embed
failure leaves behavior as it is without vectors. No vector is computed here.

:func:`leader_fold` groups rows by comparing each one only with the leaders kept
so far, never with rows already folded, so a chain of near pairs cannot pull two
different rules into one group. A user-taught row is always a leader and is never
folded into another row.
"""

from __future__ import annotations

import math
import operator
import struct
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Hashable, Iterable, Sequence

_np: Any
try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy is a declared dependency
    _np = None

#: Cosine at or above which two stored vectors name the same item. Lower bands
#: merge different rules (chains form at 0.90 on measured private stores).
SAME_ITEM_COSINE = 0.95

TIER_RULE = "rule"
TIER_FINDINGS = "findings"


def normalize_text(text: object) -> str:
    """*text* in NFKC, case folded and with runs of whitespace collapsed to one space."""
    if not isinstance(text, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def unit_vector(blob: object, dim: int) -> Any:
    """A stored float32 blob of width *dim* as a unit vector, or ``None`` when unusable.

    ``None`` for a missing blob, a width other than *dim*, a non-finite value or a
    zero vector. With numpy installed the vector is a float64 numpy array computed
    without a Python loop per value, since a session-start render converts every
    stored rule vector; a tuple otherwise.
    """
    if not isinstance(blob, (bytes, bytearray, memoryview)) or dim <= 0:
        return None
    raw = bytes(blob)
    if len(raw) != dim * 4:
        return None
    if _np is not None:
        array = _np.frombuffer(raw, dtype=_np.float32).astype(_np.float64)
        if not _np.isfinite(array).all():
            return None
        length = float(_np.sqrt(array @ array))
        if length == 0.0:
            return None
        return array / length
    values = struct.unpack(f"{dim}f", raw)
    if not all(math.isfinite(v) for v in values):
        return None
    norm = math.sqrt(math.fsum(v * v for v in values))
    if norm == 0.0:
        return None
    return tuple(v / norm for v in values)


@dataclass(frozen=True, eq=False)
class Item:
    """One row as :func:`same_item` sees it.

    *vector* is a unit vector (see :func:`unit_vector`) or ``None``. *space* names
    the embedding space the vector came from; ``None`` means it cannot be told,
    which makes the vector unusable for a match.
    """

    key: str
    text: str
    scope: str | None
    tier: str
    vector: Any = None
    space: Hashable | None = None
    user_taught: bool = False
    normalized: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "normalized", normalize_text(self.text))


def cosine(a: Item, b: Item) -> float | None:
    """Cosine of the two stored vectors, or ``None`` when either cannot be compared."""
    if (
        a.vector is None
        or b.vector is None
        or len(a.vector) != len(b.vector)
        or a.space is None
        or a.space != b.space
    ):
        return None
    if _np is not None and isinstance(a.vector, _np.ndarray) and isinstance(b.vector, _np.ndarray):
        return float(_np.dot(a.vector, b.vector))
    return float(sum(map(operator.mul, a.vector, b.vector)))


def same_item(a: Item, b: Item) -> bool:
    """Whether *a* and *b* are one item (rules in the module docstring)."""
    if a.scope != b.scope or a.tier != b.tier:
        return False
    if a.normalized and a.normalized == b.normalized:
        return True
    sim = cosine(a, b)
    return sim is not None and sim >= SAME_ITEM_COSINE


def leader_of(candidate: Item, leaders: Iterable[Item]) -> Item | None:
    """The first of *leaders* that *candidate* is the same item as, or ``None``.

    A user-taught *candidate* is never folded, so it has no leader.
    """
    if candidate.user_taught:
        return None
    for leader in leaders:
        if same_item(candidate, leader):
            return leader
    return None


#: Rows per stacked product in :func:`leader_fold`.
_FOLD_BLOCK = 256
#: A stacked product and :func:`cosine`'s own dot of one pair of unit vectors differ by
#: rounding, far less than this. A pair this close under the bar is still asked of
#: :func:`same_item`, which decides it.
_NOMINATE_MARGIN = 1e-6


class _Stack:
    """The float64 unit vectors of one width and space among a fold's rows.

    :meth:`leaders_near` scores a block of rows against every earlier row in one
    product, so it holds one block's answers at a time whatever the rows fold into.
    """

    def __init__(self, rows: list[int], vectors: Any) -> None:
        self.rows = _np.asarray(rows, dtype=int)  # positions in the fold's items, ascending
        self.kept = _np.zeros(len(rows), dtype=bool)  # the rows that became leaders
        self._vectors = vectors
        self._start = self._stop = 0
        self._hit: Any = None

    def leaders_near(self, rank: int) -> Any:
        """The leaders before row *rank* whose product with it reaches the bar less
        :data:`_NOMINATE_MARGIN`, as positions. Ranks are asked for in rising order."""
        if rank >= self._stop:
            self._start, self._stop = rank, min(rank + _FOLD_BLOCK, len(self.rows))
            block = self._vectors[self._start : self._stop]
            sims = block @ self._vectors[: self._stop].T
            self._hit = sims >= SAME_ITEM_COSINE - _NOMINATE_MARGIN
        return self.rows[:rank][self._hit[rank - self._start, :rank] & self.kept[:rank]]


def _stacked(items: Sequence[Item]) -> tuple[dict[int, tuple[_Stack, int]], set[int]]:
    """``(placed, scanned)``: how :func:`leader_fold` compares each row's vector.

    ``placed`` maps a row to its :class:`_Stack` and rank there. ``scanned`` holds every
    other row :func:`cosine` can compare (a tuple, another dtype): no product covers it, so
    it is compared with every leader. A product is the dot :func:`cosine` takes, so a vector
    that is not unit length needs no special case.
    """
    widths: dict[tuple[int, Hashable], list[int]] = {}
    scanned: set[int] = set()
    for pos, item in enumerate(items):
        vector = item.vector
        if vector is None or item.space is None:
            continue  # cosine() never compares it: only its text can match
        stackable = _np is not None and isinstance(vector, _np.ndarray)
        if stackable and vector.ndim == 1 and vector.dtype == _np.float64:
            widths.setdefault((len(vector), item.space), []).append(pos)
        else:
            scanned.add(pos)
    placed: dict[int, tuple[_Stack, int]] = {}
    for rows in widths.values():
        stack = _Stack(rows, _np.stack([items[pos].vector for pos in rows]))
        placed.update((int(pos), (stack, rank)) for rank, pos in enumerate(stack.rows))
    return placed, scanned


def leader_fold(items: Sequence[Item]) -> list[tuple[Item, list[Item]]]:
    """Group *items*, visited in the given order, into ``(leader, folded)`` pairs.

    The caller orders *items* (authority first, then newest first, for a render
    fold). Each item joins the first leader it matches, or becomes a leader.

    :func:`same_item` is asked only about the leaders that can match: those with the
    item's normalized text and those a stacked product names, in leader order. The
    groups are the ones one :func:`leader_of` call per item over every leader gives.
    """
    placed, scanned = _stacked(items)
    groups: list[tuple[Item, list[Item]]] = []
    slot: dict[int, int] = {}  # a leader's position in items -> its index in groups
    texts: dict[str, list[int]] = {}  # normalized text -> the leaders that have it
    scanned_leaders: list[int] = []
    for pos, item in enumerate(items):
        found = None
        if not item.user_taught:
            if pos in scanned:
                candidates: Iterable[int] = list(slot)
            else:
                wanted = set(texts.get(item.normalized, ()))
                if pos in placed:
                    stack, rank = placed[pos]
                    wanted.update(int(near) for near in stack.leaders_near(rank))
                    wanted.update(scanned_leaders)
                candidates = sorted(wanted)
            found = next((p for p in candidates if same_item(item, items[p])), None)
        if found is not None:
            groups[slot[found]][1].append(item)
            continue
        slot[pos] = len(groups)
        groups.append((item, []))
        texts.setdefault(item.normalized, []).append(pos)
        if pos in scanned:
            scanned_leaders.append(pos)
        elif pos in placed:
            stack, rank = placed[pos]
            stack.kept[rank] = True
    return groups

"""Which rows of an over-cap semantic table a consolidation pass shows the model.

A pass renders the store's semantic rows as the ``## Current Semantic Memory`` table of
its prompt, held under ``_SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION``
(:func:`_select_semantic_block`). A table that fits renders whole. Over the cap,
``memory.consolidation_selection`` picks how the rows are chosen:

* ``newest`` (the default): the most recently updated rows, under
  :data:`_SEMANTIC_OMISSION_NOTICE_NEWEST` (:func:`_newest_semantic_table`). No row is
  scored and no rotation is read or recorded.
* ``relevance``: the rows relevant to the span, the newest, the lessons and a slice that
  rotates through the rest, then :data:`_SEMANTIC_OMISSION_NOTICE` or, for a block picked
  without relevance, :data:`_SEMANTIC_OMISSION_NOTICE_UNSCORED`
  (:func:`_bounded_semantic_table`). Beside that block :func:`_select_semantic_rows`
  returns a :class:`_SemanticSelection` of what each pool added, which
  :func:`_select_semantic_block` logs as one line.

Every render keeps non-ASCII as written (``ensure_ascii=False``), as the per-turn facts
block and the refused-values notice of the same prompt do: the cap counts characters, and
an escaped ``\\u4e2d`` would cost six of them for the one the model reads.

:func:`_recency` ranks a row's ``updated_at`` for the newest-first cuts. The two table
functions read only their arguments; :func:`_select_semantic_block` reads the store's
rotation cursor and the scores off the event loop. The pass
(``history_consolidation_pass``) reads the setting and the rows through
``history_consolidation_memory._semantic_snapshot``, and records where the rotation reached once the model's answer
is applied (:func:`_record_rotation`).

Part of the ``kiro_crew.history_consolidation`` family: that module is the import path and
the patch surface; this owner imports ``history_consolidation_span`` only inside
:func:`_select_semantic_block`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time as _time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.vector_memory_constants import (
    _SEMANTIC_LESSON_CHARS_PER_CONSOLIDATION,
    _SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION,
    _SEMANTIC_RECENCY_CHARS_PER_CONSOLIDATION,
    _SEMANTIC_RELEVANCE_EMBED_SECS_PER_CONSOLIDATION,
    _SEMANTIC_RELEVANCE_SCAN_SECS_PER_CONSOLIDATION,
    _SEMANTIC_ROTATION_CHARS_PER_CONSOLIDATION,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Literal

    from kiro_crew.vector_memory import VectorMemoryStore

    #: How a pass lost its relevance scores, when it lost them.
    _ScoreFailure = Literal["timeout", "error", "space_changed", "busy"]


#: The one line under a bounded ``## Current Semantic Memory`` table, inside its
#: cap (a cap too small to hold it gets the empty table alone:
#: ``_bounded_semantic_table``). The prompt tells the model to update or delete
#: the keys it can see, so a table that lost rows silently would read as "those
#: facts do not exist" and invite a deletion of nothing or a near-duplicate of a
#: dropped key. Same vocabulary as the chat path's startup omission notice, so a
#: reader learns one shape. This is the line of a block whose rows were ranked by
#: relevance; :data:`_SEMANTIC_OMISSION_NOTICE_UNSCORED` is the line of one picked
#: without it.
_SEMANTIC_OMISSION_NOTICE = (
    "[Context budget: omitted {count} of {total} semantic rows above the "
    "{limit}-character consolidation budget; the rows shown were chosen for "
    "relevance to this conversation, recent updates and a rotating slice of the "
    "rest. The table above is PARTIAL: a key you do not see may still exist, so "
    "update or delete only keys listed above and treat a missing key as unknown, "
    "not absent.]"
)

#: :data:`_SEMANTIC_OMISSION_NOTICE` for a block picked without relevance: no row
#: scored above zero, or the pass had no scores (none were had, in time, or in the
#: rows' vector space). It names only the pools that picked the rows.
_SEMANTIC_OMISSION_NOTICE_UNSCORED = (
    "[Context budget: omitted {count} of {total} semantic rows above the "
    "{limit}-character consolidation budget; the rows shown are the most recent "
    "updates and a rotating slice of the rest. The table above is PARTIAL: a key "
    "you do not see may still exist, so update or delete only keys listed above "
    "and treat a missing key as unknown, not absent.]"
)


class _BoundedTable(NamedTuple):
    """A rendered semantic block, how many rows it left out, and the keys it shows.

    ``rotation_last`` is the last key the block's rotating slice showed or passed
    over, for the caller to record once the model's answer is applied; ``None``
    when there is no slice to record: the table fit whole, or the block shows no
    row because the cap is too small for the notice beside an empty table or the
    block would have rendered past its room. A block whose every row is wider than
    its room shows no row either, but records the last key its rotation passed over.
    """

    text: str
    omitted: int
    visible_keys: frozenset[str]
    rotation_last: str | None


class _SemanticSelection(NamedTuple):
    """What an over-cap semantic block was picked from, and what each pool added to it.

    Counts, sizes and flags only, never a memory key. A character is what the cap
    measures, so a row's characters are its one-element render less two, and
    ``table_chars`` and ``shown_chars`` are the whole table and the block's table less
    their two brackets: what the block left out is their difference. ``pool_rows`` and
    ``pool_chars`` hold one number per pool in the order the pools pick (rotation,
    lessons, recency, relevance, backfill); each shown row counts once, in the pool
    that took it, so the pools sum to ``shown_rows`` and ``shown_chars``.

    ``scored`` is whether the scores were one finite number per row, ``ranked``
    whether some row scored above zero (the notice then names relevance), and
    ``resumed`` whether a text cursor was given. The rotation is placed by ordinals:
    ``rotation_start`` is the position in key order of the first key its slice
    considered, and ``rotation_wrapped`` whether the slice came round from the last
    key to the first. A block that shows no row because the cap leaves no room for
    one starts no slice (``0``, ``False``); one that would have rendered past its room
    keeps where its slice began but records no wrap, like the rotation it does not
    record.
    """

    table_rows: int
    table_chars: int
    cap: int
    shown_rows: int
    shown_chars: int
    pool_rows: tuple[int, ...]
    pool_chars: tuple[int, ...]
    scored: bool
    ranked: bool
    resumed: bool
    rotation_start: int
    rotation_wrapped: bool

    def log(self, failure: _ScoreFailure | None, key: str, logger: logging.Logger) -> None:
        """Log the selection as one INFO line on *logger* for the pass of session *key*.

        ``scores=`` is *failure*, the word for how the pass lost its scores, when it
        lost them; otherwise ``no_signal`` when they were not one finite number per
        row, ``no_positive`` when none was above zero, and ``used``. The other fields
        are counts and the closed words ``set``/``none`` and ``yes``/``no``, passed as
        exact ``int`` and ``str`` so the redacting record factory keeps the args as
        they are. Like every consolidation line it names the pass by its session key,
        and never a memory key, value, span text or exception message.
        """
        scores: str
        if failure is not None:
            scores = failure
        elif not self.scored:
            scores = "no_signal"
        elif not self.ranked:
            scores = "no_positive"
        else:
            scores = "used"
        logger.info(
            "Consolidation semantic block for %s: table_rows=%d table_chars=%d cap=%d "
            "shown_rows=%d shown_chars=%d scores=%s cursor=%s rotation_start=%d "
            "rotation_wrapped=%s rotation_rows=%d rotation_chars=%d lessons_rows=%d "
            "lessons_chars=%d recency_rows=%d recency_chars=%d relevance_rows=%d "
            "relevance_chars=%d backfill_rows=%d backfill_chars=%d",
            key,
            self.table_rows,
            self.table_chars,
            self.cap,
            self.shown_rows,
            self.shown_chars,
            scores,
            "set" if self.resumed else "none",
            self.rotation_start,
            "yes" if self.rotation_wrapped else "no",
            *(n for pair in zip(self.pool_rows, self.pool_chars) for n in pair),
        )


def _recency(updated_at: object) -> tuple[int, float]:
    """Rank an ``updated_at`` for the newest-first cut.

    Stamps are parsed, not compared as text: the store writes ISO 8601 with an
    offset, while imported or older rows can carry a naive stamp, a space
    separator or an epoch, and as text those shapes rank by their separator
    before their instant. A stamp that parses ranks by instant; one that does
    not ranks after every one that does.
    """
    if isinstance(updated_at, (int, float)) and math.isfinite(updated_at):
        return 1, float(updated_at)
    if not isinstance(updated_at, str):
        return 0, 0.0
    text = updated_at.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            return 1, float(text)
        except ValueError:
            return 0, 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return 1, parsed.timestamp()


def _bounded_semantic_table(
    rows: list[dict],
    entries: list[dict],
    cap: int,
    *,
    scores: list[float] | None = None,
    rotation_after: str | None = None,
) -> _BoundedTable:
    """The block :func:`_select_semantic_rows` renders, without its counts."""
    block, _ = _select_semantic_rows(
        rows, entries, cap, scores=scores, rotation_after=rotation_after
    )
    return block


def _select_semantic_rows(
    rows: list[dict],
    entries: list[dict],
    cap: int,
    *,
    scores: list[float] | None = None,
    rotation_after: str | None = None,
) -> tuple[_BoundedTable, _SemanticSelection | None]:
    """Render ``entries`` as the prompt's semantic block, its notice included, in ``cap``.

    ``rows`` are the store rows (in the store's key order) that ``entries`` were
    rendered from, one to one; ``scores`` is each row's relevance to the span being
    consolidated (``score_consolidation_rows``) and ``rotation_after`` the last key
    the previous pass's rotating slice showed. A table that fits renders whole and
    byte-identical to the uncapped form, with no notice and no rotation.

    Over the cap the block is the kept rows, in the same key order as the whole
    table, then a newline and the omission notice, all within ``cap``. A cap too
    small for the notice beside an empty table keeps no row and renders ``[]``
    alone, or nothing under a cap of 0 or 1: a notice cut short would not say what
    it is for, and no row could fit beside a whole one. Rows are kept by pools, in
    order, each row once:

    1. rotation, ``_SEMANTIC_ROTATION_CHARS_PER_CONSOLIDATION``: the rows after
       ``rotation_after`` in key order, wrapping, for as long as each fits. The
       slice is contiguous, so the key it reached never lies past a row it could
       have shown and left out, and its first row only has to fit the block, so the
       slice reaches at least one row past ``rotation_after``; a row wider than the
       whole block is passed over and counted as omitted, so it cannot stall the
       rotation either.
    2. lessons, ``_SEMANTIC_LESSON_CHARS_PER_CONSOLIDATION``: ``lesson.*`` rows,
       newest first. Not by relevance: ``write_lesson`` already dedups a new lesson
       against every lesson in its scope, so a lesson is shown here only so that a
       delete of it can go through.
    3. recency, ``_SEMANTIC_RECENCY_CHARS_PER_CONSOLIDATION``: the other rows,
       newest first.
    4. relevance, the rest of the block: the other rows that score above zero,
       best first.
    5. backfill, whatever is still free: the other rows newest first, then the
       lessons newest first.

    Pools 2 to 5 take every row that fits and pass over one that does not, and what
    pools 1 to 3 leave of their allowance stays free for 4 and 5. An allowance caps
    what its pool takes and reserves nothing: pools 2 and 3 run short of room only
    when the rotation leaves less than both their allowances. At the production cap
    the rotation takes at most its own allowance unless it shows one row wider than
    that, so they run short only on a pass whose rotation shows a row wider than
    the room less both allowances (about 48,800 characters), and then share what
    that row leaves, lessons first. Reserving their allowances instead would leave
    such a row unshown for as long as they have rows to fill them: it cannot fit
    beside them, and the rotation, the one pool that reaches every row, would have
    to stall at it or pass it.

    ``visible_keys`` are exactly the keys rendered, which is what the delete fence
    reads, whichever pool kept a row. ``scores`` that are not one finite number per
    row are no signal: the relevance pool is then empty. The notice says the rows
    were chosen for relevance only when some row scores above zero (:data:`_SEMANTIC_OMISSION_NOTICE`); otherwise it names the
    recent updates and the rotating slice alone
    (:data:`_SEMANTIC_OMISSION_NOTICE_UNSCORED`). The room is what the wider of the
    two leaves, so the line a block ends with never changes the rows it keeps.

    Costs are exact, not estimated, because ``json.dumps(list, indent=1)`` is
    additive: ``"[\\n"``, the rows joined by ``",\\n"``, ``"\\n]"``, each row
    rendered as it is alone in a list. A list of rows renders to 2 plus the sum
    of each row's one-element render less 2 (``[]`` included), so a pick is
    priced without re-rendering the block. A row is kept whole or not at all,
    because a value cut short would read as the fact itself.

    Returns the block, as a :class:`_BoundedTable` (its text, how many rows it left
    out, the keys it shows and the key its rotation reached), and beside it, over
    the cap, a :class:`_SemanticSelection`; a table that fits has none. The
    selection counts each shown row once, in the pool that took it, at the price
    above, so its pools sum to what the block shows. It says how the scores read,
    and places the rotation by ordinals, never by a key: where in key order its
    slice began, and whether the slice came round past the last key. A block that
    shows no row counts none in any pool.
    """
    keys = [str(r.get("key", "")) for r in rows]
    whole = json.dumps(entries, indent=1, ensure_ascii=False) if entries else "[]"
    if len(whole) <= cap:
        return _BoundedTable(whole, 0, frozenset(keys), None), None
    total = len(rows)
    score = [0.0] * total
    scored = False
    if isinstance(scores, list) and len(scores) == total:
        try:
            given = [
                float(s) for s in scores if isinstance(s, (int, float)) and not isinstance(s, bool)
            ]
        except OverflowError:
            given = []
        if len(given) == total and all(math.isfinite(s) for s in given):
            score = given
            scored = True
    ranked = any(s > 0 for s in score)
    resumed = isinstance(rotation_after, str)
    # The notice says relevance picked rows only when a score could pick one.
    template = _SEMANTIC_OMISSION_NOTICE if ranked else _SEMANTIC_OMISSION_NOTICE_UNSCORED
    # The room is the same whichever line the block ends with, so the line chosen
    # never changes which rows fit.
    widest_notice = max(
        (
            notice.format(count=total, total=total, limit=cap)
            for notice in (_SEMANTIC_OMISSION_NOTICE, _SEMANTIC_OMISSION_NOTICE_UNSCORED)
        ),
        key=len,
    )
    # What the rows may add to the table's two bracket characters.
    room = cap - len("\n" + widest_notice) - 2
    if room < 0:
        nothing = (0,) * 5
        return _BoundedTable("[]" if cap >= 2 else "", total, frozenset(), None), (
            _SemanticSelection(
                total,
                len(whole) - 2,
                cap,
                0,
                0,
                nothing,
                nothing,
                scored,
                ranked,
                resumed,
                0,
                False,
            )
        )
    cost = [len(json.dumps([entry], indent=1, ensure_ascii=False)) - 2 for entry in entries]
    lesson = [key.startswith("lesson.") for key in keys]
    recency = [_recency(r.get("updated_at")) for r in rows]
    taken = [False] * total
    # The pool that took each row, by its place in the pick order; read for shown rows.
    pool_of = [-1] * total
    spent = 0

    def take(order: list[int], allowance: int | None, which: int) -> None:
        nonlocal spent
        pool = 0
        for index in order:
            if taken[index] or spent + cost[index] > room:
                continue
            if allowance is not None and pool + cost[index] > allowance:
                continue
            taken[index] = True
            pool_of[index] = which
            spent += cost[index]
            pool += cost[index]

    by_key = sorted(range(total), key=lambda i: (keys[i], i))
    start = 0
    came_round = False
    if isinstance(rotation_after, str):
        # The first key past the cursor, wrapping: a cursor whose own row is gone
        # still resumes at the next live key, and one at or past the last key
        # comes round to the first.
        found = next((pos for pos, i in enumerate(by_key) if keys[i] > rotation_after), None)
        came_round = found is None
        start = 0 if found is None else found
    rotation_last: str | None = None
    rotated = 0
    # The positions the slice took or passed over, so its walk can be told to have
    # crossed the end of the key order.
    walked = 0
    for index in by_key[start:] + by_key[:start]:
        if cost[index] > room:
            rotation_last = keys[index]
            walked += 1
            continue
        if rotated and rotated + cost[index] > min(
            _SEMANTIC_ROTATION_CHARS_PER_CONSOLIDATION, room
        ):
            break
        taken[index] = True
        pool_of[index] = 0
        spent += cost[index]
        rotated += cost[index]
        rotation_last = keys[index]
        walked += 1

    # Newest first, the key breaking a tie so rows written in the same second keep
    # one order across runs (a stable sort on top of the key order).
    newest = sorted(range(total), key=lambda i: keys[i])
    newest.sort(key=lambda i: recency[i], reverse=True)
    lessons = [i for i in newest if lesson[i]]
    relevant = sorted(
        (i for i in range(total) if not lesson[i] and score[i] > 0), key=lambda i: keys[i]
    )
    relevant.sort(key=lambda i: score[i], reverse=True)
    take(lessons, _SEMANTIC_LESSON_CHARS_PER_CONSOLIDATION, 1)
    take([i for i in newest if not lesson[i]], _SEMANTIC_RECENCY_CHARS_PER_CONSOLIDATION, 2)
    take(relevant, None, 3)
    take([i for i in newest if not lesson[i]] + [i for i in newest if lesson[i]], None, 4)

    shown = [i for i in range(total) if taken[i]]
    table = json.dumps([entries[i] for i in shown], indent=1, ensure_ascii=False) if shown else "[]"
    if len(table) > room + 2:
        # The costs above are exact for any JSON value, so this does not happen;
        # if a row ever rendered unlike its cost, the bound would still hold, and
        # the rotation stays where it was rather than recording a slice it dropped.
        shown, table, rotation_last, walked, came_round = [], "[]", None, 0, False
    notice = template.format(count=total - len(shown), total=total, limit=cap)
    pools = range(5)
    return _BoundedTable(
        f"{table}\n{notice}",
        total - len(shown),
        frozenset(keys[i] for i in shown),
        rotation_last,
    ), _SemanticSelection(
        total,
        len(whole) - 2,
        cap,
        len(shown),
        len(table) - 2,
        tuple(sum(1 for i in shown if pool_of[i] == p) for p in pools),
        tuple(sum(cost[i] for i in shown if pool_of[i] == p) for p in pools),
        scored,
        ranked,
        resumed,
        start,
        # Came round: no key sorts past the cursor, or the walk crossed the end.
        came_round or start + walked > total,
    )


#: The line under a table cut by ``memory.consolidation_selection: "newest"``
#: (:func:`_newest_semantic_table`), the only cut before relevance selection: kept word
#: for word so the default prompt does not change.
_SEMANTIC_OMISSION_NOTICE_NEWEST = (
    "[Context budget: omitted {count} of {total} semantic rows above the "
    "{limit}-character consolidation budget; the least recently updated rows were "
    "left out. The table above is PARTIAL: a key you do not see may still exist, "
    "so update or delete only keys listed above and treat a missing key as "
    "unknown, not absent.]"
)


def _newest_semantic_table(rows: list[dict], entries: list[dict], cap: int) -> _BoundedTable:
    """Render ``entries`` as the prompt's semantic table, keeping the newest rows within ``cap``.

    ``rows`` are the store rows (in the store's key order) that ``entries`` were
    rendered from, one to one. A table that fits renders whole and byte-identical
    to the uncapped form. Over the cap, the most recently updated rows are kept
    -- the order the chat path's ``semantic_cap`` reads without a query -- and
    rendered in the same key order, then, when a row was left out, a newline and
    :data:`_SEMANTIC_OMISSION_NOTICE_NEWEST`. The rows fit ``cap``; the notice is
    added past it. ``rotation_last`` is always ``None``: this cut keeps no slice.

    The fit is found by bisection on the row count with the real renderer rather
    than by an estimate per row, so the bound is exact for whatever ``indent``
    and escaping produce, at the cost of O(log n) serialisations. A row is kept
    whole or not at all: when even the newest row alone is over the cap the
    table is ``[]`` and every row counts as omitted, because a value cut short
    would read as the fact itself.
    """
    whole = json.dumps(entries, indent=1, ensure_ascii=False) if entries else "[]"
    if len(whole) <= cap:
        return _BoundedTable(whole, 0, frozenset(str(r.get("key", "")) for r in rows), None)
    # Newest first; key as the tiebreak so rows written in the same second keep
    # one order across runs (a stable sort on top of the key order given).
    by_recency = sorted(range(len(rows)), key=lambda i: str(rows[i].get("key", "")))
    by_recency.sort(key=lambda i: _recency(rows[i].get("updated_at")), reverse=True)

    def _render(count: int) -> str:
        kept = sorted(by_recency[:count])
        return (
            json.dumps([entries[i] for i in kept], indent=1, ensure_ascii=False) if kept else "[]"
        )

    fits, overflows = 0, len(rows)
    rendered = "[]"
    while overflows - fits > 1:
        middle = (fits + overflows) // 2
        candidate = _render(middle)
        if len(candidate) <= cap:
            fits, rendered = middle, candidate
        else:
            overflows = middle
    visible = frozenset(str(rows[i].get("key", "")) for i in by_recency[:fits])
    omitted = len(rows) - fits
    if omitted:
        notice = _SEMANTIC_OMISSION_NOTICE_NEWEST.format(count=omitted, total=len(rows), limit=cap)
        rendered = f"{rendered}\n{notice}"
    return _BoundedTable(rendered, omitted, visible, None)


def _consolidation_selection(logger: logging.Logger) -> str:
    """``memory.consolidation_selection`` from the live config; the default when unreadable."""
    from kiro_crew.config.memory_sections import consolidation_selection_mode_from

    try:
        from kiro_crew.config.loader import KiroCrewConfig

        raw = getattr(KiroCrewConfig.load().memory, "consolidation_selection", None)
    except Exception:
        logger.debug(
            "Could not read memory.consolidation_selection; using the default", exc_info=True
        )
        raw = None
    return consolidation_selection_mode_from(raw)


async def _select_semantic_block(
    logger: logging.Logger,
    key: str,
    vector_store: VectorMemoryStore,
    rows: list[dict],
    entries: list[dict],
    *,
    selection: str,
    chunk: list[dict],
    is_sub_slice: bool,
    fetched_in: object,
    run_pool: Callable[..., Awaitable[Any]],
) -> tuple[_BoundedTable, str | None]:
    """The pass's bounded semantic block, and the rotation cursor it was picked after.

    ``rows`` and ``entries`` are the store rows and their prompt entries, one to one;
    ``selection`` is ``memory.consolidation_selection`` as the pass read it
    (``_semantic_snapshot``) before it fetched the rows, which carry their
    stored vectors under ``relevance``; ``chunk`` is the span the pass prompts
    (``is_sub_slice`` when it is a head slice whose content is already stripped),
    ``fetched_in`` the store's
    ``space_generation`` read before the rows were, and ``run_pool`` the background
    memory pool the scorer runs on. Under ``newest`` this is
    :func:`_newest_semantic_table`, with no cursor. Under ``relevance`` an over-cap
    table reads the cursor and scores the rows against the span's user text, then
    packs the block and counts its pools (:func:`_select_semantic_rows`, which
    :func:`_bounded_semantic_table` wraps for callers that need only the block); a
    table that fits needs no signal, so it costs no embed and leaves the rotation
    alone. Every step that touches the table runs off the loop, since the table can
    run to megabytes.
    An over-cap block picked by relevance is logged as one INFO line of its pools'
    counts (:meth:`_SemanticSelection.log`); a ``newest`` block and a table that fits
    log nothing.
    """
    cap = _SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION
    if selection != "relevance":
        return await asyncio.to_thread(_newest_semantic_table, rows, entries, cap), None
    semantic_scores: list[float] | None = None
    failure: _ScoreFailure | None = None
    rotation_after: str | None = None
    overflows = await asyncio.to_thread(
        lambda: len(json.dumps(entries, indent=1, ensure_ascii=False)) > cap
    )
    if overflows:
        # Both reads are still before the billed turn, where an error would re-arm
        # the pass every idle tick, so each degrades on its own: a cursor that cannot
        # be read restarts the rotation at the first key, and scores that cannot be
        # had, or not in time, leave the block to the rotation and recency.
        try:
            cursor = await asyncio.to_thread(vector_store.consolidation_rotation_cursor)
        except Exception:
            logger.debug("Consolidation rotation cursor unavailable for %s", key, exc_info=True)
            cursor = None
        rotation_after = cursor if isinstance(cursor, str) else None
        semantic_scores, failure = await _relevance_scores(
            logger,
            key,
            vector_store,
            rows,
            entries,
            chunk=chunk,
            is_sub_slice=is_sub_slice,
            fetched_in=fetched_in,
            run_pool=run_pool,
        )
    table, counts = await asyncio.to_thread(
        _select_semantic_rows,
        rows,
        entries,
        cap,
        scores=semantic_scores,
        rotation_after=rotation_after,
    )
    if counts is not None:
        counts.log(failure, key, logger)
    return table, rotation_after


def _record_rotation(
    vector_store: VectorMemoryStore, rotation_after: str | None, rotation_last: str | None
) -> None:
    """Move the rotation cursor past the slice a pass showed, once its answer is applied.

    *rotation_after* is the cursor :func:`_select_semantic_block` read and
    *rotation_last* the last key the block's rotating slice showed or passed over
    (``None``: no slice to record). The pass calls this only after the answer is
    applied, on the member path inside the apply's hold and on the V1 path in a hold
    of its own (a refused hold refuses the pass, as any write's does), so the lease and
    switch check that admitted the writes admit the advance too: an empty, unsent, discarded or replayed pass shows the same slice
    again. It is a compare-and-set, so two passes that showed the same slice move the
    cursor once, over rows the slice showed or passed as too wide and keys the pass's
    snapshot does not hold, which wait for the next sweep. Its own commit, not a part
    of the apply's: a cursor write that fails costs a repeated slice, never the
    applied answer.
    """
    if rotation_last is None:
        return
    with contextlib.suppress(Exception):
        vector_store.advance_consolidation_rotation(rotation_after, rotation_last)


async def _relevance_scores(
    logger: logging.Logger,
    key: str,
    vector_store: VectorMemoryStore,
    rows: list[dict],
    entries: list[dict],
    *,
    chunk: list[dict],
    is_sub_slice: bool,
    fetched_in: object,
    run_pool: Callable[..., Awaitable[Any]],
) -> tuple[list[float] | None, _ScoreFailure | None]:
    """Each row's relevance to the span, and how it was lost when it was.

    The scores are ``None`` when none can be had in time, and the failure then names
    why: ``timeout``, ``error``, ``space_changed`` when the store's vector space moved
    under the rows, or ``busy`` when this pass ran no scorer because another pass's
    still held ``_SCORER_IN_FLIGHT``, so a scorer that never returns shows as ``busy``
    on every pass after it. A scorer that answered nothing is no failure: its block
    logs ``no_signal``.
    """
    wait_secs = (
        _SEMANTIC_RELEVANCE_EMBED_SECS_PER_CONSOLIDATION
        + _SEMANTIC_RELEVANCE_SCAN_SECS_PER_CONSOLIDATION
    )
    try:
        # Imported here: the facade serves every name an owner binds at module
        # level, and its set of names is frozen.
        from kiro_crew.history_consolidation_span import _prompt_rows
        from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER, strip_image_refs
        from kiro_crew.vector_memory_runtime.consolidation_relevance import _SCORER_IN_FLIGHT

        # Facts restate or contradict what the user said, so the user rows are the
        # query; an assistant-only slice of a long head falls back to every row it
        # prompts. The text is the rows' own words: not the ``[ts] ROLE:`` prefix the
        # conversation renders, which would match every ``user.*`` key on the word
        # "user", nor the marker an image reference renders as, whose words would
        # match any ``*image*`` key.
        prompted = _prompt_rows(chunk)
        spoken = [m for m in prompted if m.get("role") == "user"] or prompted
        query_text = "\n".join(
            (m["content"] if is_sub_slice else strip_image_refs(m["content"])).replace(
                STRIPPED_IMAGE_MARKER, " "
            )
            for m in spoken
        )
        # Bounded twice: the deadline travels into the worker, where the embed gives
        # up on it and the rows score on keywords, and the wait itself ends a scan's
        # allowance later whatever the thread is doing. A native call already running
        # cannot be stopped, so its thread is left to finish on its own, and it keeps
        # its pool admission until it does. So one scorer runs at a time in the
        # process: the claim is taken and given back on the pool thread by the call
        # itself, never by a wait that gave up, and a pass that finds it held takes
        # no scores rather than risk leaving a second thread behind.
        score = vector_store.score_consolidation_rows
        # Set on the pool thread when the claim is held; read only once the call returned.
        busy = False

        def _score_unless_one_runs(*args: Any, **kwargs: Any) -> list[float] | None:
            nonlocal busy
            if not _SCORER_IN_FLIGHT.acquire(blocking=False):
                busy = True
                logger.debug(
                    "Consolidation relevance scores for %s skipped: another "
                    "pass's scorer is still running",
                    key,
                )
                return None
            try:
                return score(*args, **kwargs)
            finally:
                _SCORER_IN_FLIGHT.release()

        deadline = _time.monotonic() + _SEMANTIC_RELEVANCE_EMBED_SECS_PER_CONSOLIDATION
        scores = await asyncio.wait_for(
            run_pool(
                _score_unless_one_runs,
                rows,
                [str(entry["value_json"]) for entry in entries],
                query_text,
                deadline=deadline,
            ),
            wait_secs,
        )
        if busy:
            return None, "busy"
        if vector_store.space_generation != fetched_in:
            # The rows' vectors predate a model swap the query's embed may not: a
            # cosine across two spaces is noise.
            return None, "space_changed"
    except TimeoutError:
        logger.warning(
            "Consolidation relevance scores for %s took over %.0fs; this pass "
            "picks its semantic block by rotation and recency alone",
            key,
            wait_secs,
        )
        return None, "timeout"
    except Exception:
        logger.debug("Consolidation relevance signal unavailable for %s", key, exc_info=True)
        return None, "error"
    return scores, None

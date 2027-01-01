"""Pair the patrol shadow's wakes with the old patrol's, and list what only one side has.

Read-only: it opens the shadow's records (:mod:`kiro_crew.events.ledger_shadow_store`)
with SQLite's read-only mode and writes nothing. Two wakes pair when they name the same
board, item and reason (the floor and the backstop count as one) and lie at most
:data:`TOLERANCE_SECS` apart, matched in time order. A shadow wake left over while its
board's old patrol was not active (stopped, held or gone, by the last ``state:`` row at
or before it, read from before the window too) is counted as ``old side stopped``, not
as a wake only one side has.

Rows made under different clocks (``ledger_shadow_store.CLOCK_NAMES``) are never paired
with each other: each clock's rows are paired and printed apart. An old stale or recheck
wake the shadow did not give, whose item the shadow found already answered at its next
look (a ``fixed:`` row after it, before the next old wake of that item), is counted as ``fixed before the
shadow looked``, not as a wake only the old side has. The old patrol's ticks that gave no
turn (``tick:quiet``, ``tick:refused``) are counted, and each refused one listed.

Run it where the gateway's data home is readable (an agent's sandbox hides the
``events`` folder): ``python -m kiro_crew.events.ledger_report [--hours N] [--json]``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS as TICK_SECS
from kiro_crew.events.ledger_shadow_store import (
    CLOCK_NAMES,
    FIXED_PREFIX,
    SIDE_OLD,
    SIDE_SHADOW,
    STATE_PREFIX,
    TICK_PREFIX,
    Wake,
    read_wakes,
    store_path,
)
from kiro_crew.events.ledger_source import ANSWERABLE, REASON_BACKSTOP, REASON_FLOOR

#: The farthest apart two wakes may be and still pair: one patrol tick.
TOLERANCE_SECS = float(TICK_SECS)
#: The pairing kind of a floor or backstop wake.
QUIET_FLOOR = "floor|backstop"
#: The old states that mean its patrol is running.
_ACTIVE = STATE_PREFIX + "active"


@dataclass
class Pairing:
    """What :func:`pair` found."""

    paired: list[tuple[Wake, Wake]] = field(default_factory=list)
    only_old: list[Wake] = field(default_factory=list)
    only_shadow: list[Wake] = field(default_factory=list)
    old_stopped: list[Wake] = field(default_factory=list)
    fixed_before_look: list[Wake] = field(default_factory=list)
    old_quiet_ticks: int = 0
    old_refused: list[Wake] = field(default_factory=list)

    def summary(self) -> dict[str, object]:
        gaps = [abs(s.ts - o.ts) for o, s in self.paired]
        return {
            "paired": len(self.paired),
            "only_old": len(self.only_old),
            "only_shadow": len(self.only_shadow),
            "old_stopped": len(self.old_stopped),
            "fixed_before_look": len(self.fixed_before_look),
            "old_quiet_ticks": self.old_quiet_ticks,
            "old_refused_ticks": len(self.old_refused),
            "max_gap_secs": round(max(gaps), 1) if gaps else 0.0,
        }


def _old_down(states: list[Wake], ts: float) -> bool:
    """Whether the board's old patrol was not active at *ts*, by its last state row."""
    last = None
    for row in states:
        if row.ts > ts:
            break
        last = row
    return last is not None and last.reason != _ACTIVE


def _kind(reason: str) -> str:
    """What two wakes must share to pair. The floor and the backstop are one quiet-floor
    turn: which one a side names depends on when its turn landed against the 2 h line."""
    return QUIET_FLOOR if reason in (REASON_FLOOR, REASON_BACKSTOP) else reason


def _was_answered(old: Wake, olds: list[Wake], fixed: list[Wake]) -> bool:
    """Whether the shadow found *old*'s item answered at its first look after it: a
    ``fixed:`` row after *old* and before the next old wake of the same item and kind
    (the look can wait out a long turn, so no time bound applies)."""
    want = FIXED_PREFIX + old.reason
    later = [o.ts for o in olds if o.ts > old.ts]
    until = min(later) if later else float("inf")
    return any(
        f.board == old.board and f.item == old.item and f.reason == want and old.ts <= f.ts < until
        for f in fixed
    )


def pair(rows: list[Wake], *, tolerance: float = TOLERANCE_SECS) -> Pairing:
    """Pair *rows* (oldest first). Pure.

    Within each board, item and kind, both sides are walked in time order and each wake
    takes the earliest counterpart still unpaired within *tolerance*. A shadow wake left
    over while the board's old patrol was not active is ``old side stopped``; an old
    stale or recheck wake left over that the shadow found answered at its first look
    after it is ``fixed before the shadow looked``. Two wakes of different clocks never pair; :func:`by_clock`
    splits the rows so each clock is also counted apart.
    """
    result = Pairing()
    states: dict[str, list[Wake]] = {}
    fixed: list[Wake] = []
    groups: dict[tuple[int, str, str, str], dict[str, list[Wake]]] = {}
    for row in sorted(rows, key=lambda r: r.ts):
        if row.reason.startswith(STATE_PREFIX):
            if row.side == SIDE_OLD:
                states.setdefault(row.board, []).append(row)
            continue
        if row.reason.startswith(FIXED_PREFIX):
            fixed.append(row)
            continue
        if row.reason.startswith(TICK_PREFIX):
            if row.reason == TICK_PREFIX + "refused":
                result.old_refused.append(row)
            elif row.reason == TICK_PREFIX + "quiet":
                result.old_quiet_ticks += 1
            continue
        sides = groups.setdefault((row.clock, row.board, row.item, _kind(row.reason)), {})
        sides.setdefault(row.side, []).append(row)
    peers: dict[int, list[Wake]] = {}
    for (_clock, board, _item, _kind_), sides in sorted(groups.items()):
        olds, shadows = sides.get(SIDE_OLD, []), sides.get(SIDE_SHADOW, [])
        peers.update((id(o), olds) for o in olds)
        i = j = 0
        left: list[Wake] = []
        while i < len(olds) and j < len(shadows):
            old, shadow = olds[i], shadows[j]
            if abs(shadow.ts - old.ts) <= tolerance:
                result.paired.append((old, shadow))
                i, j = i + 1, j + 1
            elif shadow.ts < old.ts:
                left.append(shadow)
                j += 1
            else:
                result.only_old.append(old)
                i += 1
        result.only_old.extend(olds[i:])
        for shadow in left + shadows[j:]:
            if _old_down(states.get(board, []), shadow.ts):
                result.old_stopped.append(shadow)
            else:
                result.only_shadow.append(shadow)
    kept: list[Wake] = []
    for old in result.only_old:
        answered = old.reason in ANSWERABLE and _was_answered(old, peers[id(old)], fixed)
        (result.fixed_before_look if answered else kept).append(old)
    result.only_old = kept
    return result


def by_clock(rows: list[Wake], *, tolerance: float = TOLERANCE_SECS) -> dict[int, Pairing]:
    """Each clock's rows paired on their own, newest clock first. The old patrol's
    state rows are facts about it, whatever clock wrote them, so every clock reads them."""
    clocks = sorted({r.clock for r in rows if not r.reason.startswith(STATE_PREFIX)}, reverse=True)
    states = [r for r in rows if r.reason.startswith(STATE_PREFIX)]
    return {
        clock: pair(
            states
            + [r for r in rows if r.clock == clock and not r.reason.startswith(STATE_PREFIX)],
            tolerance=tolerance,
        )
        for clock in clocks
    }


def clock_name(clock: int) -> str:
    return CLOCK_NAMES.get(clock, f"clock-{clock}")


def _line(row: Wake) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(row.ts))
    return f"  {stamp}Z  {row.board}  {row.item or '-'}  {row.reason}"


def render(result: Pairing) -> str:
    """The pairing as plain text: the counts, then each list."""
    lines = [" ".join(f"{k}={v}" for k, v in result.summary().items())]
    for title, items in (
        ("only old", result.only_old),
        ("only shadow", result.only_shadow),
        ("old side stopped", result.old_stopped),
        ("fixed before the shadow looked", result.fixed_before_look),
        ("old refused ticks", result.old_refused),
    ):
        lines.append(f"{title}: {len(items)}")
        lines.extend(_line(row) for row in items)
    return "\n".join(lines)


def render_clocks(results: dict[int, Pairing]) -> str:
    """Each clock's pairing under its own heading; these are not comparable."""
    if not results:
        return render(Pairing())
    return "\n\n".join(
        f"clock {clock_name(clock)}:\n{render(result)}" for clock, result in results.items()
    )


def main(argv: list[str] | None = None) -> int:
    from kiro_crew.config.paths import data_home

    parser = argparse.ArgumentParser(prog="python -m kiro_crew.events.ledger_report")
    parser.add_argument("--hours", type=float, default=24.0, help="how far back to read")
    parser.add_argument("--json", action="store_true", help="print the counts as JSON")
    parser.add_argument("--path", type=Path, default=None, help="the records file")
    args = parser.parse_args(argv)
    path = args.path or store_path(data_home())
    results = by_clock(read_wakes(path, since=time.time() - args.hours * 3600.0))
    if args.json:
        print(json.dumps({clock_name(c): r.summary() for c, r in results.items()}))
    else:
        print(render_clocks(results))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    sys.exit(main())

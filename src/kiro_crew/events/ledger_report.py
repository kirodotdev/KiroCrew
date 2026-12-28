"""Pair the patrol shadow's wakes with the old patrol's, and list what only one side has.

Read-only: it opens the shadow's records (:mod:`kiro_crew.events.ledger_shadow_store`)
with SQLite's read-only mode and writes nothing. Two wakes pair when they name the same
board, item and reason (the floor and the backstop count as one) and lie at most
:data:`TOLERANCE_SECS` apart, matched in time order. A shadow wake left over while its
board's old patrol was not active (stopped, held or gone, by the last ``state:`` row at
or before it, read from before the window too) is counted as ``old side stopped``, not
as a wake only one side has.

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
    SIDE_OLD,
    SIDE_SHADOW,
    STATE_PREFIX,
    Wake,
    read_wakes,
    store_path,
)
from kiro_crew.events.ledger_source import REASON_BACKSTOP, REASON_FLOOR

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

    def summary(self) -> dict[str, object]:
        gaps = [abs(s.ts - o.ts) for o, s in self.paired]
        return {
            "paired": len(self.paired),
            "only_old": len(self.only_old),
            "only_shadow": len(self.only_shadow),
            "old_stopped": len(self.old_stopped),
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


def pair(rows: list[Wake], *, tolerance: float = TOLERANCE_SECS) -> Pairing:
    """Pair *rows* (oldest first). Pure.

    Within each board, item and kind, both sides are walked in time order and each wake
    takes the earliest counterpart still unpaired within *tolerance*. A shadow wake left
    over while the board's old patrol was not active is ``old side stopped``.
    """
    result = Pairing()
    states: dict[str, list[Wake]] = {}
    groups: dict[tuple[str, str, str], dict[str, list[Wake]]] = {}
    for row in sorted(rows, key=lambda r: r.ts):
        if row.reason.startswith(STATE_PREFIX):
            if row.side == SIDE_OLD:
                states.setdefault(row.board, []).append(row)
            continue
        sides = groups.setdefault((row.board, row.item, _kind(row.reason)), {})
        sides.setdefault(row.side, []).append(row)
    for (board, _item, _kind_), sides in sorted(groups.items()):
        olds, shadows = sides.get(SIDE_OLD, []), sides.get(SIDE_SHADOW, [])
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
    return result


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
    ):
        lines.append(f"{title}: {len(items)}")
        lines.extend(_line(row) for row in items)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from kiro_crew.config.paths import data_home

    parser = argparse.ArgumentParser(prog="python -m kiro_crew.events.ledger_report")
    parser.add_argument("--hours", type=float, default=24.0, help="how far back to read")
    parser.add_argument("--json", action="store_true", help="print the counts as JSON")
    parser.add_argument("--path", type=Path, default=None, help="the records file")
    args = parser.parse_args(argv)
    path = args.path or store_path(data_home())
    result = pair(read_wakes(path, since=time.time() - args.hours * 3600.0))
    print(json.dumps(result.summary()) if args.json else render(result))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    sys.exit(main())

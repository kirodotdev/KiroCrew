"""Which of a store's lessons the recorded prompts carried: ``kirocrew memory shown``.

A dashboard turn whose prompt carries a lesson block writes one receipt line naming the lesson
keys of that block (:mod:`kiro_crew.injection_receipts`). This module counts, for every lesson a
store still holds, the lines whose blocks name it and the time of the last one; a recall or
re-teach line names no block. It reads the shards and the store's file ``mode=ro``, writing nothing.

Receipts cover dashboard turns only. A channel, cron, heartbeat, hook or CLI turn and an
incognito or temporary chat write none, so a lesson in no recorded prompt is not proven unused.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from sqlite3 import Error as StdlibSQLiteError
from typing import Any, Final

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.injection_receipts import FINDINGS, LESSONS, TURN_LESSONS
from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
from kiro_crew.memory_item_identity import TIER_FINDINGS
from kiro_crew.memory_lesson_dedup import lesson_item
from kiro_crew.memory_shadow_report import _instant
from kiro_crew.sqlite_uri import read_only_uri

#: The receipt fields that name lesson keys a prompt carried.
BLOCKS: Final[tuple[str, ...]] = (LESSONS, FINDINGS, TURN_LESSONS)
TAUGHT: Final = "taught"
INFERRED: Final = "inferred"
FINDING: Final = "finding"
#: Report order, what a person taught first, and each group's label.
LABELS: Final[dict[str, str]] = {
    TAUGHT: "standing rules, taught",
    INFERRED: "standing rules, inferred",
    FINDING: "findings",
}
GROUPS: Final[tuple[str, ...]] = tuple(LABELS)
_LESSONS_SQL: Final = (
    "SELECT key, value_json, source, created_at FROM semantic_memory "
    "WHERE is_deleted = 0 AND key LIKE 'lesson.%' ORDER BY created_at DESC, key"
)


def read_shown(
    receipt_dir: Path, store: str, since: datetime | None
) -> tuple[int, datetime | None, dict[str, tuple[int, datetime]]]:
    """``(lines, first line's time, {key: (lines naming it, last time)})`` for *store*.

    Every shard is read and each line is judged by its own ``ts``. A line that is not a mapping,
    has no readable time, names no lesson or belongs to another store is skipped.
    """
    lines = 0
    first: datetime | None = None
    shown: dict[str, tuple[int, datetime]] = {}
    try:
        shards = sorted(receipt_dir.glob("*.jsonl"))
    except OSError:
        return lines, first, shown
    for shard in shards:
        try:
            text = shard.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in text.splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(line, dict) or (line.get("memory_store") or "default") != store:
                continue
            at = _instant(line.get("ts"))
            if at is None or (since is not None and at < since):
                continue
            keys = {
                k
                for b in BLOCKS
                if isinstance(line.get(b), list)
                for k in line[b]
                if isinstance(k, str)
            }
            if not keys:
                continue
            lines += 1
            first = at if first is None or at < first else first
            for key in keys:
                count, last = shown.get(key, (0, at))
                shown[key] = (count + 1, max(last, at))
    return lines, first, shown


def read_lessons(db_path: Path) -> list[dict[str, Any]]:
    """The store's live lessons, newest first: key, group, rule text and creation time."""
    try:
        conn = sqlite3.connect(read_only_uri(db_path.resolve()), uri=True)
    except (sqlite3.Error, StdlibSQLiteError):
        return []
    try:
        rows = conn.execute(_LESSONS_SQL).fetchall()
    except (sqlite3.Error, StdlibSQLiteError):
        return []
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for key, value_json, source, created_at in rows:
        value = decode_lesson_value(value_json)
        if value is UNREADABLE:
            continue
        item = lesson_item(str(key), value, source=str(source or ""))
        if item is None:
            continue
        if item.tier == TIER_FINDINGS:
            group = FINDING
        elif item.user_taught:
            group = TAUGHT
        else:
            group = INFERRED
        out.append({"key": item.key, "group": group, "rule": item.text, "created_at": created_at})
    return out


def build_report(
    *, store: str, receipt_dir: Path, db_path: Path, since: datetime | None
) -> dict[str, Any]:
    """The exposure report for *store*: totals per group and one row per stored lesson."""
    lines, first, shown = read_shown(receipt_dir, store, since)
    lessons = read_lessons(db_path)
    totals = {group: {"stored": 0, "shown": 0} for group in GROUPS}
    for lesson in lessons:
        count, last = shown.get(lesson["key"], (0, None))
        lesson["shown"] = count
        lesson["last_shown"] = last.isoformat() if last else None
        totals[lesson["group"]]["stored"] += 1
        totals[lesson["group"]]["shown"] += 1 if count else 0
    return {
        "store": store,
        "since": since.isoformat() if since else None,
        "first_receipt": first.isoformat() if first else None,
        "receipts": lines,
        "totals": totals,
        "lessons": lessons,
    }


def render_text(report: dict[str, Any], *, limit: int = 20) -> list[str]:
    """The report as lines: the totals, then up to *limit* lessons no recorded prompt carried."""
    if not report["receipts"]:
        return [
            f"No receipt names a lesson of store {report['store']} in this window: "
            "nothing to count. Receipts are written by dashboard turns only."
        ]
    window = report["since"] or report["first_receipt"]
    out = [
        f"Lessons the recorded prompts carried, store {report['store']}, since {window[:10]}: "
        f"{report['receipts']} receipt line(s).",
        f"  {'':<26}{'stored':>8}{'shown':>8}{'never':>8}",
    ]
    for group in GROUPS:
        total = report["totals"][group]
        never = total["stored"] - total["shown"]
        out.append(f"  {LABELS[group]:<26}{total['stored']:>8}{total['shown']:>8}{never:>8}")
    never_shown = [row for row in report["lessons"] if not row["shown"]]
    never_shown.sort(key=lambda row: GROUPS.index(row["group"]))
    if never_shown:
        out.append(f"In no recorded prompt, {min(limit, len(never_shown))} of {len(never_shown)}:")
        for row in never_shown[:limit]:
            created = str(row["created_at"] or "")[:10]
            out.append(f"  {row['key']}  {row['group']:<8}  {created}  {row['rule'][:80]}")
    out.append(
        "Receipts cover dashboard turns only; a channel, cron or CLI turn and an incognito "
        "chat write none."
    )
    return out

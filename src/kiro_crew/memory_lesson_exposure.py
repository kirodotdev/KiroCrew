"""Which of a store's lessons the recorded prompts carried: ``kirocrew memory shown``.

A dashboard turn whose prompt carries a lesson block writes one receipt line naming the lesson
keys of that block (:mod:`kiro_crew.injection_receipts`). This module counts, for every lesson a
store still holds, the lines whose blocks name it and the time of the last one; a recall or
re-teach line names no block. A re-teach (``learn_add``) line is counted apart, as the lessons it
names taught again, and so is a recall (``memory_recall``) line, as the lessons it names: the
list of lessons no prompt carried marks each of them ``recalled Nx``. A prompt line also carries,
for the standing rules and for the findings, how many lessons its block left out: those over the
block's size budget, or every finding when the block withheld them as unrelated to the request.
Of the prompt lines that name a lesson, the report counts those that left some out and the
largest count in one; a line that names none is skipped with its counts. A line carries a count
and no key, so the report cannot say which lessons those were. It reads the
shards and the store's file ``mode=ro``, writing nothing.

Prompt receipts cover dashboard turns only. A channel, cron, heartbeat, hook or CLI turn and an
incognito or temporary chat write none, so a lesson in no recorded prompt is not proven unused.
A recall line is written only while a memory stage is on and never for an incognito chat. It names
lessons the recall ranked, not the ones its reply held, so the mark says recall lines name a
lesson, not that it reached the agent or was used, and a lesson without the mark was not
necessarily left unrecalled. With no ``since``, every recall line read is counted, also one older
than the first prompt line.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from sqlite3 import Error as StdlibSQLiteError
from typing import Any, Final

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.injection_receipts import FINDINGS, LEARN_ADD, LESSONS, RECALL, TURN_LESSONS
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
_Counts = dict[str, tuple[int, datetime]]
#: Each count of left-out lessons a prompt line carries: its field, its report key, its label.
_LEFT_OUT: Final[dict[str, tuple[str, str]]] = {
    f"{LESSONS}_omitted": ("rules", "standing rules"),
    f"{FINDINGS}_omitted": ("findings", "findings"),
}


def _count(found: dict[str, tuple[int, datetime]], keys: set[str], at: datetime) -> None:
    for key in keys:
        count, last = found.get(key, (0, at))
        found[key] = (count + 1, max(last, at))


def _outcome_ids(line: dict[str, Any], kind: str) -> set[str]:
    field = line.get(kind)
    ids = field.get("ids") if isinstance(field, dict) else None
    return {k for k in ids if isinstance(k, str)} if isinstance(ids, list) else set()


def _count_left_out(left_out: dict[str, tuple[int, int]], line: dict[str, Any]) -> None:
    for field, (kind, _) in _LEFT_OUT.items():
        count = line.get(field)
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            lines, most = left_out[kind]
            left_out[kind] = (lines + 1, max(most, count))


def read_shown(
    receipt_dir: Path, store: str, since: datetime | None
) -> tuple[int, datetime | None, _Counts, _Counts, _Counts, dict[str, tuple[int, int]]]:
    """``(prompt lines, first time, shown, retaught, recalled, left out)`` for *store*.

    *shown*, *retaught* and *recalled* map a lesson key to ``(lines naming it, last time)``: the
    prompt lines whose lesson blocks name it, the ``learn_add`` outcome lines that name it (a
    newly taught lesson came within the re-teach bar of it) and the ``recall`` outcome lines that
    name it (a ``memory_recall`` ranked it). The first time is that of the earliest line of
    the first two kinds; a recall line moves neither it nor the prompt-line count. One pass: every
    shard is read and each line is judged by its own ``ts``. A line that is not a mapping, has no
    readable time, names no lesson or belongs to another store is skipped.
    *left out* maps ``rules`` and ``findings`` to ``(prompt lines whose block left some out, the
    largest count in one)``, read from the prompt lines counted here and from no other line.
    A ``learn_add`` line names every stored lesson within the re-teach similarity bar, in any
    scope, so one taught lesson can count for several stored ones; and a line exists only while a
    memory stage observes, within a per-day budget. A re-teach count is a count of similarity
    matches, neither a floor nor exact.
    """
    lines = 0
    first: datetime | None = None
    shown: _Counts = {}
    retaught: _Counts = {}
    recalled: _Counts = {}
    left_out = {kind: (0, 0) for kind, _ in _LEFT_OUT.values()}
    try:
        shards = sorted(receipt_dir.glob("*.jsonl"))
    except OSError:
        return lines, first, shown, retaught, recalled, left_out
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
            named = _outcome_ids(line, LEARN_ADD)
            _count(recalled, _outcome_ids(line, RECALL), at)
            keys = {
                k
                for b in BLOCKS
                if isinstance(line.get(b), list)
                for k in line[b]
                if isinstance(k, str)
            }
            if not keys and not named:
                continue
            first = at if first is None or at < first else first
            _count(retaught, named, at)
            if keys:
                lines += 1
                _count(shown, keys, at)
                _count_left_out(left_out, line)
    return lines, first, shown, retaught, recalled, left_out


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
    """The exposure report for *store*: totals per group, the counts of left-out lessons and
    one row per stored lesson."""
    lines, first, shown, retaught, recalled, left_out = read_shown(receipt_dir, store, since)
    lessons = read_lessons(db_path)
    totals = {group: {"stored": 0, "shown": 0, "retaught": 0} for group in GROUPS}
    for lesson in lessons:
        count, last = shown.get(lesson["key"], (0, None))
        lesson["shown"] = count
        lesson["last_shown"] = last.isoformat() if last else None
        again, last_again = retaught.get(lesson["key"], (0, None))
        lesson["retaught"] = again
        lesson["last_retaught"] = last_again.isoformat() if last_again else None
        lesson["recalled"] = recalled.get(lesson["key"], (0, None))[0]
        totals[lesson["group"]]["stored"] += 1
        totals[lesson["group"]]["shown"] += 1 if count else 0
        totals[lesson["group"]]["retaught"] += 1 if again else 0
    return {
        "store": store,
        "since": since.isoformat() if since else None,
        "first_receipt": first.isoformat() if first else None,
        "receipts": lines,
        "totals": totals,
        "left_out": {kind: {"lines": n, "most": most} for kind, (n, most) in left_out.items()},
        "lessons": lessons,
    }


def render_text(report: dict[str, Any], *, limit: int = 20) -> list[str]:
    """The report as lines: the totals, the left-out line when a counted prompt line left a
    lesson out, then up to *limit* lessons of each of its two lists."""
    again = sorted(
        (row for row in report["lessons"] if row["retaught"]), key=lambda row: -row["retaught"]
    )
    if not report["receipts"] and not again:
        return [
            f"No prompt or re-teach receipt names a lesson of store {report['store']} in this "
            "window, so no lesson is counted. A prompt receipt that names none is not counted, "
            "and neither is what it left out. Prompt receipts are written by dashboard turns only."
        ]
    window = report["since"] or report["first_receipt"]
    out = [
        f"Lessons the recorded prompts carried, store {report['store']}, since {window[:10]}: "
        f"{report['receipts']} receipt line(s).",
        f"  {'':<26}{'stored':>8}{'shown':>8}{'never':>8}{'again':>8}",
    ]
    for group in GROUPS:
        total = report["totals"][group]
        never = total["stored"] - total["shown"]
        out.append(
            f"  {LABELS[group]:<26}{total['stored']:>8}{total['shown']:>8}{never:>8}"
            f"{total['retaught']:>8}"
        )
    left = [
        f"{label} in {report['left_out'][kind]['lines']} line(s), "
        f"at most {report['left_out'][kind]['most']} in one"
        for kind, label in _LEFT_OUT.values()
        if report["left_out"][kind]["lines"]
    ]
    if left:
        out.append(f"Left out of those prompts' lesson blocks: {'; '.join(left)}.")
    never_shown = [row for row in report["lessons"] if not row["shown"]]
    never_shown.sort(key=lambda row: GROUPS.index(row["group"]))
    if never_shown:
        out.append(f"In no recorded prompt, {min(limit, len(never_shown))} of {len(never_shown)}:")
        for row in never_shown[:limit]:
            created = str(row["created_at"] or "")[:10]
            mark = f"recalled {row['recalled']}x  " if row["recalled"] else ""
            out.append(f"  {row['key']}  {row['group']:<8}  {created}  {mark}{row['rule'][:80]}")
    if again:
        out.append(f"Taught again, {min(limit, len(again))} of {len(again)}:")
        for row in again[:limit]:
            out.append(f"  {row['key']}  {row['group']:<8}  {row['retaught']}x  {row['rule'][:80]}")
    out.append(
        "Prompt receipts cover dashboard turns only; a channel, cron or CLI turn and an "
        "incognito chat write none. 'again' counts the stored lessons a newly taught lesson "
        "came close to, and 'Nx' the recorded matches for each, in any scope, recorded only "
        "while a memory stage is on: an estimate, not an exact count."
    )
    if left:
        out.append(
            "'Left out' reads the count each of those receipt lines carries of the lessons its "
            "block did not hold: standing rules over the block's size budget, findings over "
            "theirs or all of them when the block withheld them as unrelated to the request. "
            "A line carries a count and no key, so a lesson listed here was not necessarily "
            "among them."
        )
    if any(row["recalled"] for row in never_shown[:limit]):
        out.append(
            "'recalled Nx' marks a lesson no recorded prompt carried that N memory_recall "
            "receipts name. A receipt names lessons the recall ranked, not the ones its reply "
            "held, so it is not proof that the lesson reached the agent or was used. Those "
            "receipts are written only while a memory stage is on and never for an incognito "
            "chat. With no --since, every retained recall receipt is counted, also one older "
            "than the date in the first line."
        )
    return out

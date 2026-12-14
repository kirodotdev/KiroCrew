"""``kirocrew memory shadow report``: what each memory stage's new policy would change.

Read-only. It reads only what the stages already record and writes nothing:
the write stages (tier policy, fact origin gate, preference kind
routing, private dedup, Dreaming) from the store's ``memory_meta`` counter rows (``<prefix>counts:<day>``)
and window keys (``rules_changed_at``, ``rules_version``), through a
``mode=ro`` connection, and the session-start and outcome lines of the
injection receipts under ``<data home>/usage/injections``.

The report carries ids-free counts only. The counters come from ``read_meta``,
which never selects a sample row, an id row or the Dreaming approval list. The
outcome scorecard comes from ``read_trace``, which pulls only the ``key``,
``path``, ``sk``, ``at`` and ``ts`` fields out of the id and control rows inside
SQLite (``json_each``), so an entry's value text never leaves the database. A missing or unreadable source is "no data", never an error.

Session starts come from the receipts (``phase == "session_start"`` lines of the
store) since each stage's window start.

The scorecard joins what a stage would drop with what followed
(:mod:`kiro_crew.memory_shadow_trace`). A dropped item is *missed* when a later
outcome line names its key: a ``memory_recall`` that ranked it in the first
:data:`USED_RANK` of its block (lessons and facts are ranked apart), or a
``learn_add`` that came within the re-teach bar of it. A write stage changes the
store, so its item is the key and any later outcome counts. The control, rows
the stage keeps (every kept key for a write stage), is scored the same way.
Only outcome lines and control entries of the current trace version
(``TRACE_VERSION``) count, and the window of every traced stage opens no earlier
than that version's first outcome line (the stage log's ``started_at``), so a
card never mixes an older trace's counts with this one's. Verdict: ``wait`` until the bar (:data:`DAYS_BAR` days,
:data:`SESSIONS_BAR` session starts), a control sample and at least one outcome
line in the window exist; then ``pass`` when the miss rate is at
most :data:`MISS_BAR` and at most the control's, else ``fail``.

``inject_lessons_per_turn`` adds rather than drops, and records on the receipts,
not in the store: its days, seen and changed come from the named store's counters
in the receipts' ``stage-log.json``, which keep counting past the sample caps;
its tallies and scorecard come from the sampled follow-up lines. Its *miss* is a lesson ``enforce`` would
have added that a later outcome of the SAME session named (recalled or re-taught):
a lesson ``off`` withheld that the session needed. Its control is a hashed sample
of the session-start lessons (``lessons`` on ``session_start`` lines), scored the
same way. A high miss rate argues for the stage, so it passes when at least one
would-add lesson was needed and its rate is at least the control's.

``lesson_topic_index`` is scored the same way, from its session-start lines. Its
unit is a rule in a topic the index would name, by its hashed tag: *missed* when a
later ``memory_recall`` of the same session delivered it or a ``learn_add`` of the
same session re-taught it. Its card also splits those two outcomes.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Error as StdlibSQLiteError
from typing import Any, Final

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config import memory_sections as _modes
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

#: The RFC's bar before a stage may move to enforce: days observed and session starts.
DAYS_BAR: Final = 14
SESSIONS_BAR: Final = 200
#: The most a stage may miss of what it drops: one item in :data:`_MISS_BAR_ITEMS`.
_MISS_BAR_ITEMS: Final = 100
MISS_BAR: Final = 1 / _MISS_BAR_ITEMS
#: A recall names an item as used only when it ranks among the first this many of
#: its block (lessons and facts are separate relevance-ordered blocks). Every
#: returned row reaches the model and a recall returns 3 to 8 keys, so rank is a
#: proxy for use, not proof: it drops the tail of a block, nothing more.
USED_RANK: Final = 2

VERDICT_OFF: Final = "off"
VERDICT_WAIT: Final = "wait"
VERDICT_PASS: Final = "pass"
VERDICT_FAIL: Final = "fail"

STATUS_OFF: Final = "off"
STATUS_WAITING: Final = "waiting"
STATUS_ENOUGH: Final = "enough data"

_SHADOW_MODE: Final = "shadow"
_SESSION_START: Final = "session_start"


@dataclass(frozen=True)
class Stage:
    """One stage: its ``memory.<name>`` flag, where it records, and its known bias."""

    name: str
    source: str
    mode_from: Callable[[object], str]
    bias: str = ""
    #: The id-row ``path`` values that are a drop or demotion; ``None`` for every entry.
    drop_paths: tuple[str, ...] | None = None


STAGES: Final[tuple[Stage, ...]] = (
    Stage(
        "lesson_tier_policy",
        "memory_tier_log:",
        _modes.lesson_tier_policy_mode_from,
        drop_paths=("consolidation",),
    ),
    Stage("fact_origin_gate", "memory_fact_origin_log:", _modes.fact_origin_gate_mode_from),
    Stage(
        "pref_kind_routing",
        "memory_pref_kind_log:",
        _modes.pref_kind_routing_mode_from,
        bias=(
            "seen = pref.* / user.* items labelled, changed = labelled state "
            "(enforce would skip); miss = skipped keys a later recall or re-teach "
            "named, ctrl = every kept key"
        ),
    ),
    Stage("member_lesson_dedup", "memory_dedup_log:", _modes.member_lesson_dedup_mode_from),
    Stage("dream", "memory_dream:", _modes.dream_mode_from),
    Stage(
        "inject_lessons_per_turn",
        "receipts:inject_lessons_per_turn",
        _modes.inject_lessons_per_turn_mode_from,
        bias=(
            "seen = sampled follow-up turns, changed = lessons enforce would add, "
            "rate = sampled turns that would get a block; miss = would-add lessons "
            "the same session later recalled or re-taught (needed, withheld by off), "
            "ctrl = the same for session-start lessons; passes when miss > 0 and >= ctrl"
        ),
    ),
    Stage(
        "lesson_triggers",
        "memory_lesson_trigger_log:",
        _modes.lesson_triggers_mode_from,
        bias=(
            "seen = tool calls checked against lessons that carry a trigger, "
            "changed = calls a trigger matched; shadow shows and refuses nothing"
        ),
    ),
    Stage(
        "lesson_topic_index",
        "receipts:lesson_topic_index",
        _modes.lesson_topic_index_mode_from,
        bias=(
            "seen = sampled session starts with an index, changed = rules the index "
            "would name; miss = indexed rules the same session later recalled or "
            "re-taught, ctrl = the same for session-start lessons; shadow shows no "
            "index, so recalls here are the baseline enforce must beat"
        ),
    ),
)
STAGE_NAMES: Final[tuple[str, ...]] = tuple(s.name for s in STAGES)
#: Stages with no outcome trace to join.
_UNTRACED: Final[frozenset[str]] = frozenset({"lesson_triggers"})
_DREAM: Final = "dream"
#: Kinds that change no row, so only labels can judge them.
_DREAM_LABEL_ONLY: Final = frozenset({"numbered_family"})
#: Items each side of a Dreaming kind needs before it can pass: with no miss in
#: ``n`` items the 95% upper bound on the miss rate is about ``3/n`` (rule of
#: three), so ``n`` must reach ``3 / MISS_BAR`` before a zero says "under the bar".
DREAM_ITEMS_BAR: Final = 3 * _MISS_BAR_ITEMS
#: Stages that record on the injection receipts instead of the store's ``memory_meta``.
_RECEIPT_STAGES: Final = frozenset({"inject_lessons_per_turn", "lesson_topic_index"})
_PER_TURN: Final = "inject_lessons_per_turn"
_TOPIC_INDEX: Final = "lesson_topic_index"
_STAGE_LOG_NAME: Final = "stage-log.json"
#: Outcome receipt kinds, as :mod:`kiro_crew.injection_receipts` names them.
_OUTCOMES: Final = ("recall", "learn_add")


# ── Parsing helpers ─────────────────────────────────────────────────────────


def _count(raw: object) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


def _dict(raw: object) -> dict:
    return raw if isinstance(raw, dict) else {}


def _instant(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _day(raw: object) -> str | None:
    """*raw* when it is a ``YYYY-MM-DD`` day, else ``None``."""
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def parse_since(raw: str | None, *, today: date | None = None) -> datetime | None:
    """``--since``: a ``YYYY-MM-DD`` day or ``<n>d`` days back, as a UTC instant.

    Raises ``ValueError`` on anything else, which the CLI prints as one line.
    """
    if raw is None:
        return None
    text = raw.strip()
    if text.endswith("d") and text[:-1].isdigit():
        start = (today or datetime.now(timezone.utc).date()) - timedelta(days=int(text[:-1]))
    else:
        try:
            start = date.fromisoformat(text)
        except ValueError:
            raise ValueError(f"--since wants YYYY-MM-DD or <n>d, not {raw!r}") from None
    return datetime(start.year, start.month, start.day, tzinfo=timezone.utc)


# ── Readers (read-only) ─────────────────────────────────────────────────────


def read_receipts(receipt_dir: Path, since: datetime | None) -> list[dict]:
    """The receipt lines at or after *since*, keeping only the fields the report reads.

    Shards are named by local day, so a shard one day before *since* is still read
    and each line is filtered on its own ``ts``.
    """
    keep = (
        "ts",
        "session_key",
        "sk",
        "phase",
        "memory_store",
        "lessons",
        _PER_TURN,
        _TOPIC_INDEX,
        *_OUTCOMES,
    )
    floor = (since.date() - timedelta(days=1)).isoformat() if since else ""
    lines: list[dict] = []
    try:
        shards = sorted(p for p in receipt_dir.glob("*.jsonl") if p.stem >= floor)
    except OSError:
        return lines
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
            if not isinstance(line, dict):
                continue
            at = _instant(line.get("ts"))
            if at is None or (since is not None and at < since):
                continue
            row = {k: line[k] for k in keep if k in line}
            row["ts"] = at
            lines.append(row)
    return lines


def read_meta(db_path: Path | None) -> dict[str, str]:
    """The counter and window keys of every write stage in *db_path*'s ``memory_meta``.

    Opened ``mode=ro``. Only ``counts:*`` rows and the window keys are selected, so a
    sample row, an id row or the Dreaming list (which may hold memory text) is never
    read. A missing file or table is ``{}``.
    """
    if db_path is None or not db_path.exists():
        return {}
    patterns: list[str] = []
    for stage in STAGES:
        if stage.name in _RECEIPT_STAGES:
            continue
        patterns.append(stage.source + "counts:*")
        patterns.append(stage.source + "rules_changed_at")
        patterns.append(stage.source + "rules_version")
        patterns.append(stage.source + "trace_started_at")
    where = " OR ".join("key GLOB ?" for _ in patterns)
    try:
        conn = sqlite3.connect(read_only_uri(db_path.resolve()), uri=True)
    except (sqlite3.Error, StdlibSQLiteError):
        return {}
    try:
        rows = conn.execute(
            f"SELECT key, value FROM memory_meta WHERE {where}", patterns
        )  # nosec B608
        return {str(k): str(v) for k, v in rows.fetchall()}
    except (sqlite3.Error, StdlibSQLiteError):
        logger.debug("no memory_meta in %s", db_path, exc_info=True)
        return {}
    finally:
        conn.close()


def read_trace(db_path: Path | None) -> list[tuple[str, str, dict]]:
    """``(row key, role, fields)`` for every id and control entry.

    Opened ``mode=ro``. ``json_each`` unpacks each row inside SQLite and only the
    ``key``, ``path``, ``sk``, ``at``, ``ts`` and ``trace`` fields are selected, so an entry's
    value text is never read. *role* is ``ids`` or ``control``. A missing file or
    table is ``[]``.
    """
    if db_path is None or not db_path.exists():
        return []
    patterns: list[str] = []
    for stage in STAGES:
        if stage.name in _UNTRACED or stage.name in _RECEIPT_STAGES:
            continue
        patterns.append(f"{stage.source}ids:*")
        patterns.append(f"{stage.source}control:*")
    where = " OR ".join("m.key GLOB ?" for _ in patterns)
    fields = ("key", "path", "sk", "at", "ts", "trace")
    select = ", ".join(f"json_extract(j.value, '$.{name}')" for name in fields)
    try:
        conn = sqlite3.connect(read_only_uri(db_path.resolve()), uri=True)
    except (sqlite3.Error, StdlibSQLiteError):
        return []
    out: list[tuple[str, str, dict]] = []
    try:
        rows = conn.execute(
            f"SELECT m.key, {select} FROM memory_meta m, "  # nosec B608: placeholders only
            "json_each(CASE WHEN json_valid(m.value) THEN m.value ELSE '[]' END) j "
            f"WHERE ({where}) AND j.type = 'object'",
            patterns,
        ).fetchall()
    except (sqlite3.Error, StdlibSQLiteError):
        logger.debug("no trace rows in %s", db_path, exc_info=True)
        return []
    finally:
        conn.close()
    for row in rows:
        row_key = str(row[0])
        role = row_key.rsplit(":", 2)[-2] if row_key.count(":") >= 2 else ""
        out.append((row_key, role, {n: v for n, v in zip(fields, row[1:]) if v is not None}))
    return out


_DREAM_LIST_SQL: Final = (
    "SELECT json_extract(p.value, '$.kind'), json_extract(p.value, '$.seen'), "
    "json_extract(p.value, '$.keys'), json_extract(p.value, '$.changes') "
    "FROM memory_meta m, json_each(CASE WHEN json_valid(m.value) THEN m.value ELSE '[]' END) p "
    "WHERE m.key = 'memory_dream:proposals' AND p.type = 'object'"
)
_LIVE_KEYS_SQL: Final = (
    "SELECT key FROM semantic_memory WHERE is_deleted = 0 "
    "AND (key LIKE 'lesson.%' OR key LIKE 'project.%')"
)


@dataclass
class DreamSource:
    """What the Dreaming cards read besides the counters and the ``ids:`` trace.

    *listed* holds each open proposal's kind, ``seen``, keys and changes (never its
    merged text); *live* the keys of every live lesson and ``project.*`` row.
    """

    listed: list[dict]
    live: list[str]


def read_dream(db_path: Path | None) -> DreamSource:
    """The open Dreaming list's ids and the live row keys, through a ``mode=ro`` connection.

    Only ``kind``, ``seen``, ``keys`` and ``changes`` are pulled out of each list entry
    inside SQLite, so a proposed merged sentence never leaves the database. A
    missing file or table reads as empty.
    """
    empty = DreamSource([], [])
    if db_path is None or not db_path.exists():
        return empty
    try:
        conn = sqlite3.connect(read_only_uri(db_path.resolve()), uri=True)
    except (sqlite3.Error, StdlibSQLiteError):
        return empty
    try:
        listed = []
        for kind, seen, keys, changes in conn.execute(_DREAM_LIST_SQL).fetchall():
            listed.append(
                {
                    "kind": kind,
                    "seen": seen,
                    "keys": _json_keys(keys),
                    "changes": _json_keys(changes),
                }
            )
        live = [str(k) for (k,) in conn.execute(_LIVE_KEYS_SQL).fetchall()]
    except (sqlite3.Error, StdlibSQLiteError):
        logger.debug("no Dreaming list in %s", db_path, exc_info=True)
        return empty
    finally:
        conn.close()
    return DreamSource(listed, live)


def _json_keys(raw: object) -> list[str]:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return []
    return [k for k in parsed if isinstance(k, str)] if isinstance(parsed, list) else []


# ── Outcome scoring ─────────────────────────────────────────────────────────


def _end_of_day(day: str | None) -> datetime | None:
    """An entry with no timestamp sits at the end of its row's day, so no outcome
    earlier that day is read as following it."""
    if day is None:
        return None
    start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    return start + timedelta(days=1) - timedelta(microseconds=1)


def _current(field: object) -> bool:
    """Whether an outcome field or control entry was written under this trace version."""
    from kiro_crew.memory_shadow_trace import TRACE_VERSION

    version = field.get("policy", field.get("trace")) if isinstance(field, dict) else None
    return _count(version) >= TRACE_VERSION


def _used_keys(kind: str, field: dict) -> list[str]:
    """The keys an outcome *field* counts: a recall's first :data:`USED_RANK` lessons
    and the facts it ranked below :data:`USED_RANK` in its facts block (by
    ``fact_ranks``, else by order); every key a re-teach names."""
    ids = field.get("ids")
    keys = [k for k in (ids if isinstance(ids, list) else ()) if isinstance(k, str)]
    if kind != "recall":
        return list(dict.fromkeys(keys))
    lessons = min(_count(field.get("lessons")), len(keys))
    facts = keys[lessons:]
    ranks = field.get("fact_ranks")
    if not (isinstance(ranks, list) and len(ranks) == len(facts)):
        ranks = list(range(len(facts)))
    used = [k for k, r in zip(facts, ranks) if isinstance(r, int) and 0 <= r < USED_RANK]
    return list(dict.fromkeys(keys[: min(lessons, USED_RANK)] + used))


def _outcome_lines(lines: list[dict], store: str) -> Iterable[tuple[dict, str, dict]]:
    """``(line, kind, field)`` for each current-version outcome line of *store*."""
    for line in lines:
        kind = line.get("phase")
        field = line.get(kind) if isinstance(kind, str) and kind in _OUTCOMES else None
        if (
            isinstance(kind, str)
            and isinstance(field, dict)
            and _store_matches(line, store)
            and _current(field)
        ):
            yield line, kind, field


def _outcomes(lines: list[dict], store: str) -> dict[str, list[tuple[datetime, str]]]:
    """``{memory key: [(ts, session tag), ...]}`` over the outcome lines of *store*
    that count a key as used (:func:`_used_keys`)."""
    out: dict[str, list[tuple[datetime, str]]] = {}
    for line, kind, field in _outcome_lines(lines, store):
        sk = line.get("sk")
        tag = sk if isinstance(sk, str) else ""
        for key in _used_keys(kind, field):
            out.setdefault(key, []).append((line["ts"], tag))
    return out


def _stage_trace_start(stage: Stage, meta: dict[str, str], stage_log: dict) -> datetime | None:
    """When *stage* began sampling under the current trace version, or ``None``.

    A write stage stamps ``<prefix>trace_started_at`` when it reopens its window
    for the version (``memory_shadow_trace.open_window``); a store-counted receipt
    stage restarts its stage-log window. Its samples from then on all mean the
    same thing, so its window opens at the earlier of this and the first
    current-version outcome line, even when that line comes later.
    """
    from kiro_crew.memory_shadow_trace import TRACE_VERSION

    if stage.name in _RECEIPT_STAGES:
        entry = _dict(_dict(stage_log.get("stages")).get(stage.name))
        if _count(entry.get("trace")) >= TRACE_VERSION:
            return _instant(entry.get("started_at"))
        return None
    return _instant(meta.get(stage.source + "trace_started_at"))


def _trace_start(stage_log: dict, lines: list[dict]) -> datetime | None:
    """When the current trace version's first outcome line was written, or ``None``.

    The stage log restarts an outcome kind's ``started_at`` when its policy changes,
    so this is the earliest such start among the outcome kinds already on this
    version. With no such entry (a missing or unreadable log), the earliest
    current-version outcome line read stands in.
    """
    starts = [
        _instant(entry.get("started_at"))
        for kind in _OUTCOMES
        if _current(entry := _dict(_dict(stage_log.get("stages")).get(kind)))
    ]
    first = min((at for at in starts if at is not None), default=None)
    if first is not None:
        return first
    return min(
        (
            line["ts"]
            for line in lines
            if line.get("phase") in _OUTCOMES and _current(line.get(line["phase"]))
        ),
        default=None,
    )


def _first_seen(units: dict, unit: tuple[str, str], at: datetime) -> None:
    if unit not in units or at < units[unit]:
        units[unit] = at


def _score(
    units: dict[tuple[str, str], datetime],
    outcomes: dict[str, list[tuple[datetime, str]]],
) -> dict:
    """Of *units* (``(session tag, key) -> first time``), how many a later outcome names.

    A unit with an empty tag counts an outcome of any session; one with a tag
    counts only an outcome of that session.
    """
    missed = 0
    for (tag, key), at in units.items():
        missed += any(ts > at and (not tag or sk == tag) for ts, sk in outcomes.get(key, ()))
    total = len(units)
    return {"items": total, "missed": missed, "rate": round(missed / total, 4) if total else None}


def _write_units(stage: Stage, trace: list, start) -> tuple[dict, dict]:
    dropped: dict = {}
    control: dict = {}
    for row_key, role, fields in trace:
        if not row_key.startswith(stage.source):
            continue
        key = fields.get("key")
        if not isinstance(key, str):
            continue
        at = _instant(fields.get("at") or fields.get("ts")) or _end_of_day(
            _day(row_key.rsplit(":", 1)[-1])
        )
        if at is None or (start is not None and at < start):
            continue
        if role == "control":
            if _current(fields):
                _first_seen(control, ("", key), at)
        elif stage.drop_paths is None or fields.get("path") in stage.drop_paths:
            _first_seen(dropped, ("", key), at)
    return dropped, control


def _over(missed: int, items: int, bar_missed: int, bar_items: int) -> bool:
    """``missed / items > bar_missed / bar_items`` without rounding either side."""
    return missed * bar_items > bar_missed * items


def _verdict(card: dict, outcomes_in_window: int) -> tuple[str, str]:
    if card["mode"] == "off":
        return VERDICT_OFF, ""
    if card["stage"] in _UNTRACED:
        return VERDICT_WAIT, "no outcome trace"
    if card["days"] < DAYS_BAR or card["sessions"] < SESSIONS_BAR:
        return (
            VERDICT_WAIT,
            f"{card['days']}/{DAYS_BAR} days, {card['sessions']}/{SESSIONS_BAR} sessions",
        )
    miss, ctrl = card["miss"], card["control"]
    if not ctrl["items"]:
        return VERDICT_WAIT, "no control sample"
    # No outcome line in the window means nothing was observed, not nothing missed.
    if not outcomes_in_window:
        return VERDICT_WAIT, "no outcome trace in window"
    if miss["items"] and _over(miss["missed"], miss["items"], 1, _MISS_BAR_ITEMS):
        return VERDICT_FAIL, f"miss {miss['missed'] / miss['items']:.2%} > {MISS_BAR:.0%}"
    if miss["items"] and _over(miss["missed"], miss["items"], ctrl["missed"], ctrl["items"]):
        return (
            VERDICT_FAIL,
            f"miss {miss['missed'] / miss['items']:.2%} > "
            f"control {ctrl['missed'] / ctrl['items']:.2%}",
        )
    return VERDICT_PASS, ""


# ── Per-stage scorecards ────────────────────────────────────────────────────


def _store_matches(line: dict, store: str) -> bool:
    return (line.get("memory_store") or "default") == store


def _session_starts(lines: Iterable[dict], store: str, start: datetime | None) -> int:
    """Each ``session_start`` line counts, so a session key whose context restarts counts again."""
    return sum(
        1
        for line in lines
        if line.get("phase") == _SESSION_START
        and _store_matches(line, store)
        and (start is None or line["ts"] >= start)
    )


def _window_start(a: datetime | None, b: datetime | None) -> datetime | None:
    """Exclude a partial UTC day whose counters can mix policy versions."""
    start = max(a, b) if a is not None and b is not None else a or b
    if start is None:
        return None
    start = start.astimezone(timezone.utc)
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight if start == midnight else midnight + timedelta(days=1)


def _first_day(days: Iterable[str]) -> datetime | None:
    first = min(days, default=None)
    return datetime.fromisoformat(first).replace(tzinfo=timezone.utc) if first else None


def _meta_counts(meta: dict[str, str], stage: Stage) -> dict[str, dict]:
    prefix = stage.source + "counts:"
    out: dict[str, dict] = {}
    for key, raw in meta.items():
        day = _day(key[len(prefix) :]) if key.startswith(prefix) else None
        if day is None:
            continue
        try:
            out[day] = _dict(json.loads(raw))
        except ValueError:
            continue
    return out


def _sum_into(total: dict[str, int], fields: object) -> None:
    for name, n in _dict(fields).items():
        if _count(n):
            total[str(name)] = total.get(str(name), 0) + _count(n)


def _day_tally(stage: Stage, counts: dict) -> dict[str, int]:
    """One day's shadow counters (Dreaming: propose) folded to ``{field: n}``."""
    total: dict[str, int] = {}
    if stage.name == "dream":
        _sum_into(total, counts)
        return total
    by_mode = _dict(counts.get(_SHADOW_MODE))
    if stage.name == "member_lesson_dedup":
        _sum_into(total, by_mode)
    else:
        for fields in by_mode.values():
            _sum_into(total, fields)
    return total


def _base_and_changed(stage: Stage, total: dict[str, int]) -> tuple[int, int | None]:
    """Checks or rows seen, and changes where the counters measure them."""
    if stage.name == "lesson_tier_policy":
        return total.get("lessons", 0), total.get("demoted", 0)
    if stage.name == "fact_origin_gate":
        return total.get("facts", 0), total.get("gated", 0)
    if stage.name == "pref_kind_routing":
        return total.get("facts", 0), total.get("state", 0)
    if stage.name == "lesson_triggers":
        return total.get("rows", 0), total.get("hits", 0)
    if stage.name == "member_lesson_dedup":
        return total.get("lessons", 0) + total.get("checked", 0), sum(
            n for k, n in total.items() if k.endswith("_folds")
        )
    return total.get("rows", 0), None


#: The stages that judge each standing lesson by the person's quote.
_QUOTE_STAGES: Final = frozenset({"lesson_tier_policy"})
#: The first tier-policy rules version whose counters measure quotes.
_QUOTE_RULES_VERSION: Final = 2


def _quote_summary(stage: Stage, total: dict[str, int], policy: int | None) -> dict | None:
    """How the quotes behind a lesson stage's standing lessons came out, or ``None``.

    ``absent``, ``fail`` and ``pass`` count measured ``always`` lessons; ``backed``
    is the passing quotes that state their rule; ``unmeasured`` the lessons whose
    shadow quote call failed. ``support`` counts passing quotes by cosine bucket.
    """
    if stage.name not in _QUOTE_STAGES or (policy or 0) < _QUOTE_RULES_VERSION:
        return None
    absent = total.get("always", 0) - total.get("quote_present", 0) - total.get("unmeasured", 0)
    prefix = "support_"
    return {
        "absent": max(absent, 0),
        "fail": total.get("quote_fail", 0),
        "pass": total.get("quote_pass", 0),
        "backed": total.get("backed", 0),
        "unmeasured": total.get("unmeasured", 0),
        "support": {k[len(prefix) :]: n for k, n in sorted(total.items()) if k.startswith(prefix)},
        "calls": total.get("quote_calls", 0),
        "call_failed": total.get("quote_call_failed", 0),
        "cut": total.get("quote_cut", 0),
    }


def _meta_stage(stage: Stage, meta: dict[str, str], lines: list[dict], store: str, since) -> dict:
    # The window opens on the first day with shadow counters, or later at the
    # stage's rules-change instant. ``shadow_started_at`` is not read: the tier
    # and dedup stages stamp it only on the first pass that keeps an id, after
    # their counters have already started.
    # Only the tier policy stamps ``rules_changed_at``, with its first counter
    # write under a new rules version, so the window skips older days.
    # shortcut: dedup records no rules-change instant and its counters carry no
    # rules_version, so a rules bump there needs that window key written with the
    # counters before this report can split the days.
    changed_at = _instant(meta.get(stage.source + "rules_changed_at"))
    raw_version = meta.get(stage.source + "rules_version")
    policy = int(raw_version) if raw_version and raw_version.isdigit() else None
    by_day = {
        day: tally
        for day, counts in _meta_counts(meta, stage).items()
        if (tally := _day_tally(stage, counts))
    }
    start = _window_start(_window_start(_first_day(by_day), changed_at), since)
    if start is not None:
        by_day = {d: v for d, v in by_day.items() if d >= start.date().isoformat()}
    total: dict[str, int] = {}
    for tally in by_day.values():
        _sum_into(total, tally)
    base, changed = _base_and_changed(stage, total)
    if stage.name == "dream":
        total["proposals"] = sum(n for k, n in total.items() if k.startswith("proposed_"))
    return _card(stage, policy, start, by_day, base, changed, total, lines, store)


def _card(stage, policy, start, by_day, base, changed, detail, lines, store) -> dict:
    sessions = _session_starts(lines, store, start)
    days = len(by_day)
    return {
        "stage": stage.name,
        "source": stage.source,
        "policy": policy,
        "window_start": start.isoformat() if start else None,
        "days": days,
        "sessions": sessions,
        "base": base,
        "changed": changed,
        "rate": round(changed / base, 4) if base and changed is not None else None,
        "detail": detail,
        "by_day": dict(sorted(by_day.items())),
        "data": bool(days or base),
        "bias": stage.bias,
    }


def _per_turn_units(lines: list[dict], store: str, start) -> tuple[dict, dict, dict]:
    """Would-add units, control units and the sampled lines' tallies for the per-turn stage."""
    from kiro_crew.memory_shadow_trace import control_keys, session_tag

    added: dict = {}
    control: dict = {}
    tally = {"turns": 0, "turns_with_block": 0, "chars": 0, "legacy_user_explicit": 0}
    tiers: dict[str, int] = {}
    sources: dict[str, int] = {}
    for line in lines:
        if not _store_matches(line, store) or (start is not None and line["ts"] < start):
            continue
        tag = session_tag(line.get("session_key"))
        if line.get("phase") == _SESSION_START:
            for key in control_keys(line.get("session_key"), _dict_list(line.get("lessons"))):
                _first_seen(control, (tag, key), line["ts"])
        field = _dict(line.get(_PER_TURN))
        if field.get("mode") != _SHADOW_MODE:
            continue
        keys = [k for k in field.get("would_add") or () if isinstance(k, str) and k]
        tally["turns"] += 1
        tally["turns_with_block"] += bool(keys)
        tally["chars"] += _count(field.get("chars"))
        for key in keys:
            _first_seen(added, (tag, key), line["ts"])
        for lesson in field.get("lessons") or ():
            lesson = _dict(lesson)
            tier, source = str(lesson.get("tier") or "-"), str(lesson.get("source") or "-")
            tiers[tier] = tiers.get(tier, 0) + 1
            sources[source] = sources.get(source, 0) + 1
            tally["legacy_user_explicit"] += tier == "legacy" and source == "user_explicit"
    return added, control, {**tally, "tiers": tiers, "sources": sources}


def _topic_units(lines: list[dict], store: str, start) -> tuple[dict, dict, dict]:
    """Indexed-rule units, control units and the sampled lines' tallies for the topic index.

    Units are keyed by the rule's hashed tag (``member_tag``), the only name the
    receipt keeps for an indexed rule.
    """
    from kiro_crew.memory_lesson_topic_index import member_tag
    from kiro_crew.memory_shadow_trace import control_keys, session_tag

    indexed: dict = {}
    control: dict = {}
    tally = {"starts": 0, "topics": 0, "rules": 0, "chars": 0}
    for line in lines:
        if line.get("phase") != _SESSION_START or not _store_matches(line, store):
            continue
        if start is not None and line["ts"] < start:
            continue
        field = _dict(line.get(_TOPIC_INDEX))
        if field.get("mode") != _SHADOW_MODE:
            continue
        tag = session_tag(line.get("session_key"))
        for key in control_keys(line.get("session_key"), _dict_list(line.get("lessons"))):
            _first_seen(control, (tag, member_tag(key)), line["ts"])
        tally["starts"] += 1
        tally["chars"] += _count(field.get("chars"))
        for topic in _dict_list(field.get("topics")):
            topic = _dict(topic)
            tally["topics"] += 1
            tally["rules"] += _count(topic.get("count"))
            for member in _dict_list(topic.get("members")):
                if isinstance(member, str) and member:
                    _first_seen(indexed, (tag, member), line["ts"])
    return indexed, control, tally


def _tagged_outcomes(lines: list[dict], store: str, kind: str | None = None) -> dict:
    """:func:`_outcomes` keyed by each key's hashed tag, optionally of one outcome kind."""
    from kiro_crew.memory_lesson_topic_index import member_tag

    picked = lines if kind is None else [line for line in lines if line.get("phase") == kind]
    out: dict[str, list[tuple[datetime, str]]] = {}
    for key, seen in _outcomes(picked, store).items():
        out.setdefault(member_tag(key), []).extend(seen)
    return out


def _dict_list(raw: object) -> list:
    return raw if isinstance(raw, list) else []


def read_stage_log(receipt_dir: Path) -> dict:
    """The receipts' ``stage-log.json`` (per-day stage counters and windows), or ``{}``."""
    try:
        return _dict(json.loads((receipt_dir / _STAGE_LOG_NAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def _receipt_stage(stage: Stage, stage_log: dict, lines: list[dict], store: str, since) -> dict:
    """The per-turn stage's card: days, seen and changed from the stage log's counters.

    The counters move on every follow-up turn, past every sample cap and after the
    sample window closes, and count lines by memory store, so only *store*'s own
    days reach its bar. The would-inject tallies and the scorecard read the
    sampled lines, which stop at the caps.
    """
    window = _dict(_dict(stage_log.get("stages")).get(stage.name))
    raw_policy = window.get("policy")
    policy = raw_policy if _count(raw_policy) else None
    by_day: dict[str, dict] = {}
    for day, kinds in _dict(stage_log.get("counts")).items():
        shadow = _dict(_dict(_dict(kinds).get(stage.name)).get(_SHADOW_MODE))
        mine = _dict(_dict(shadow.get("stores")).get(store))
        if _day(day) is not None and _count(mine.get("lines")):
            by_day[day] = {
                "turns": _count(mine.get("lines")),
                "lessons": _count(mine.get("would_add")),
            }
    start = _window_start(_first_day(by_day), since)
    if start is not None:
        by_day = {d: v for d, v in by_day.items() if d >= start.date().isoformat()}
    total: dict[str, int] = {}
    for fields in by_day.values():
        _sum_into(total, fields)
    card = _card(
        stage,
        policy,
        start,
        by_day,
        total.get("turns", 0),
        total.get("lessons", 0),
        total,
        lines,
        store,
    )
    if stage.name == _TOPIC_INDEX:
        indexed, control, tally = _topic_units(lines, store, start)
        card["rate"] = None
        card["would_index"] = tally
        card["units"] = (indexed, control)
        return card
    added, control, sampled = _per_turn_units(lines, store, start)
    card["rate"] = (
        round(sampled["turns_with_block"] / sampled["turns"], 4) if sampled["turns"] else None
    )
    card["would_inject"] = sampled
    card["units"] = (added, control)
    return card


def _add_verdict(card: dict, outcomes_in_window: int) -> tuple[str, str]:
    """A stage that adds lessons passes when what it adds is needed at least as often as the control."""
    if card["mode"] == "off":
        return VERDICT_OFF, ""
    if card["days"] < DAYS_BAR or card["sessions"] < SESSIONS_BAR:
        return (
            VERDICT_WAIT,
            f"{card['days']}/{DAYS_BAR} days, {card['sessions']}/{SESSIONS_BAR} sessions",
        )
    miss, ctrl = card["miss"], card["control"]
    if not ctrl["items"]:
        return VERDICT_WAIT, "no control sample"
    if not outcomes_in_window:
        return VERDICT_WAIT, "no outcome trace in window"
    if not miss["items"]:
        return VERDICT_WAIT, "no lesson would be added"
    if not miss["missed"]:
        return VERDICT_FAIL, "no would-add lesson was needed"
    if _over(ctrl["missed"], ctrl["items"], miss["missed"], miss["items"]):
        return (
            VERDICT_FAIL,
            f"needed {miss['missed'] / miss['items']:.2%} < "
            f"control {ctrl['missed'] / ctrl['items']:.2%}",
        )
    return VERDICT_PASS, ""


_DREAM_SOURCE: Final = "memory_dream:"
_DREAM_BIAS: Final = (
    "one row per proposal kind; miss = rows a listed proposal would change that a "
    "later recall or re-teach named, ctrl = every live kept row of the same key family "
    "(lesson. or project.), placed at the kind's median listing time; a kind passes "
    f"only with >= {DREAM_ITEMS_BAR} items each side (rule of three at the miss bar); "
    "labels = the owner's agree/disagree sample (kirocrew memory dream label)"
)


def _default_labels_path(receipt_dir: Path, store: str) -> Path:
    from kiro_crew.memory_dream_eval import labels_path

    return labels_path(receipt_dir.parent, store)


def _dream_kinds(total: dict[str, int], trace: list, source: DreamSource) -> list[str]:
    """This build's kinds, then any other kind the counters, trace or list name."""
    from kiro_crew.memory_dream import KINDS

    names = list(KINDS)
    found = {k[len("proposed_") :] for k in total if k.startswith("proposed_")}
    found |= {
        f["path"]
        for row_key, role, f in trace
        if row_key.startswith(_DREAM_SOURCE) and role == "ids" and isinstance(f.get("path"), str)
    }
    found |= {e["kind"] for e in source.listed if isinstance(e.get("kind"), str)}
    return names + sorted(k for k in found - set(names) if k)


def card_names() -> list[str]:
    """The card names a report with no other Dreaming kind on record prints, in order."""
    empty = DreamSource([], [])
    return [
        name
        for s in STAGES
        for name in (
            [f"{_DREAM}:{k}" for k in _dream_kinds({}, [], empty)] if s.name == _DREAM else [s.name]
        )
    ]


def _dream_units(kind: str, trace: list, source: DreamSource, start) -> dict:
    """``(tag, key) -> first listing time`` of every row a *kind* proposal would change.

    From the ``ids:`` trace, which outlives the list, and from the open list, which
    also holds proposals listed before the trace existed.
    """
    units: dict = {}
    for row_key, role, f in trace:
        if not row_key.startswith(_DREAM_SOURCE) or role != "ids" or f.get("path") != kind:
            continue
        key = f.get("key")
        at = _instant(f.get("at")) or _end_of_day(_day(row_key.rsplit(":", 1)[-1]))
        # Filtered before the first-seen pick, so a row listed again inside the
        # window keeps that listing when an older one fell before it.
        if isinstance(key, str) and at is not None and (start is None or at >= start):
            _first_seen(units, ("", key), at)
    for entry in source.listed:
        at = _instant(entry.get("seen"))
        if entry.get("kind") != kind or at is None or (start is not None and at < start):
            continue
        for key in entry["changes"]:
            _first_seen(units, ("", key), at)
    return units


def _dream_control(units: dict, live: list[str], touched: set[str]) -> dict:
    """Every live row of the units' key families that no proposal names, at their
    median time, so both sides are scored over the same span."""
    if not units:
        return {}
    times = sorted(units.values())
    at = times[len(times) // 2]
    families = {key.split(".", 1)[0] for _tag, key in units}
    return {("", k): at for k in live if k.split(".", 1)[0] in families and k not in touched}


def _dream_outcomes_incomplete(
    lines: list[dict], stage_log: dict, store: str, start: datetime | None
) -> bool:
    """Count every store's outcome lines by UTC day against the uncapped log.

    A capped outcome of this store inside the window may also hide a miss.
    Whole days are compared because the log has no per-instant counters.
    """
    from kiro_crew.memory_shadow_trace import OUTCOME_IDS_CAP

    written: dict[tuple[str, str], int] = {}
    for line in lines:
        phase = line.get("phase")
        if phase not in _OUTCOMES or not isinstance(line.get(phase), dict):
            continue
        day = line["ts"].astimezone(timezone.utc).date().isoformat()
        written[(day, phase)] = written.get((day, phase), 0) + 1
        ids = line[phase].get("ids")
        if (
            _store_matches(line, store)
            and (start is None or line["ts"] >= start)
            and isinstance(ids, list)
            and len(ids) >= OUTCOME_IDS_CAP
        ):
            return True
    first = start.astimezone(timezone.utc).date().isoformat() if start else ""
    for day, kinds in _dict(stage_log.get("counts")).items():
        if _day(day) is None or day < first:
            continue
        for phase in _OUTCOMES:
            counted = sum(
                _count(_dict(tally).get("lines"))
                for tally in _dict(_dict(kinds).get(phase)).values()
            )
            if counted > written.get((day, phase), 0):
                return True
    return False


def _dream_cards(
    base: dict,
    trace: list,
    source: DreamSource,
    labels_file: Path,
    lines: list[dict],
    store: str,
    stage_log: dict,
) -> list[dict]:
    """One card per Dreaming kind, with a window no earlier than its first listing."""
    from kiro_crew.memory_dream_eval import precision, read_labels

    total = base["detail"]
    start = _instant(base["window_start"])
    by_kind = precision(read_labels(labels_file).values())
    touched = {
        str(f["key"])
        for row_key, role, f in trace
        if row_key.startswith(_DREAM_SOURCE) and isinstance(f.get("key"), str)
    }
    for entry in source.listed:
        touched.update(entry["keys"])
    cards: list[dict] = []
    for kind in _dream_kinds(total, trace, source):
        units = _dream_units(kind, trace, source, start)
        kind_start = start
        if units:
            first_listing = min(units.values())
            kind_start = max(start, first_listing) if start is not None else first_listing
        by_day = {
            day: tally
            for day, tally in base["by_day"].items()
            if kind_start is None or day >= kind_start.astimezone(timezone.utc).date().isoformat()
        }
        changed = total.get(f"proposed_{kind}", 0)
        labels = by_kind.get(kind)
        detail = {
            name: n
            for name, n in total.items()
            if name.endswith(f"_{kind}") or (kind == "retire_unused" and name.startswith("held_"))
        }
        card = {
            **base,
            "stage": f"{_DREAM}:{kind}",
            "window_start": kind_start.isoformat() if kind_start else None,
            "by_day": by_day,
            "days": len(by_day),
            "sessions": _session_starts(lines, store, kind_start),
            "changed": changed,
            "rate": round(changed / base["base"], 4) if base["base"] else None,
            "detail": detail,
            "data": bool(changed or units or labels or detail),
            "bias": _DREAM_BIAS if not cards else "",
            "labels": labels,
            "label_only": kind in _DREAM_LABEL_ONLY,
            "outcomes_incomplete": _dream_outcomes_incomplete(lines, stage_log, store, kind_start),
            "units": (units, _dream_control(units, source.live, touched)),
        }
        cards.append(card)
    return cards


def _dream_verdict(card: dict, outcomes_in_window: int) -> tuple[str, str]:
    """:func:`_verdict` for one Dreaming kind, which also needs :data:`DREAM_ITEMS_BAR`
    items each side before a pass; a kind that changes no row is judged by labels."""
    if card["mode"] == "off":
        return VERDICT_OFF, ""
    if card["label_only"]:
        return VERDICT_WAIT, "changes no row: labels only"
    verdict, reason = _verdict(card, outcomes_in_window)
    if verdict != VERDICT_PASS:
        return verdict, reason
    miss, ctrl = card["miss"]["items"], card["control"]["items"]
    if min(miss, ctrl) < DREAM_ITEMS_BAR:
        return VERDICT_WAIT, f"items {miss}/{ctrl}, need {DREAM_ITEMS_BAR} each side"
    if card.get("outcomes_incomplete"):
        return VERDICT_WAIT, "outcome receipts incomplete"
    return VERDICT_PASS, ""


def build_report(
    *,
    store: str,
    receipt_dir: Path,
    db_path: Path | None,
    memory_config: object,
    since: datetime | None = None,
    stage: str | None = None,
    labels_path: Path | None = None,
) -> dict[str, Any]:
    """The report as plain data: one scorecard per stage, ids-free.

    Dreaming gets one card per proposal kind (:func:`_dream_cards`); *labels_path*
    is the owner's label file for *store*, by default the one beside *receipt_dir*.
    """
    lines = read_receipts(receipt_dir, since)
    stage_log = read_stage_log(receipt_dir)
    meta = read_meta(db_path)
    trace = read_trace(db_path)
    outcomes = _outcomes(lines, store)
    # Every stage is scored against outcome lines, so no window opens before the
    # current trace version's first one: older counts mean something else.
    traced = _trace_start(stage_log, lines)
    asked = since
    cards = []
    for s in STAGES:
        if stage is not None and s.name != stage:
            continue
        own = _stage_trace_start(s, meta, stage_log)
        floor = min(own, traced) if own and traced else own or traced
        since = max(asked, floor) if asked and floor else asked or floor
        if s.name in _RECEIPT_STAGES:
            stage_cards = [_receipt_stage(s, stage_log, lines, store, since)]
        elif s.name == _DREAM:
            labels_file = labels_path or _default_labels_path(receipt_dir, store)
            stage_cards = _dream_cards(
                _meta_stage(s, meta, lines, store, since),
                trace,
                read_dream(db_path),
                labels_file,
                lines,
                store,
                stage_log,
            )
        else:
            stage_cards = [_meta_stage(s, meta, lines, store, since)]
        for card in stage_cards:
            cards.append(_finish_card(s, card, memory_config, trace, lines, store, outcomes, floor))
    return {
        "store": store,
        "since": asked.isoformat() if asked else None,
        "trace_start": traced.isoformat() if traced else None,
        "bar": {
            "days": DAYS_BAR,
            "sessions": SESSIONS_BAR,
            "miss": MISS_BAR,
            "used_rank": USED_RANK,
        },
        "outcomes": {
            k: sum(1 for _line, kind, _field in _outcome_lines(lines, store) if kind == k)
            for k in _OUTCOMES
        },
        "stages": cards,
    }


def _finish_card(
    s: Stage,
    card: dict,
    memory_config: object,
    trace: list,
    lines: list[dict],
    store: str,
    outcomes: dict,
    traced: datetime | None,
) -> dict:
    """*card* with its flag, status, scorecard and verdict; nothing is scored while
    the stage has no current-trace-version start (*traced*: its own, else the first
    current-version outcome line)."""
    card["quotes"] = _quote_summary(s, card["detail"], card["policy"])
    if s.name in _QUOTE_STAGES and card["quotes"] is None and card["data"]:
        card["bias"] = (
            "upper bound: these counters predate the quote measurement "
            f"(rules version < {_QUOTE_RULES_VERSION}), so every standing rule counts as demoted"
        )
    mode = s.mode_from(getattr(memory_config, s.name, None))
    card["mode"] = mode
    if mode == "off":
        card["status"] = STATUS_OFF
    elif card["days"] >= DAYS_BAR and card["sessions"] >= SESSIONS_BAR:
        card["status"] = STATUS_ENOUGH
    else:
        card["status"] = STATUS_WAITING
    start = _instant(card["window_start"])
    if "units" in card:
        dropped, control = card.pop("units")
    else:
        dropped, control = _write_units(s, trace, start)
    if traced is None:
        dropped, control = {}, {}
    # A unit the stage also drops (a dedup vector fold of a row first kept) is
    # not a kept row, so it leaves the control.
    control = {u: t for u, t in control.items() if u not in dropped}
    if s.name == _TOPIC_INDEX:
        card["miss"] = _score(dropped, _tagged_outcomes(lines, store))
        card["control"] = _score(control, _tagged_outcomes(lines, store))
        card["would_index"]["recalled"] = _score(dropped, _tagged_outcomes(lines, store, "recall"))[
            "missed"
        ]
        card["would_index"]["retaught"] = _score(
            dropped, _tagged_outcomes(lines, store, "learn_add")
        )["missed"]
    else:
        card["miss"] = _score(dropped, outcomes)
        card["control"] = _score(control, outcomes)
    in_window = sum(
        1
        for line, _kind, _field in _outcome_lines(lines, store)
        if start is None or line["ts"] >= start
    )
    if s.name in _RECEIPT_STAGES:
        verdict = _add_verdict
    elif s.name == _DREAM:
        verdict = _dream_verdict
    else:
        verdict = _verdict
    card["verdict"], card["verdict_reason"] = verdict(card, in_window)
    if traced is None and card["verdict"] != VERDICT_OFF and not card.get("label_only"):
        card["verdict"], card["verdict_reason"] = VERDICT_WAIT, "no outcome trace of this version"
    return card


# ── Text rendering ──────────────────────────────────────────────────────────

_COLUMNS: Final = (
    ("stage", 24),
    ("mode", 8),
    ("policy", 6),
    ("start", 10),
    ("days", 5),
    ("sessions", 8),
    ("seen", 6),
    ("changed", 7),
    ("rate", 6),
    ("miss", 11),
    ("ctrl", 11),
)


def _fraction(score: dict) -> str:
    """``missed/items``, or ``-`` when nothing was scored."""
    return f"{score['missed']}/{score['items']}" if score["items"] else "-"


def _quote_line(card: dict) -> str:
    q = card["quotes"]
    support = " ".join(f"{k}={v}" for k, v in q["support"].items()) or "-"
    return (
        f"quotes {card['stage']}: absent={q['absent']} fail={q['fail']} pass={q['pass']} "
        f"(backed={q['backed']}) unmeasured={q['unmeasured']}  support {support}  "
        f"quote calls={q['calls']} failed={q['call_failed']} cut={q['cut']}"
    )


def _would_inject_line(card: dict) -> str:
    w = card["would_inject"]
    tiers = " ".join(f"{k}={v}" for k, v in sorted(w["tiers"].items())) or "-"
    sources = " ".join(f"{k}={v}" for k, v in sorted(w["sources"].items())) or "-"
    return (
        f"would inject {card['stage']}: sampled turns={w['turns']} "
        f"with block={w['turns_with_block']} chars={w['chars']}  tier {tiers}  "
        f"source {sources}  legacy user_explicit={w['legacy_user_explicit']}"
    )


def _would_index_line(card: dict) -> str:
    w = card["would_index"]
    return (
        f"would index {card['stage']}: sampled session starts={w['starts']} "
        f"topics={w['topics']} rules={w['rules']} chars={w['chars']}  "
        f"indexed rules later recalled={w.get('recalled', 0)} "
        f"re-taught={w.get('retaught', 0)}"
    )


def _labels_line(card: dict) -> str:
    q = card["labels"]
    share = f"{q['precision']:.0%}" if q["precision"] is not None else "-"
    return (
        f"labels {card['stage']}: agree={q['agree']} disagree={q['disagree']} " f"precision={share}"
    )


def _held_line(card: dict) -> str:
    prefix = "held_"
    held = " ".join(
        f"{k[len(prefix):]}={n}" for k, n in sorted(card["detail"].items()) if k.startswith(prefix)
    )
    return f"held {card['stage']}: {held or '-'}"


def _row(cells: Iterable[str]) -> str:
    return "  ".join(str(c).ljust(w) for c, (_, w) in zip(cells, _COLUMNS)).rstrip()


def render_text(report: dict[str, Any]) -> list[str]:
    """The report as terminal lines."""
    since = report["since"][:10] if report["since"] else "window start"
    traced = report["trace_start"][:10] if report.get("trace_start") else "none"
    out = [
        f"Memory shadow report  store={report['store']}  since={since}  trace_start={traced}",
        "",
    ]
    out.append(_row(name for name, _ in _COLUMNS) + "  verdict")
    for card in report["stages"]:
        head = [card["stage"], card["mode"]]
        if not card["data"]:
            out.append(_row(head + ["-"] * (len(_COLUMNS) - 2)) + f"  {card['verdict']} (no data)")
            continue
        rate = f"{card['rate'] * 100:.0f}%" if card["rate"] is not None else "-"
        cells = head + [
            str(card["policy"] or "-"),
            card["window_start"][:10] if card["window_start"] else "-",
            str(card["days"]),
            str(card["sessions"]),
            str(card["base"]),
            str(card["changed"]) if card["changed"] is not None else "-",
            rate,
            _fraction(card["miss"]),
            _fraction(card["control"]),
        ]
        verdict = card["verdict"]
        if card["verdict_reason"]:
            verdict += f" ({card['verdict_reason']})"
        out.append(_row(cells) + "  " + verdict)
    notes = [c for c in report["stages"] if c["bias"]]
    if notes:
        out.append("")
        out.extend(f"note {c['stage']}: {c['bias']}" for c in notes)
    quoted = [c for c in report["stages"] if c.get("quotes") and c["data"]]
    if quoted:
        out.append("")
        out.extend(_quote_line(c) for c in quoted)
    adding = [c for c in report["stages"] if c.get("would_inject") and c["data"]]
    if adding:
        out.append("")
        out.extend(_would_inject_line(c) for c in adding)
    indexing = [c for c in report["stages"] if c.get("would_index") and c["data"]]
    if indexing:
        out.append("")
        out.extend(_would_index_line(c) for c in indexing)
    labelled = [c for c in report["stages"] if c.get("labels")]
    if labelled:
        out.append("")
        out.extend(_labels_line(c) for c in labelled)
    held = [c for c in report["stages"] if c["stage"] == "dream:retire_unused" and c["data"]]
    if held:
        out.append("")
        out.extend(_held_line(c) for c in held)
    out.append("")
    out.append(
        "seen = items the stage looked at; "
        "changed = how many the new policy would change. "
        f"miss = dropped items a later recall ranked in its top {USED_RANK} "
        "(lessons and facts apart) or a re-teach named, of all dropped; "
        "ctrl = the same for kept items. "
        f"Pass: >={DAYS_BAR} days, >={SESSIONS_BAR} session starts, "
        f"miss <={MISS_BAR:.0%} and <= ctrl."
    )
    if report["stages"] and len({c["stage"].split(":")[0] for c in report["stages"]}) == 1:
        # A Dreaming card keeps the stage's day counters from its kind's first listed
        # row on, and a label-only kind lists no row and keeps every day, so the
        # cards' days together are the stage's.
        by_day = {day: t for card in report["stages"] for day, t in card["by_day"].items()}
        if by_day:
            out.append("")
            out.append(f"{report['stages'][0]['stage'].split(':')[0]} by day:")
            for day, tally in sorted(by_day.items()):
                fields = ", ".join(f"{k}={v}" for k, v in sorted(tally.items()))
                out.append(f"  {day}  {fields}")
    return out

"""Record which lessons a turn's prompt carried, as a local per-turn receipt.

The lesson block of an assembled prompt is ranked against the request, trimmed to a
budget and filtered by topic, so the set a turn received changes from turn to turn
and cannot be rebuilt afterwards from the store. The transcript keeps only what the
person typed, and the usage record keeps only block sizes. This module is the
record of WHICH lessons went in: the renderer that decides a lesson tier's kept set
calls :func:`record` with that set, the turn that composed the prompt gathers it
with :func:`collect`, and the dispatch gate appends one line per admitted turn to
``<data home>/usage/injections/YYYY-MM-DD.jsonl`` with :func:`schedule_write`.

It follows :mod:`kiro_crew.context_omissions`: the collector is a
:class:`~contextvars.ContextVar` so two sessions rendering against one store never
see each other's ids, the composer's worker thread inherits it through the copied
context, and every call outside a collection is a no-op, so a recall tool, a
preview or a warm-up render records nothing.

A line carries memory keys (``lesson.<hash>``) and counts, never lesson text. The
keys are the join to the store's own rows; the transcript message id is the join to
the reply that follows. Incognito and temporary sessions write nothing.

A memory stage under a ``shadow`` or ``enforce`` flag adds its own field to the
line (:data:`STAGE_KINDS`, recorded with :func:`record_stage`): its mode, its
policy version and the ids its new policy would add to or drop from a block. A
line with no stage record is the same bytes it was before stages existed. Stage
fields are bounded by the kind-routing caps (:mod:`kiro_crew.memory_kind_routing`),
kept in ``stage-log.json`` beside the shards:

* one counter entry per UTC day, by kind and mode (lines, would-add and
  would-drop counts), pruned past ``COUNTER_DAYS_KEPT`` days;
* a stage field is written on at most ``SAMPLES_PER_DAY`` lines a day,
  ``SAMPLES_TOTAL`` lines and ``SAMPLE_BYTES_CAP`` bytes in all, and only for
  ``SHADOW_SAMPLE_WINDOW_SECS`` after the stage first wrote one; a new policy
  version restarts the window and the sample budget. Past a cap the line is
  written without the field and only the counters move; a line that then
  carries nothing at all is not written.

A stage field also names its control sample (``control``): a hashed few of the
block's ids the stage keeps (:func:`kiro_crew.memory_shadow_trace.control_keys`).
Outcome lines (:data:`OUTCOME_KINDS`, :func:`build_outcome_line`) record what
followed a render: the keys a ``memory_recall`` delivered, and the stored lessons a
``learn_add`` re-taught. They carry a session tag instead of the key and sit under
the same per-day, total and byte caps, each kind with its own budget, counted over
a rolling ``SHADOW_SAMPLE_WINDOW_SECS`` instead of a window that closes, so a stage
turned on later still sees its outcomes.

A build that served lessons no receipt will name stamps its store in its own file
under ``unreceipted/`` beside the shards (:func:`note_served_without_receipt`,
:func:`stamp_unreceipted`): a build outside any collection (a channel, cron,
heartbeat, hook or CLI turn, under :func:`open_probe`), an incognito chat's build
(``collect(recorded=False)``), an incognito ``memory_recall``, an agent's
own ``memory_recall`` in a mode other than auto, and three reads that are not
builds: an agent's own ``learn_list`` page that lists a keyed lesson, a
pinned memory send that carries a lesson whole and a lesson trigger's notice
that was delivered. A stamp is the
store name and a UTC instant, no lesson and no session; it is written only while
``memory.dream`` is ``propose``, at most once per store every
``UNRECEIPTED_EVERY_SECS``. Dreaming reads it (:func:`unreceipted_at`) as
receipts that cannot prove a lesson unused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from kiro_crew import memory_kind_routing as _caps
from kiro_crew import memory_shadow_trace as _trace
from kiro_crew import platform_compat
from kiro_crew.config.paths import data_home
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener_for

logger = logging.getLogger(__name__)

LESSONS: Final = "lessons"
FINDINGS: Final = "findings"
#: The per-message lessons ``memory.inject_lessons_per_turn`` adds to a message.
TURN_LESSONS: Final = "turn_lessons"
#: ``memory.rule_authority_order``: the rule-block ids its order would add or drop.
RULE_AUTHORITY_ORDER: Final = "rule_authority_order"
#: ``memory.lesson_fold``: the rule-block ids it would fold, as ``[leader, folded]`` pairs.
LESSON_FOLD: Final = "lesson_fold"
#: ``memory.inject_lessons_per_turn`` under ``shadow``: the per-message lessons
#: ``enforce`` would add to a message, the first included (``would_add``), the
#: block's ``chars`` and each lesson's ``tier``, ``source`` and ``created_at``
#: (``lessons``).
INJECT_LESSONS_PER_TURN: Final = "inject_lessons_per_turn"
#: Bump when what an :data:`INJECT_LESSONS_PER_TURN` field means changes.
INJECT_LESSONS_PER_TURN_POLICY: Final = 2
#: ``memory.lesson_topic_index`` under ``shadow``: the index ``enforce`` would add
#: after the rule block, as its ``chars`` and its ``topics`` (each topic's ``id``,
#: rule ``count`` and hashed ``members``, :func:`kiro_crew.memory_lesson_topic_index.member_tag`).
LESSON_TOPIC_INDEX: Final = "lesson_topic_index"

#: The blocks a line always names, recorded with :func:`record`.
_BLOCK_KINDS: Final[tuple[str, ...]] = (LESSONS, FINDINGS, TURN_LESSONS)
#: Stage fields, recorded with :func:`record_stage` and named only when recorded.
STAGE_KINDS: Final[tuple[str, ...]] = (
    RULE_AUTHORITY_ORDER,
    LESSON_FOLD,
    INJECT_LESSONS_PER_TURN,
    LESSON_TOPIC_INDEX,
)

#: Every name a record is keyed by.
KINDS: Final[tuple[str, ...]] = _BLOCK_KINDS + STAGE_KINDS

#: Outcome lines (:func:`build_outcome_line`): the memory keys a ``memory_recall``
#: delivered, and the stored lessons a ``learn_add`` came within the re-teach bar of.
RECALL: Final = "recall"
LEARN_ADD: Final = "learn_add"
OUTCOME_KINDS: Final[tuple[str, ...]] = (RECALL, LEARN_ADD)
#: Fields under the stage-log caps.
_CAPPED_KINDS: Final[tuple[str, ...]] = STAGE_KINDS + OUTCOME_KINDS
#: The block each render stage draws its control sample from. A stage that adds
#: rather than drops (:data:`INJECT_LESSONS_PER_TURN`) has none on its own line.
_CONTROL_BLOCK: Final[dict[str, str]] = {
    RULE_AUTHORITY_ORDER: LESSONS,
    LESSON_FOLD: LESSONS,
}

#: Stage fields whose day counter also counts lines by memory store, for a report
#: that reads its days from the counters rather than from the capped samples.
_STORE_COUNTED_KINDS: Final[tuple[str, ...]] = (INJECT_LESSONS_PER_TURN, LESSON_TOPIC_INDEX)

#: The budgeted tiers, whose line also states how many rows the budget cut.
_COUNTED_KINDS: Final[tuple[str, ...]] = (LESSONS, FINDINGS)

_STAGE_LOG_NAME: Final = "stage-log.json"
#: One writer at a time reads and rewrites the stage log.
_STAGE_LOG_LOCK = threading.Lock()

_SINK: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar(
    "kiro_crew_injection_receipts", default=None
)


#: Private sink keys, outside :data:`KINDS` so no line or reader sees them: a
#: collection whose receipt will not be written, and a build's own probe sink.
_UNRECORDED: Final = "_unrecorded"
_PROBE: Final = "_probe"


@contextmanager
def collect(*, recorded: bool = True) -> Iterator[dict[str, dict[str, Any]]]:
    """Gather every tier rendered while the block runs, keyed by kind.

    The yielded mapping is filled in place; read it after the block exits.
    *recorded* is ``False`` when no receipt line will be written for it (an
    incognito session), so a build that serves lessons inside it stamps
    :func:`stamp_unreceipted`.
    """
    sink: dict[str, dict[str, Any]] = {} if recorded else {_UNRECORDED: {}}
    token = _SINK.set(sink)
    try:
        yield sink
    finally:
        _SINK.reset(token)


def open_probe() -> Token[dict[str, dict[str, Any]] | None] | None:
    """Open a probe sink for a build no collection surrounds; ``None`` when one does.

    Pass the result to :func:`close_probe`. The probe gathers the build's tiers
    only so :func:`note_served_without_receipt` can tell whether it served lessons.
    """
    if _SINK.get() is not None:
        return None
    return _SINK.set({_PROBE: {}})


def close_probe(token: Token[dict[str, dict[str, Any]] | None] | None) -> None:
    """Close the probe :func:`open_probe` opened; a no-op for ``None``."""
    if token is not None:
        _SINK.reset(token)


def note_served_without_receipt(store: str | None) -> None:
    """Stamp *store* when this build served lessons that no receipt will name.

    That is a build under :func:`open_probe` or inside ``collect(recorded=False)``
    whose lesson, experience or per-turn block named a row. Never raises.
    """
    sink = _SINK.get()
    if sink is None or (_PROBE not in sink and _UNRECORDED not in sink):
        return
    if any((sink.get(kind) or {}).get("ids") for kind in _BLOCK_KINDS):
        stamp_unreceipted(store)


_UNRECEIPTED_DIR: Final = "unreceipted"
#: At most one :func:`stamp_unreceipted` attempt per store this often.
UNRECEIPTED_EVERY_SECS: Final = 600
#: Monotonic time of each store's last stamp attempt in this process.
_UNRECEIPTED_LAST: dict[str, float] = {}


def stamp_unreceipted(store: str | None) -> None:
    """Record that *store* served lessons no receipt names, as of now. Never raises.

    Writes the UTC instant to the store's own file under ``unreceipted/`` beside the
    shards (:func:`_unreceipted_path`), only while ``memory.dream`` is ``propose``,
    at most once per store every :data:`UNRECEIPTED_EVERY_SECS`. One file per store,
    replaced atomically, so two processes stamping different stores never drop each
    other's stamp. A skipped stamp leaves the previous one at most that much older,
    so a hold can end up to that much early against a 30-day span.
    """
    name = store or "default"
    try:
        from kiro_crew.memory_dream import MODE_PROPOSE, configured_mode

        # Read first, so a build while Dreaming is off never uses up the window.
        if configured_mode() != MODE_PROPOSE:
            return
        tick = time.monotonic()
        with _STAGE_LOG_LOCK:
            last = _UNRECEIPTED_LAST.get(name)
            if last is not None and tick - last < UNRECEIPTED_EVERY_SECS:
                return
            _UNRECEIPTED_LAST[name] = tick
        from kiro_crew.atomic_write import atomic_write

        path = _unreceipted_path(_receipt_dir(), name)
        if not path.parent.exists():
            mkdirs_owner_only(path.parent)
        atomic_write(path, datetime.now(timezone.utc).isoformat(), mode=0o600)
    except Exception:  # noqa: BLE001 -- an observation must never fail the turn
        logger.debug("injection receipt: could not stamp %s as unreceipted", name, exc_info=True)


def _unreceipted_path(receipt_dir: Path, store: str) -> Path:
    """The stamp file of *store*: its name when that is a plain file name, else a hash."""
    plain = store.replace("-", "").replace("_", "").replace(".", "").isalnum()
    stem = (
        store
        if plain and not store.startswith(".")
        else ("h-" + hashlib.sha256(store.encode("utf-8")).hexdigest()[:24])
    )
    return receipt_dir / _UNRECEIPTED_DIR / stem


def unreceipted_at(receipt_dir: Path, store: str | None) -> datetime | None:
    """*store*'s last :func:`stamp_unreceipted` instant in *receipt_dir*, or ``None``.

    ``None`` when the store has no stamp. Raises :class:`OSError` or
    :class:`ValueError` when its file exists but cannot be read as an instant, so
    the caller can treat it as unknown.
    """
    try:
        text = _unreceipted_path(receipt_dir, store or "default").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    at = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def replay(records: dict[str, dict[str, Any]]) -> None:
    """Record tiers another process rendered, as if they were rendered here.

    The twin of :func:`kiro_crew.context_omissions.replay`, for a read done in a
    recall child: its records were gathered there and belong to the build that took
    the result. Kinds outside :data:`KINDS` are ignored. Outside a collection this is
    a no-op, like :func:`record`.
    """
    sink = _SINK.get()
    if sink is None:
        return
    for kind, entry in records.items():
        if kind == RECALLED_LESSONS and isinstance(entry, dict):
            sink[kind] = {"ids": _str_list(entry.get("ids"))}
        elif kind in STAGE_KINDS and isinstance(entry, dict):
            sink[kind] = _stage_from(entry)
        elif kind in KINDS and isinstance(entry, dict):
            ids = entry.get("ids")
            omitted = entry.get("omitted")
            sink[kind] = {
                "ids": [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else [],
                "omitted": max(0, omitted) if isinstance(omitted, int) else 0,
            }


#: Where an explicit recall's lesson block names its rows; never written to a line.
RECALLED_LESSONS: Final = "recalled_lessons"


def note_recalled_lessons(entries: Iterable[tuple[object, str]]) -> None:
    """Name the ``(row, text)`` lessons an explicit recall rendered, for its outcome line.

    Kept beside the block records but outside :data:`KINDS`, so no receipt line or
    dedup reader sees it; :func:`replay` carries it back from a recall child. A
    no-op outside a collection.
    """
    sink = _SINK.get()
    if sink is None:
        return
    keys = [key for key in (row_key(row) for row, _ in entries) if key]
    sink[RECALLED_LESSONS] = {"ids": keys}


def row_key(row: object) -> str:
    """The memory key of a rendered lesson row, or ``""`` when it has none.

    Vector-store rows are mappings carrying their ``key``. The legacy JSONL store's
    rows carry no stable id, so they record as unnamed and only count.
    """
    if isinstance(row, dict):
        key = row.get("key")
        if isinstance(key, str):
            return key
    return ""


def record(kind: str, rows: Sequence[object] | Iterable[object], *, omitted: int = 0) -> None:
    """Record the rows tier *kind* rendered, replacing any earlier record of it.

    A tier can be rendered more than once in one composition (lessons are re-fitted
    when protected content runs over its ceiling), and the LAST render is the one
    the prompt carries, so a later record replaces an earlier one.
    """
    if kind not in _BLOCK_KINDS:
        raise ValueError(f"unknown receipt kind {kind!r}")
    sink = _SINK.get()
    if sink is None:
        return
    keys = [key for key in (row_key(row) for row in rows) if key]
    sink[kind] = {"ids": keys, "omitted": max(0, int(omitted))}


def _str_list(raw: object) -> list[str]:
    return [i for i in raw if isinstance(i, str)] if isinstance(raw, list) else []


def _pair_list(raw: object) -> list[list[str]]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [
        [pair[0], pair[1]]
        for pair in raw
        if isinstance(pair, (list, tuple))
        and len(pair) == 2
        and all(isinstance(key, str) and key for key in pair)
    ]


#: Longest ``tier``, ``source`` or ``created_at`` a lesson entry keeps.
_FACT_CHARS: Final = 64
_FACT_FIELDS: Final = ("key", "tier", "source", "created_at")


def _lesson_list(raw: object) -> list[dict[str, str]]:
    """Lesson entries with only :data:`_FACT_FIELDS`, each cut short, never any text."""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]:
            continue
        out.append(
            {
                name: item[name][:_FACT_CHARS] if name != "key" else item[name]
                for name in _FACT_FIELDS
                if isinstance(item.get(name), str)
            }
        )
        if len(out) >= _trace.CONTROL_PER_ENTRY:
            break
    return out


def _count_field(raw: object) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


#: Most topics, and most member tags over all topics, one topic-index field keeps.
_TOPICS_CAP: Final = 64
_TOPIC_MEMBERS_CAP: Final = 1500
#: Longest topic id or member tag kept.
_TAG_CHARS: Final = 16


def _topic_list(raw: object) -> list[dict[str, Any]]:
    """Topic entries with only ``id``, ``count`` and ``members`` tags, never any text."""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    room = _TOPIC_MEMBERS_CAP
    for item in raw[:_TOPICS_CAP]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            continue
        members = [m[:_TAG_CHARS] for m in _str_list(item.get("members")) if m][: max(room, 0)]
        room -= len(members)
        out.append(
            {
                "id": item["id"][:_TAG_CHARS],
                "count": _count_field(item.get("count")),
                "members": members,
            }
        )
    return out


def _added_count(entry: dict[str, Any]) -> int:
    """How many lessons a stage field would add: its ``would_add`` keys, or its indexed rules."""
    return len(entry.get("would_add") or ()) + sum(
        _count_field(t.get("count")) for t in entry.get("topics") or () if isinstance(t, dict)
    )


def _stage_from(stage: dict[str, Any]) -> dict[str, Any]:
    """A stored or replayed stage field, rebuilt from only the fields it may carry."""
    return _stage_entry(
        stage.get("mode"),
        stage.get("policy"),
        _str_list(stage.get("would_add")),
        _str_list(stage.get("would_drop")),
        _pair_list(stage.get("pairs")) if "pairs" in stage else None,
        chars=_count_field(stage.get("chars")) if "chars" in stage else None,
        lessons=_lesson_list(stage.get("lessons")) if "lessons" in stage else None,
        topics=_topic_list(stage.get("topics")) if "topics" in stage else None,
    )


def _stage_entry(
    mode: object,
    policy: object,
    add: list[str],
    drop: list[str],
    pairs: list[list[str]] | None = None,
    *,
    chars: int | None = None,
    lessons: list[dict[str, str]] | None = None,
    topics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "mode": mode if isinstance(mode, str) else "",
        "policy": policy if isinstance(policy, int) and not isinstance(policy, bool) else 0,
        "would_add": add,
        "would_drop": drop,
    }
    # Only a stage that groups rows names pairs, so every other stage field keeps
    # its four keys.
    if pairs is not None:
        entry["pairs"] = pairs
    # Likewise only the per-message lessons stage states a size and its lessons.
    if chars is not None:
        entry["chars"] = chars
    if lessons is not None:
        entry["lessons"] = lessons
    # And only the topic-index stage names its topics.
    if topics is not None:
        entry["topics"] = topics
    return entry


def record_stage(
    kind: str,
    *,
    mode: str,
    policy: int,
    would_add: Iterable[object] = (),
    would_drop: Iterable[object] = (),
    pairs: Iterable[tuple[str, str]] | None = None,
    chars: int | None = None,
    lessons: Iterable[dict[str, str]] | None = None,
    topics: Iterable[dict[str, Any]] | None = None,
) -> None:
    """Record what stage *kind*'s new policy would change in this composition.

    *would_add* and *would_drop* are rows (or their keys) the new policy would put
    into or take out of the block the prompt carries. *pairs*, for a stage that
    groups rows, are ``(kept key, folded key)`` pairs. *chars* and *lessons*, for a
    stage that would add a block, are its size and each added lesson's
    ``key``, ``tier``, ``source`` and ``created_at``. *topics*, for the topic
    index, are each topic's ``id``, ``count`` and hashed ``members``. Like :func:`record`, a later
    record replaces an earlier one and a call outside a collection is a no-op.
    """
    if kind not in STAGE_KINDS:
        raise ValueError(f"unknown receipt stage {kind!r}")
    sink = _SINK.get()
    if sink is None:
        return

    def keys(rows: Iterable[object]) -> list[str]:
        named = (row if isinstance(row, str) else row_key(row) for row in rows)
        return [key for key in named if key]

    sink[kind] = _stage_entry(
        mode,
        policy,
        keys(would_add),
        keys(would_drop),
        _pair_list(list(pairs)) if pairs is not None else None,
        chars=_count_field(chars) if chars is not None else None,
        lessons=_lesson_list(list(lessons)) if lessons is not None else None,
        topics=_topic_list(list(topics)) if topics is not None else None,
    )


def build_line(
    receipts: dict[str, dict[str, Any]],
    *,
    session_key: str,
    turn_index: int,
    user_msg_id: str,
    model: str,
    agent: str,
    phase: str,
    store: str,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The receipt line for one composition, or ``None`` when nothing was recorded.

    A turn whose composition rendered no lesson block (a per-turn build after the
    session start, with no per-message lessons) and recorded no stage writes no
    line: the lessons in front of the model are still the ones the session's
    earlier lines recorded. A stage record alone still writes one, so its data
    is kept.
    """
    if not any(kind in receipts for kind in KINDS):
        return None
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    head, sep, _ = session_key.partition(":")
    line: dict[str, Any] = {
        "ts": stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "session_key": session_key,
        "turn_index": int(turn_index),
        "user_msg_id": user_msg_id or "",
        "model": model or "",
        "agent": agent or "",
        "surface": (head.strip() or "dashboard") if sep else "dashboard",
        "phase": phase or "",
        "memory_store": store or "",
    }
    for kind in _BLOCK_KINDS:
        entry = receipts.get(kind) or {}
        line[kind] = list(entry.get("ids") or [])
        if kind in _COUNTED_KINDS:
            line[f"{kind}_omitted"] = int(entry.get("omitted") or 0)
    for kind in STAGE_KINDS:
        stage = receipts.get(kind)
        if isinstance(stage, dict):
            entry = _stage_from(stage)
            if kind in _CONTROL_BLOCK:
                dropped = set(entry["would_drop"]) | {p[1] for p in entry.get("pairs", ())}
                kept = [k for k in line[_CONTROL_BLOCK[kind]] if k not in dropped]
                control = _trace.control_keys(session_key, kept)
                if control:
                    entry["control"] = control
            line[kind] = entry
    return line


def build_outcome_line(
    kind: str,
    *,
    session_key: str,
    store: str,
    ids: Iterable[object],
    lessons: int = 0,
    fact_ranks: Iterable[int] = (),
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """One outcome line for :func:`schedule_write`, or ``None`` when it names no key.

    The line carries the session's tag (:func:`kiro_crew.memory_shadow_trace.session_tag`),
    never its key, and at most ``OUTCOME_IDS_CAP`` memory keys, never a query or a
    rule. A ``recall`` line also carries *lessons*, how many of its leading keys
    are lessons, and *fact_ranks*, each remaining fact key's position in the
    delivered facts block, so the report can rank each key within its own block. The caller writes one only
    while a memory stage is on and never for an incognito or temporary session.
    """
    if kind not in OUTCOME_KINDS:
        raise ValueError(f"unknown outcome kind {kind!r}")
    keys = list(dict.fromkeys(k for k in ids if isinstance(k, str) and k))
    if not keys:
        return None
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    keys = keys[: _trace.OUTCOME_IDS_CAP]
    field: dict[str, Any] = {"mode": "trace", "policy": _trace.TRACE_VERSION, "ids": keys}
    if kind == RECALL:
        field["lessons"] = min(max(lessons, 0), len(keys))
        ranks = [r for r in fact_ranks if isinstance(r, int) and not isinstance(r, bool)]
        if len(ranks) == len(keys) - field["lessons"]:
            field["fact_ranks"] = ranks
    return {
        "ts": stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "sk": _trace.session_tag(session_key),
        "phase": kind,
        "memory_store": store or "",
        kind: field,
    }


def user_row_mid(row: object) -> str:
    """The transcript id (``meta.mid``) of the row that opened the turn, or ``""``.

    *row* is the triggering row the turn froze on entry, before prompt expansion
    or a delivery could append another. Only a ``user`` row names a message a
    person sent; a synthetic turn (a nudge, a sub-agent completion) has none to
    join on.
    """
    if not isinstance(row, dict) or row.get("role") != "user":
        return ""
    from kiro_crew.dashboard.state import row_mid

    return row_mid(row) or ""


def records_session(memory_mode: object) -> bool:
    """Whether a session in *memory_mode* writes receipts: never a private one."""
    # Imported here: the lesson renderer imports this module, and the history
    # module's import chain reaches that renderer.
    from kiro_crew.history_derivation import is_incognito_transcript

    return not is_incognito_transcript(memory_mode)


def _receipt_dir() -> Path:
    return data_home() / "usage" / "injections"


def _as_dict(raw: object) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _sample(raw: object) -> tuple[int, int]:
    """A ``[lines, bytes]`` sample entry; a malformed one counts as full, never empty."""
    if raw is None:
        return 0, 0
    if (
        isinstance(raw, list)
        and len(raw) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in raw)
    ):
        return raw[0], raw[1]
    return _caps.SAMPLES_TOTAL, _caps.SAMPLE_BYTES_CAP


def _cap_stage_fields(line: dict[str, Any], now: datetime) -> dict[str, Any]:
    """*line* with each stage field kept only while it is inside every cap.

    Counts every stage field in the stage log first, so a field dropped by a cap
    is still counted. The caller holds :data:`_STAGE_LOG_LOCK`.
    """
    present = [kind for kind in _CAPPED_KINDS if isinstance(line.get(kind), dict)]
    if not present:
        return line
    path = _receipt_dir() / _STAGE_LOG_NAME
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    # Any other read or parse failure raises: the caller then drops the field,
    # because a log it cannot read cannot bound it.
    state = _as_dict(state)
    counts = _as_dict(state.get("counts"))
    stages = _as_dict(state.get("stages"))
    day = now.date().isoformat()
    capped = dict(line)
    for kind in present:
        entry = line[kind]
        by_kind = _as_dict(counts.get(day))
        by_mode = _as_dict(by_kind.get(kind))
        tally = _as_dict(by_mode.get(str(entry.get("mode"))))
        if kind in OUTCOME_KINDS:
            sizes = [("ids", len(entry.get("ids") or ()))]
        else:
            sizes = [
                ("would_add", _added_count(entry)),
                ("would_drop", len(entry.get("would_drop") or ())),
            ]
        for name, n in (("lines", 1), *sizes):
            tally[name] = _caps._count(tally.get(name)) + n
        if kind in _STORE_COUNTED_KINDS:
            # Per store too, so a store's report counts only its own days and
            # keeps counting them after the sample window closes.
            stores = _as_dict(tally.get("stores"))
            store = _as_dict(stores.get(str(line.get("memory_store") or "default")))
            store["lines"] = _caps._count(store.get("lines")) + 1
            store["would_add"] = _caps._count(store.get("would_add")) + _added_count(entry)
            stores[str(line.get("memory_store") or "default")] = store
            tally["stores"] = stores
        by_mode[str(entry.get("mode"))] = tally
        by_kind[kind] = by_mode
        counts[day] = by_kind
        stage = _as_dict(stages.get(kind))
        raw_start = stage.get("started_at")
        started = _caps._parse_instant(raw_start) if isinstance(raw_start, str) else None
        # The shadow report scores the store-counted stages only on samples of the
        # current trace version, so a new trace version restarts their window too.
        retraced = kind in _STORE_COUNTED_KINDS and stage.get("trace") != _trace.TRACE_VERSION
        if stage.get("policy") != entry.get("policy") or started is None or retraced:
            started = now
            stage = {"policy": entry.get("policy"), "started_at": now.isoformat()}
            if kind in _STORE_COUNTED_KINDS:
                stage["trace"] = _trace.TRACE_VERSION
        # ``{day: [lines, bytes]}`` of fields written under this policy version.
        samples = _as_dict(stage.get("samples"))
        if kind in OUTCOME_KINDS:
            # Outcome lines must keep flowing while any stage window is open, so
            # their budget rolls: only the last window's days count, and time
            # since the first line never closes it.
            floor = (now - timedelta(seconds=_caps.SHADOW_SAMPLE_WINDOW_SECS)).date().isoformat()
            samples = {d: v for d, v in samples.items() if d >= floor}
            started = now
        size = len(json.dumps(entry, separators=(",", ":")))
        spent = [_sample(v) for v in samples.values()]
        today = _sample(samples.get(day))
        if (
            (now - started).total_seconds() < _caps.SHADOW_SAMPLE_WINDOW_SECS
            and today[0] < _caps.SAMPLES_PER_DAY
            and sum(n for n, _ in spent) < _caps.SAMPLES_TOTAL
            and sum(b for _, b in spent) + size <= _caps.SAMPLE_BYTES_CAP
        ):
            samples[day] = [today[0] + 1, today[1] + size]
        else:
            del capped[kind]
        stage["samples"] = samples
        stages[kind] = stage
    cutoff = (now - timedelta(days=_caps.COUNTER_DAYS_KEPT)).date().isoformat()
    counts = {d: v for d, v in counts.items() if d >= cutoff}
    from kiro_crew.atomic_write import atomic_write

    if not path.parent.exists():
        mkdirs_owner_only(path.parent)
    atomic_write(
        path,
        json.dumps({"counts": counts, "stages": stages}, sort_keys=True),
        mode=0o600,
    )
    return capped


def write_line(line: dict[str, Any]) -> None:
    """Append *line* to the shard for its local day (blocking I/O).

    Never raises: the receipt is an observation of a turn, and failing to write it
    must not fail the turn. A stage field past its caps is left off the line; an
    outcome line whose field is past its caps is not written.
    """
    try:
        stamp = datetime.fromisoformat(str(line["ts"]).replace("Z", "+00:00"))
        path = _receipt_dir() / f"{stamp.astimezone().strftime('%Y-%m-%d')}.jsonl"
        staged = any(kind in line for kind in STAGE_KINDS)
        with _STAGE_LOG_LOCK:
            try:
                line = _cap_stage_fields(line, stamp.astimezone(timezone.utc))
            except Exception:  # noqa: BLE001 -- an unbounded field is never written
                logger.warning(
                    "injection receipt: could not read or rewrite the stage log; dropped %s",
                    ", ".join(k for k in _CAPPED_KINDS if k in line),
                    exc_info=True,
                )
                line = {k: v for k, v in line.items() if k not in _CAPPED_KINDS}
        if line.get("phase") in OUTCOME_KINDS and line["phase"] not in line:
            return
        if staged and _empty_after_caps(line):
            return
        if not path.parent.exists():
            mkdirs_owner_only(path.parent)
        text = json.dumps(line, ensure_ascii=False, separators=(",", ":"))
        # The Windows C runtime emulates append with a seek then a write, so two
        # turns can write over each other's line; an append-only handle has the
        # filesystem place each write at end-of-file.
        if platform_compat.IS_POSIX:
            shard = open(path, "a", encoding="utf-8", opener=owner_only_opener_for(path))
        else:
            fd = platform_compat.win_open_no_reparse(
                path, directory=False, links_only=True, append=True
            )
            shard = open(fd, "a", encoding="utf-8")
        with shard as fh:
            fh.write(text + "\n")
    except Exception:  # noqa: BLE001 -- an observation must never fail the turn
        logger.warning(
            "injection receipt: could not append the %s line",
            line.get("phase") or "receipt",
            exc_info=True,
        )


def _empty_after_caps(line: dict[str, Any]) -> bool:
    """Whether a line that carried stage fields now carries nothing at all.

    :func:`build_line` writes no line for a turn that recorded nothing, so a
    follow-up turn kept only by stage fields the caps removed is not written
    either.
    """
    if any(kind in line for kind in STAGE_KINDS):
        return False
    return not any(line.get(kind) for kind in _BLOCK_KINDS) and not any(
        line.get(f"{kind}_omitted") for kind in _COUNTED_KINDS
    )


def schedule_write(line: dict[str, Any] | None) -> None:
    """Hand *line* to a worker thread and return at once.

    No suspension point: the dispatch gate that calls this sits between two reads
    that must stay atomic. Outside a running loop the line is written inline.
    """
    if line is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        write_line(line)
        return
    loop.run_in_executor(None, write_line, line)

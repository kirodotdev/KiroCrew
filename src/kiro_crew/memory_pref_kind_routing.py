"""Keep work status out of ``pref.*`` and ``user.*`` facts, by the kind-routing label.

:mod:`kiro_crew.memory_kind_routing` drops a ``state`` item (the status of
tracked work) from consolidation's ``project.*`` writes only. A model that files
that status under ``pref.*`` or ``user.*`` instead goes around it, and the rows
then read as the owner's preferences. This stage labels those items with the same
label call and the same ``state`` rules (:func:`label_prompt`), so there is no
second classifier; only the closing line differs, since kind routing's own call
says every ``pref.*`` / ``user.*`` item is a fact.

Only consolidation's ``semantic`` creates and updates are read. Consolidation
writes never carry ``source="user_explicit"`` (a fact you save yourself takes
another path), a ``delete`` is never routed, and the preferences file is never
touched.

``memory.pref_kind_routing`` picks the mode:

* ``off`` (default) -- nothing is read, asked or logged; prompts and writes are
  today's.
* ``shadow`` -- the consolidation prompt and every write are ``off``'s. Once the
  writes are done, one separate label call (:func:`label_pref_kinds`) is handed
  only the keys and values of the items that reached the writers, and the log counts, under the caps below,
  which ones ``enforce`` would drop. A failed call logs nothing.
* ``enforce`` -- the consolidation prompt carries :data:`PROMPT_RULE`. Before the
  writes, the label call labels the items and a ``state`` item is not written and
  is audited under ``SemanticRejectCode.WORK_STATE``, as kind routing does for
  ``project.*``. A failed call raises :class:`KindLabelUnavailable` and the pass
  takes kind routing's failure path. Stored rows are never changed.

The log follows :mod:`kiro_crew.memory_fact_origin_gate`: the store's
``memory_meta`` table, keys and counts only, never a value:

* one counter row per UTC day (``memory_pref_kind_log:counts:<day>``), by mode and
  kind (``pref``, ``user``): items labelled (``facts``) and labelled ``state``;
* id rows (``memory_pref_kind_log:ids:<day>``), shadow only: the ``state`` keys, at
  most :data:`IDS_PER_DAY` a day, within the kind-routing totals, for
  ``SHADOW_SAMPLE_WINDOW_SECS`` after shadow first logged (restarted by a
  :data:`RULES_VERSION` change);
* control rows (``memory_pref_kind_log:control:<day>``), shadow only: a hashed
  sample of the keys it keeps.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, NamedTuple

from kiro_crew import memory_kind_routing as _kinds
from kiro_crew import memory_shadow_trace as _trace
from kiro_crew.config.memory_sections import pref_kind_routing_mode_from
from kiro_crew.memory_kind_routing import KindDecision, KindLabelUnavailable, LabelCall
from kiro_crew.vector_memory_constants import _MAX_SEMANTIC_PER_CONSOLIDATION

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger(__name__)

MODE_OFF: Final = "off"
MODE_SHADOW: Final = "shadow"
MODE_ENFORCE: Final = "enforce"

#: Key prefixes this stage routes, and the kind each is counted under.
ROUTED_PREFIXES: Final = (("pref.", "pref"), ("user.", "user"))

#: The label call's closing rule here, in place of kind routing's "always facts".
PREF_TAIL: Final = (
    "A preference, habit or personal detail the owner stated about themselves is a "
    '"fact", whatever its key. '
)
#: The ``kind`` rules this stage's label call asks: kind routing's, with :data:`PREF_TAIL`.
PREF_KIND_RULES: Final = (
    _kinds._KIND_RULES_HEAD + _kinds.WIDER_STATE_RULES + _kinds.MIXED_ITEM_RULE + PREF_TAIL
)

#: The line ``enforce`` adds to the consolidation prompt's semantic rules.
PROMPT_RULE: Final = (
    "pref.* and user.* keys hold only the owner's own stated preferences and facts "
    "about who they are; work progress, task status and findings go under project.*. "
)

IDS_PER_DAY: Final = 150
#: Bump when what is routed changes, so the log can tell ids taken under old rules.
RULES_VERSION: Final = 1

_META_PREFIX: Final = "memory_pref_kind_log:"
COUNTS_PREFIX: Final = _META_PREFIX + "counts:"
IDS_PREFIX: Final = _META_PREFIX + "ids:"
SHADOW_STARTED_KEY: Final = _META_PREFIX + "shadow_started_at"
RULES_VERSION_KEY: Final = _META_PREFIX + "rules_version"


def configured_mode() -> str:
    """``memory.pref_kind_routing`` from the live config; the default when unreadable."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        raw = getattr(KiroCrewConfig.load().memory, "pref_kind_routing", None)
    except Exception:
        logger.debug("Could not read memory.pref_kind_routing; using the default", exc_info=True)
        raw = None
    return pref_kind_routing_mode_from(raw)


def prompt_rule_for(mode: str) -> str:
    """The text *mode* adds to the consolidation prompt: :data:`PROMPT_RULE` under enforce only."""
    return PROMPT_RULE if pref_kind_routing_mode_from(mode) == MODE_ENFORCE else ""


def _routed_kind(item: object) -> str | None:
    """``pref`` or ``user`` for a create or update under a well-formed routed key, else ``None``."""
    from kiro_crew.vector_memory_runtime.semantic import _KEY_PATTERN, _MAX_KEY_LEN

    if not isinstance(item, dict) or item.get("delete") or item.get("value") is None:
        return None
    key = item.get("key")
    if not isinstance(key, str) or len(key) > _MAX_KEY_LEN or not _KEY_PATTERN.fullmatch(key):
        return None
    for prefix, kind in ROUTED_PREFIXES:
        if key.startswith(prefix):
            return kind
    return None


def routed_items(fenced: dict) -> list[dict]:
    """The items of *fenced* (the answer after the delete fence) this stage labels, in order.

    Only the first ``_MAX_SEMANTIC_PER_CONSOLIDATION``, the ones a writer reaches.
    """
    items = fenced.get("semantic") if isinstance(fenced, dict) else None
    if not isinstance(items, list):
        return []
    return [i for i in items[:_MAX_SEMANTIC_PER_CONSOLIDATION] if _routed_kind(i)]


def label_prompt(decisions: list[KindDecision]) -> str:
    """Kind routing's label prompt for *decisions*, under :data:`PREF_KIND_RULES`."""
    return _kinds.label_prompt(decisions, rules=PREF_KIND_RULES)


class PrefRouting(NamedTuple):
    """What the label call said about the routed items, and the result to write."""

    result: dict
    mode: str
    #: ``(kind, key, label)`` per routed item, in order.
    labelled: tuple[tuple[str, str, str], ...] = ()
    #: The routed items as the label call saw them, for the enforce audit.
    decisions: tuple[KindDecision, ...] = ()

    @property
    def state_keys(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(key for _, key, label in self.labelled if label == _kinds.KIND_STATE)
        )

    @property
    def kept_keys(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(key for _, key, label in self.labelled if label != _kinds.KIND_STATE)
        )

    @property
    def loggable(self) -> bool:
        return self.mode != MODE_OFF and bool(self.labelled)


async def label_pref_kinds(result: dict, fenced: dict, ask: LabelCall, mode: str) -> PrefRouting:
    """Label :func:`routed_items` of *fenced* in one call and apply *mode* to *result*.

    *fenced* is ``_withhold_unseen_deletes`` on *result*, so it holds *result*'s own
    item objects. ``shadow`` returns *result* itself. ``enforce`` returns a shallow
    copy whose ``semantic`` array leaves out, by identity, each item labelled
    ``state`` and every item past *fenced*'s first ``_MAX_SEMANTIC_PER_CONSOLIDATION``,
    which no writer reaches: a dropped item never lets an unlabelled one move into
    the writers' window. An item the answer gives no known kind is a fact, as in
    kind routing.

    Raises :class:`KindLabelUnavailable` when there are items and the call was not
    sent, failed, timed out or answered no ``{"kinds": {...}}`` object.
    """
    mode = pref_kind_routing_mode_from(mode)
    items = routed_items(fenced)
    if mode == MODE_OFF or not items:
        return PrefRouting(result, mode)
    decisions = [KindDecision(i["key"], _kinds.KIND_FACT, i["value"]) for i in items]
    answer = await _kinds._ask_labels(decisions, ask, PREF_KIND_RULES)
    labels = _kinds.labels_by_index(answer, len(items))
    if labels is None:
        raise KindLabelUnavailable(
            f"pref kind label call gave no usable answer for {len(items)} items"
        )
    kinds = [label or _kinds.KIND_FACT for label in labels]
    labelled = tuple(
        (str(_routed_kind(item)), str(item["key"]), kind) for item, kind in zip(items, kinds)
    )
    refused = tuple(
        KindDecision(d.key, kind, d.value)
        for d, kind in zip(decisions, kinds)
        if kind == _kinds.KIND_STATE
    )
    routing = PrefRouting(result, mode, labelled, refused)
    semantic = result.get("semantic")
    if mode != MODE_ENFORCE or not refused or not isinstance(semantic, list):
        return routing
    dropped = {id(item) for item, kind in zip(items, kinds) if kind == _kinds.KIND_STATE}
    dropped |= {id(item) for item in fenced["semantic"][_MAX_SEMANTIC_PER_CONSOLIDATION:]}
    kept = [item for item in semantic if id(item) not in dropped]
    return routing._replace(result={**result, "semantic": kept})


def without_routed(result: dict, fenced: dict) -> dict:
    """Leave out routed items and overflow when a pass cannot label its write window.

    *fenced* is the same answer after ``_withhold_unseen_deletes``. Exclude its
    overflow by identity so filtering cannot promote an unlabelled item into the
    writers' window.
    """
    items = result.get("semantic")
    if not isinstance(items, list):
        return result
    overflow = {id(item) for item in fenced["semantic"][_MAX_SEMANTIC_PER_CONSOLIDATION:]}
    return {
        **result,
        "semantic": [item for item in items if id(item) not in overflow and not _routed_kind(item)],
    }


# ── The bounded log ─────────────────────────────────────────────────────────


def _bump_counts(db: "sqlite3.Connection", routing: PrefRouting, now: datetime) -> None:
    day = now.date().isoformat()
    key = COUNTS_PREFIX + day
    counts = _kinds._loads_dict(_kinds._read(db, key))
    by_kind = counts.get(routing.mode)
    by_kind = by_kind if isinstance(by_kind, dict) else {}
    for kind, _key, label in routing.labelled:
        entry = by_kind.get(kind)
        entry = entry if isinstance(entry, dict) else {}
        entry["facts"] = _kinds._count(entry.get("facts")) + 1
        entry["state"] = _kinds._count(entry.get("state")) + int(label == _kinds.KIND_STATE)
        by_kind[kind] = entry
    counts[routing.mode] = by_kind
    _kinds._upsert(db, key, json.dumps(counts, sort_keys=True), now.isoformat())
    cutoff = (now - timedelta(days=_kinds.COUNTER_DAYS_KEPT)).date().isoformat()
    db.execute(
        "DELETE FROM memory_meta WHERE key GLOB ? AND key < ?",
        (COUNTS_PREFIX + "*", COUNTS_PREFIX + cutoff),
    )


def _add_ids(
    db: "sqlite3.Connection", routing: PrefRouting, now: datetime, session_key: str
) -> None:
    """Append the ``state`` keys to today's id row, within every cap."""
    keys = routing.state_keys
    if not keys:
        return
    stamp = now.isoformat()
    if _kinds._read(db, RULES_VERSION_KEY) != str(RULES_VERSION):
        _kinds._upsert(db, RULES_VERSION_KEY, str(RULES_VERSION), stamp)
        _kinds._upsert(db, SHADOW_STARTED_KEY, stamp, stamp)
    _trace.open_window(db, _META_PREFIX, stamp)
    started = _kinds._parse_instant(_kinds._read(db, SHADOW_STARTED_KEY))
    if started is None:
        started = now
        _kinds._upsert(db, SHADOW_STARTED_KEY, stamp, stamp)
    if (now - started).total_seconds() >= _kinds.SHADOW_SAMPLE_WINDOW_SECS:
        return
    today_key = IDS_PREFIX + now.date().isoformat()
    today = _kinds._loads_list(_kinds._read(db, today_key))[:IDS_PER_DAY]
    room = IDS_PER_DAY - len(today)
    if room <= 0:
        return
    today += [
        {
            "key": k,
            "path": "consolidation",
            "rules": RULES_VERSION,
            **_trace.stamp(session_key, now),
        }
        for k in keys[:room]
    ]
    rows: dict[str, list] = {
        str(key): _kinds._loads_list(raw)
        for key, raw in db.execute(
            "SELECT key, value FROM memory_meta WHERE key GLOB ? ORDER BY key",
            (IDS_PREFIX + "*",),
        ).fetchall()
    }
    rows[today_key] = today
    _kinds._trim_samples(db, rows, today_key, stamp)


def record_pref_kind_routing(
    store: "VectorMemoryStore",
    routing: PrefRouting,
    *,
    now: datetime | None = None,
    session_key: str = "",
) -> bool:
    """Write *routing*'s counters, and its ids (shadow) or refusals (enforce).

    *session_key* is the chat the facts came from; only its tag is written. Its own
    transaction under the store's lock. Never raises: a log is not worth a pass.
    """
    if not routing.loggable:
        return False
    instant = now or _kinds._utcnow()
    try:
        with store._db_lock:
            db = store.db
            db.execute("BEGIN IMMEDIATE")
            try:
                _bump_counts(db, routing, instant)
                if routing.mode == MODE_SHADOW:
                    _add_ids(db, routing, instant, session_key)
                    _trace.add_control(
                        db,
                        _META_PREFIX,
                        routing.kept_keys,
                        session_key=session_key,
                        rules=RULES_VERSION,
                        now=instant,
                    )
                else:
                    audit = _kinds.KindRouting({}, _kinds.MODE_ENFORCE, routing.decisions)
                    _kinds._audit_refusals(db, audit, f"consolidation:{session_key}")
                db.commit()
            except BaseException:
                db.rollback()
                raise
    except Exception:
        logger.warning("Could not record pref kind routing", exc_info=True)
        return False
    return True

"""One-time migration of the text pins a chat kept before pins named memory records.

Before pinned memory pinned records, a chat kept free-text entries in its own
transcript: ``notice`` (or ``card``) rows whose ``meta.kind`` is
:data:`OLD_KIND` and whose ``meta.state`` holds ``{"entries": [{id, text,
added_at}], "next_id"}``. The newest such row is the chat's set, read from the live
transcript first and then from its size-rotation archive.

:func:`plan` reads that set and, for each entry, finds the memory of the chat's own
store that says the same thing, writing nothing. :func:`format_plan` is what a
person reads before choosing which entries to migrate, and :func:`apply` acts only
on the entries they chose (``include``):

- ``pin_existing``: one live lesson, fact or episode matches, exactly or nearly
  (:func:`normalize`, :data:`NEAR_RATIO`); it is pinned.
- ``save_new``: nothing matches; the text is saved as a new fact under
  ``user.pinned_<hash>`` through the store's fact writer, then pinned. The lesson
  writer is never used, because its dedup can supersede other lessons.
- ``review``: two or more records match equally well; nothing is chosen.
- ``skip``: the entry is empty, or the chat is not persistent, or another reason
  stops it; the reason is given.

No existing memory is merged, edited, deleted or superseded, and the old rows stay
in the transcript as history. Each migrated entry leaves a receipt in the chat's
metadata line (:data:`RECEIPTS_FIELD`, ``{old id: "<kind>:<record id>"}``), written
in the same compare-and-set as its pin, so running :func:`apply` again does nothing
for it. It does not depend on ``memory.pinned_memory``: it only writes pins.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import time
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final

from kiro_crew import pinned_memory as pm

logger = logging.getLogger(__name__)

#: ``meta.kind`` of an old state row. Stored data: rows already written carry it.
OLD_KIND: Final = "session_reminders"
_OLD_ROLES: Final = frozenset({"notice", "card"})
#: The metadata-line field holding the receipts of migrated entries.
RECEIPTS_FIELD: Final = "pinned_memories_migrated"
#: The key prefix a text saved as a new fact gets: ``user.`` is a prefix every
#: store's fact writer admits, as Crew's own provider writer uses for a fact with
#: no key of its own.
NEW_KEY_PREFIX: Final = "user.pinned_"
#: A ``difflib`` ratio on the normalized forms at or above which two texts match
#: nearly: a changed word or a punctuation edit in a sentence of about 20 words.
NEAR_RATIO: Final = 0.95
#: How a new fact is written: the confidence and source Crew's own provider writer
#: gives a fact a person moved into memory.
_FACT_CONFIDENCE: Final = 0.9
_FACT_SOURCE: Final = "owner"
#: Characters of each side :func:`format_plan` shows.
_SHOWN: Final = 80

PIN_EXISTING: Final = "pin_existing"
SAVE_NEW: Final = "save_new"
REVIEW: Final = "review"
SKIP: Final = "skip"
EXACT: Final = "exact"
NEAR: Final = "near"


@dataclass(frozen=True)
class Candidate:
    """A live record an old entry matches."""

    kind: str
    id: str
    text: str
    match: str
    ratio: float


@dataclass(frozen=True)
class PlanRow:
    """What :func:`apply` would do for one old entry."""

    id: str
    text: str
    action: str
    match: str = ""
    ratio: float = 0.0
    kind: str = ""
    record_id: str = ""
    record_text: str = ""
    candidates: tuple[Candidate, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class Outcome:
    """What :func:`apply` did for one included entry."""

    id: str
    outcome: str
    kind: str = ""
    record_id: str = ""
    detail: str = ""


# ── Reading the old set ──


def _entries_of(row: object) -> list[Mapping[str, Any]] | None:
    """The entries an old state row holds, ``None`` when *row* is not one."""
    if not isinstance(row, Mapping) or row.get("role") not in _OLD_ROLES:
        return None
    meta = row.get("meta")
    if not isinstance(meta, Mapping) or meta.get("kind") != OLD_KIND:
        return None
    state = meta.get("state")
    if not isinstance(state, Mapping) or not isinstance(state.get("entries"), list):
        return None
    return [e for e in state["entries"] if isinstance(e, Mapping)]


def _first_state(rows: Iterable[object]) -> list[Mapping[str, Any]] | None:
    for row in rows:
        entries = _entries_of(row)
        if entries is not None:
            return entries
    return None


def old_entries(session_key: str, log: Any) -> list[Mapping[str, Any]]:
    """The chat's newest old set: the live transcript, then its rotation archive.

    A transcript that cannot be read raises; it is never taken for an empty set.
    """

    def _newest(rows: Iterator[dict]) -> list[Mapping[str, Any]] | None:
        return _first_state(rows)

    found = log.read_newest_first(session_key, _newest)
    if found is None:
        found = _first_state(reversed(log.read_rotated_messages(session_key)))
    return found or []


# ── Matching ──


def _strip_list_marker(text: str) -> str:
    """*text* without one leading ``-``/``*``/``•`` bullet or ``1.``/``1)`` number."""
    if len(text) > 1 and not text[0].isalnum() and text[1].isspace():
        return text[1:]
    digits = len(text) - len(text.lstrip("0123456789"))
    if 0 < digits < len(text) - 1 and text[digits] in ".)" and text[digits + 1].isspace():
        return text[digits + 1 :]
    return text


def _strip_edges(text: str) -> str:
    """*text* without whitespace, quotes or other punctuation at either end."""
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or unicodedata.category(text[start])[0] == "P"):
        start += 1
    while end > start and (
        text[end - 1].isspace() or unicodedata.category(text[end - 1])[0] == "P"
    ):
        end -= 1
    return text[start:end]


def normalize(text: object) -> str:
    """*text* casefolded, its whitespace collapsed, list markers and edge punctuation gone."""
    current = " ".join(str(text).casefold().split())
    while True:
        stripped = _strip_edges(_strip_list_marker(current.strip()))
        if stripped == current:
            return current
        current = stripped


def _letters_and_digits(normalized: str) -> str:
    return "".join(c for c in normalized if c.isalnum())


def _similarity(entry: str, other: str) -> tuple[str, float] | None:
    """How *other* matches *entry* (both normalized): ``(EXACT|NEAR, ratio)`` or ``None``."""
    if not other:
        return None
    if other == entry:
        return EXACT, 1.0
    matcher = difflib.SequenceMatcher(None, entry, other, autojunk=False)
    close = (
        matcher.real_quick_ratio() >= NEAR_RATIO
        and matcher.quick_ratio() >= NEAR_RATIO
        and matcher.ratio() >= NEAR_RATIO
    )
    loose = _letters_and_digits(entry)
    if close or (loose and loose == _letters_and_digits(other)):
        return NEAR, matcher.ratio()
    return None


def _store_records(vectors: Any) -> Iterator[tuple[str, str, list[str]]]:
    """Every live record as ``(kind, id, texts it may be compared on)``."""
    from kiro_crew.vector_memory_runtime.lessons import (
        _lesson_display_text,
        _lesson_fields_for_row,
    )

    for key, value_json in vectors._fetch_all_locked(
        "SELECT key, value_json FROM semantic_memory WHERE is_deleted = 0"
    ):
        try:
            decoded = json.loads(value_json)
        except (TypeError, ValueError, RecursionError):
            continue
        if pm.kind_of_key(key) == "directive":
            fields = _lesson_fields_for_row(decoded, key)
            if fields is None:
                continue
            # The rule alone, and as shown with its NOT clause.
            yield "directive", key, [fields[0], _lesson_display_text(decoded)]
        elif isinstance(decoded, str):
            yield "fact", key, [decoded]
    for record_id, text in vectors._fetch_all_locked(
        "SELECT id, text FROM episodic_memories WHERE is_deleted = 0"
    ):
        if isinstance(text, str):
            yield "episode", record_id, [text]


def _best(entry: str, texts: list[str]) -> tuple[str, float] | None:
    found = [s for s in (_similarity(entry, normalize(t)) for t in texts) if s is not None]
    return max(found, key=lambda s: (s[0] == EXACT, s[1])) if found else None


def new_key(text: str) -> str:
    """The key a migrated text is saved under when no memory matches it."""
    return NEW_KEY_PREFIX + hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()[:12]


# ── Plan ──


def _bound(session_key: str, log: Any) -> tuple[pm.Binding | None, Any, str]:
    """The chat's binding and its store's vector tier, or why its entries may not be migrated.

    The store is the one the chat's binding names, never one a caller passes.
    """
    try:
        binding = pm.chat_binding(session_key, log)
    except pm.Refused as refused:
        return None, None, f"pinned memory is not available in this chat ({refused.reason})"
    if binding.mode != "persistent":
        return None, None, "the chat is not persistent"
    vectors = pm._vectors_for(binding.store)
    if vectors is None:
        return None, None, "the chat's memory store is not available"
    return binding, vectors, ""


def _new_fact_refusal(vectors: Any, key: str, text: str) -> str:
    """Why *text* cannot be saved as the new fact *key*, ``""`` when it can."""
    row = vectors._fetch_one_locked(
        "SELECT value_json, is_deleted FROM semantic_memory WHERE key = ?", (key,)
    )
    if row is not None:
        # Never revive a deleted fact or rewrite a live one.
        return "a deleted memory holds this key" if row[1] else "another memory holds this key"
    refused = vectors.validate_semantic(key, text, _FACT_CONFIDENCE, _FACT_SOURCE)
    if refused is not None:
        return f"the store would refuse it ({getattr(refused[0], 'value', refused[0])})"
    if len(pm.entry_text("fact", key, json.dumps(text))) > pm.ENTRY_MAX_CHARS:
        return f"longer than {pm.ENTRY_MAX_CHARS:,} characters as sent"
    return ""


def _saved_before(vectors: Any, key: str, text: str) -> bool:
    """Whether the live fact *key* already holds exactly *text*."""
    row = vectors._fetch_one_locked(
        "SELECT value_json FROM semantic_memory WHERE key = ? AND is_deleted = 0", (key,)
    )
    try:
        return row is not None and json.loads(row[0]) == text
    except (TypeError, ValueError):
        return False


def _row_for(
    entry_id: str, text: str, records: list[tuple[str, str, list[str]]], vectors: Any
) -> PlanRow:
    normalized = normalize(text)
    if not normalized:
        return PlanRow(entry_id, text, SKIP, reason="the entry is empty")
    found: list[Candidate] = []
    for kind, record_id, texts in records:
        best = _best(normalized, texts)
        if best is None:
            continue
        record = pm.read_record(vectors, kind, record_id)
        if record.live:
            found.append(Candidate(kind, record_id, record.text, best[0], round(best[1], 4)))
    if not found:
        key = new_key(text)
        refusal = _new_fact_refusal(vectors, key, text)
        if refusal:
            return PlanRow(entry_id, text, SKIP, kind="fact", record_id=key, reason=refusal)
        return PlanRow(entry_id, text, SAVE_NEW, kind="fact", record_id=key, record_text=text)
    level = EXACT if any(c.match == EXACT for c in found) else NEAR
    top = tuple(sorted((c for c in found if c.match == level), key=lambda c: -c.ratio))
    if len(top) > 1:
        return PlanRow(entry_id, text, REVIEW, match=level, candidates=top)
    (chosen,) = top
    return PlanRow(
        entry_id,
        text,
        PIN_EXISTING,
        match=chosen.match,
        ratio=chosen.ratio,
        kind=chosen.kind,
        record_id=chosen.id,
        record_text=chosen.text,
        candidates=top,
    )


def plan(session_key: str, *, log: Any) -> list[PlanRow]:
    """What :func:`apply` would do for each old entry of the chat. Writes nothing.

    Entries are matched against the chat's own store, as its binding names it.
    """
    entries = old_entries(session_key, log)
    _, vectors, refusal = _bound(session_key, log) if entries else (None, None, "")
    records = [] if refusal or not entries else list(_store_records(vectors))
    rows: list[PlanRow] = []
    for entry in entries:
        entry_id = entry.get("id")
        text = entry.get("text")
        entry_id = entry_id if isinstance(entry_id, str) else ""
        text = text if isinstance(text, str) else ""
        if refusal or not entry_id:
            rows.append(PlanRow(entry_id, text, SKIP, reason=refusal or "the entry has no id"))
            continue
        rows.append(_row_for(entry_id, text, records, vectors))
    return rows


def _short(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _SHOWN else flat[: _SHOWN - 1] + "…"


def format_plan(rows: list[PlanRow]) -> str:
    """One line per entry: id, action, match and ratio, the record, and both texts."""
    lines = []
    for row in rows:
        head = f"{row.id or '-'}  {row.action}"
        if row.action == REVIEW:
            options = "; ".join(
                f"{c.kind} {c.id} {c.ratio:.2f} {_short(c.text)!r}" for c in row.candidates
            )
            lines.append(f"{head}  {row.match}  {_short(row.text)!r}  candidates: {options}")
        elif row.action == PIN_EXISTING:
            lines.append(
                f"{head}  {row.match} {row.ratio:.2f}  {row.kind} {row.record_id}  "
                f"{_short(row.text)!r} -> {_short(row.record_text)!r}"
            )
        elif row.action == SAVE_NEW:
            lines.append(f"{head}  {row.kind} {row.record_id}  {_short(row.text)!r}")
        else:
            lines.append(f"{head}  {row.reason}  {_short(row.text)!r}")
    return "\n".join(lines)


# ── Apply ──


def receipts_of(metadata: Mapping[str, Any]) -> dict[str, str]:
    """The receipts a metadata line holds; a malformed field is a read error."""
    raw = metadata.get(RECEIPTS_FIELD)
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        raise pm.ReadError(RECEIPTS_FIELD)
    return dict(raw)


def _sent_chars(pins: list[pm.Pin], records: dict[tuple[str, str], pm.Record]) -> int:
    total = 0
    for pin in pins:
        record = records.get(pin.ref)
        if record is not None and record.live and record.incarnation == pin.incarnation:
            if len(record.text) <= pm.ENTRY_MAX_CHARS:
                total += len(record.text)
    return total


def _cap_refusal(pins: list[pm.Pin], chars: int, size: int) -> str:
    """The pin rule a record of *size* sent characters breaks, ``""`` when none."""
    if len(pins) >= pm.MAX_PINS:
        return "too_many"
    if size > pm.ENTRY_MAX_CHARS:
        return "entry_too_long"
    if chars + size > pm.HARD_CHARS:
        return "set_full"
    return ""


def apply(
    session_key: str,
    rows: list[PlanRow],
    *,
    include: set[str],
    log: Any,
) -> list[Outcome]:
    """Migrate the entries of *rows* whose id is in *include*; every other row is left out.

    Pins and receipts land in one compare-and-set of the chat's metadata line, so a
    line another writer changed meanwhile is not overwritten: the call answers
    ``not_saved`` for each entry, and a fact it saved stays saved and is found by
    the next plan.
    """
    chosen = [row for row in rows if row.id in include]
    if not chosen:
        return []
    binding, vectors, refusal = _bound(session_key, log)
    metadata, readable = log.get_metadata_status(session_key)
    if not readable or not isinstance(metadata, dict):
        raise pm.ReadError(session_key)
    store = binding.store if binding is not None else ""
    before = pm.load(session_key, log)
    receipts_before = receipts_of(metadata)
    if not refusal and before.pins and before.store != store:
        refusal = "the chat's pins belong to another memory store"
    pins = list(before.pins)
    receipts = dict(receipts_before)
    records = {p.ref: pm.read_record(vectors, p.kind, p.id) for p in pins} if vectors else {}
    chars = _sent_chars(pins, records)
    outcomes: list[Outcome] = []
    for row in chosen:
        if refusal:
            outcomes.append(Outcome(row.id, "refused", detail=refusal))
        elif row.id in receipts:
            kind, _, record_id = receipts[row.id].partition(":")
            outcomes.append(Outcome(row.id, "done_before", kind, record_id))
        elif row.action not in (PIN_EXISTING, SAVE_NEW):
            outcomes.append(Outcome(row.id, "not_applied", detail=row.reason or row.action))
        else:
            assert binding is not None
            outcome, record = _act(row, pins, chars, vectors, binding)
            outcomes.append(outcome)
            if record is None:
                continue
            receipts[row.id] = f"{outcome.kind}:{outcome.record_id}"
            if outcome.outcome == "pinned":
                pins.append(
                    pm.Pin(outcome.kind, outcome.record_id, record.incarnation, time.time())
                )
                chars += len(record.text)
    if binding is None or (pins == list(before.pins) and receipts == receipts_before):
        return outcomes
    after = pm.Pins(store, tuple(pins))
    written = pm.save(
        session_key,
        before,
        after,
        log,
        binding=binding,
        extra={RECEIPTS_FIELD: receipts},
        guard=lambda line: receipts_of(line) == receipts_before,
    )
    if written:
        return outcomes
    return [
        (
            Outcome(o.id, "not_saved", o.kind, o.record_id, "the chat's metadata line changed")
            if o.outcome in ("pinned", "already_pinned")
            else o
        )
        for o in outcomes
    ]


def _writes_off() -> str:
    """The setting that turns persistent memory writes off, ``""`` while they are on."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.memory_sections import memory_writes_off_key

    return memory_writes_off_key(KiroCrewConfig.load().memory) or ""


def _act(
    row: PlanRow, pins: list[pm.Pin], chars: int, vectors: Any, binding: pm.Binding
) -> tuple[Outcome, pm.Record | None]:
    """Pin the record *row* names, saving it first for ``save_new``.

    Returns the outcome and the live record a receipt is kept for, ``None`` when
    nothing was pinned.
    """
    kind, record_id = row.kind, row.record_id
    if any(p.ref == (kind, record_id) for p in pins):
        record = pm.read_record(vectors, kind, record_id)
        return Outcome(row.id, "already_pinned", kind, record_id), record
    # A fact an earlier run saved before its pin landed is pinned, not written again.
    if row.action == SAVE_NEW and not _saved_before(vectors, record_id, row.text):
        size = len(pm.entry_text("fact", record_id, json.dumps(row.text)))
        refused = _cap_refusal(pins, chars, size) or _new_fact_refusal(vectors, record_id, row.text)
        if refused:
            return Outcome(row.id, "refused", kind, record_id, refused), None
        writes_off = _writes_off()
        if writes_off:
            detail = f"persistent memory writes are turned off ({writes_off})"
            return Outcome(row.id, "refused", kind, record_id, detail), None
        # The mode is checked once more right before the memory is written.
        if not pm.still_bound(binding):
            return Outcome(row.id, "refused", kind, record_id, "the chat's mode changed"), None
        rejected = vectors.set_semantic(record_id, row.text, _FACT_CONFIDENCE, _FACT_SOURCE)
        if rejected is not None:
            detail = f"the store refused it ({getattr(rejected[0], 'value', rejected[0])})"
            return Outcome(row.id, "refused", kind, record_id, detail), None
    record = pm.read_record(vectors, kind, record_id)
    if not record.live:
        return Outcome(row.id, "refused", kind, record_id, "the memory is not live"), None
    if not record.incarnation:
        # A record from before life ids gets one now, as it is pinned.
        life = pm.life_for_pin(vectors, kind, record_id)
        if not life:
            return Outcome(row.id, "refused", kind, record_id, "the store keeps no life ids"), None
        record = replace(record, incarnation=life)
    refused = _cap_refusal(pins, chars, len(record.text))
    if refused:
        saved = " (saved, not pinned)" if row.action == SAVE_NEW else ""
        return Outcome(row.id, "refused", kind, record_id, refused + saved), None
    return Outcome(row.id, "pinned", kind, record_id), record

"""Pinned memory: memories a chat pins so they are sent again after every compaction.

A pin names one EXISTING memory of the chat's own store (a fact, a lesson or an
episode) by the id the Memory page shows. The chat keeps only which memories it
pinned; the text is read from the store each time it is sent, so an edited memory
is sent as it reads now and a deleted one stops being sent:

- on the first prompt after a compaction or window rebuild (:func:`compaction_block`);
- inside a running turn, right after the backend compacted it (:func:`midturn_text`,
  steered by the dashboard turn loop).

**The list lives in the transcript's metadata line**, field :data:`FIELD`:
``{"store": <the store's legacy name, "" for Global>, "pins": [...]}``. It follows the transcript through delete, restore, rotation and
rewind, is read each time and never cached, and an unreadable line is
:class:`ReadError`, never an empty list. Only the gateway route
(``dashboard/handlers/pinned_memory.py``) adds or removes pins; a send writes the line
only to drop a pin whose memory is gone, to follow a replaced lesson, or to record
that a notice was given.

Each pin carries the incarnation token its memory had when it was pinned
(:func:`kiro_crew.memory_record_metadata.incarnation_of`). A fact deleted and later
saved again under the same key keeps its id but gets a new token, so the pin reads
it as deleted rather than as the new, unrelated value.

**One binding.** :func:`chat_binding` is the only way pin code learns a chat's store
and whether it may pin at all. It serves ordinary dashboard chats, bot chats and a
bot's work chats; a cron chat, a chat connected to Slack or another channel, and a
transcript whose first line is not a metadata line are refused with a reason, as is a
chat whose store cannot be told (never Global by default). The chat's mode is checked
again right before every write and every send: a temporary chat gets nothing, an
incognito one may list, pin and unpin existing memories but saves none.

Sizes: a chat may pin any number of memories, each sent whole (every kind's writer
already bounds one memory far below the block). The one guard is the whole block: when
the pins together pass :data:`HARD_CHARS`, the most recently pinned that fit are sent and
the block's last line tells the agent, and only the agent, which were left out and to
unpin the ones the chat does not need now. The person sees nothing of it. Apart from
that, the list itself must fit the metadata line (:data:`HEADER_MAX_BYTES`): a pin that
would pass it is refused to the agent, and a fork carries the newest that fit.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The metadata-line field holding a chat's pins.
FIELD: Final = "pinned_memories"
#: The kinds of memory a pin can name, as the Memory page names them.
KINDS: Final = ("fact", "directive", "episode")
#: Kinds sent under the lessons context group, and under the memory group.
LESSON_KINDS: Final = frozenset({"directive"})
MEMORY_KINDS: Final = frozenset({"fact", "episode"})
#: ``meta.kind`` of a row pinned memory gives in the chat: a pin, an unpin, or a
#: notice a send gives.
NOTICE_KIND: Final = "pinned_memory_notice"
#: The role and class of those rows: a ``card`` of surface ``pinned``, which the
#: dashboard draws as the saved-lesson pill. Rows written before as ``notice`` rows
#: still read as notices.
ROW_ROLE: Final = "card"
ROW_CLASS: Final = "msg msg-card"
#: Why a notice was given; each is also kept in a pin's ``said`` so it is given once.
SAID_DELETED: Final = "deleted"
SAID_REPLACED: Final = "replaced"
SAID_EXPIRED: Final = "expired"
_SAID: Final = frozenset({SAID_DELETED, SAID_REPLACED, SAID_EXPIRED})
#: The header every block opens with, so the model never reads it as the user.
PINNED_MEMORY_PREFIX: Final = "[Kiro Crew pinned memory]"
PINNED_MEMORY_END: Final = "[End of pinned memory]"
#: Sent text the block never passes: under the 37,000-char rule budget, and about 40
#: person-taught rules at their p90 length (688 chars, 456 rules in one real store).
HARD_CHARS: Final = 30_000
#: Bytes the transcript's metadata line may reach with its pins: the 64 KiB
#: ``TRANSCRIPT_HEADER_MAX_BYTES`` every header reader takes, less 8 KiB for the line's
#: other fields. A line past that is skipped by export, import and the deferred notes.
HEADER_MAX_BYTES: Final = 56 * 1024
#: Sessions whose render gate this process keeps.
# shortcut: an LRU bound, so a session idle past 512 others reads as "no build yet"
# and gets no mid-turn send until its next prompt build; make it per-slot state if
# that shows.
_SESSIONS_KEPT: Final = 512

MODE_OFF: Final = "off"
MODE_ENFORCE: Final = "enforce"

_BLOCK_INTRO: Final = (
    "Memories this chat pinned, as they read now. Each applies until it is unpinned.\n"
)
#: The intro when the chat that started this one pinned some of them.
_BLOCK_INTRO_WITH_STARTER: Final = (
    "Memories pinned for this chat, as they read now. Each applies until it is unpinned.\n"
)
#: The tag on a pin the starter made, so the worker knows it cannot unpin it.
_STARTER_TAG: Final = ", from your starter"

#: The notice each reason gives, in the language the transcript's other notices use.
_NOTICES: Final = {
    SAID_DELETED: "A pinned memory was deleted. It is no longer sent.",
    SAID_REPLACED: "A pinned lesson was replaced. The new one is pinned instead.",
    SAID_EXPIRED: "Expired, still pinned: {text}",
}
#: The block's last line when not every pin fits: for the agent only, never a chat row.
_LEFT_OUT_LINE: Final = (
    "Pinned but not sent, as together they are too long: {names}. Unpin the ones this "
    "chat no longer needs (pinned_memory, op=unpin) so the rest fit; op=list shows "
    "their text.\n"
)
#: Characters of each left-out memory the line quotes.
_LEFT_OUT_QUOTE: Final = 40
#: Left-out pins the line names; the rest are counted.
# shortcut: a count bound so a chat with hundreds of pins left out keeps the line
# short; name them all if an agent ever needs the line itself to find one.
_LEFT_OUT_NAMED: Final = 10


@dataclass(frozen=True)
class Pin:
    """One pinned memory: which record, the life of it that was pinned, and what was said."""

    kind: str
    id: str
    incarnation: str
    pinned_at: float
    said: tuple[str, ...] = ()
    #: The slot key of the chat that started this one and pinned this memory onto it;
    #: ``""`` for the chat's own pin. Only the pin route writes it, after its checks.
    by: str = ""

    @property
    def ref(self) -> tuple[str, str]:
        return (self.kind, self.id)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "id": self.id,
            "incarnation": self.incarnation,
            "pinned_at": self.pinned_at,
            "said": list(self.said),
        }
        if self.by:
            out["by"] = self.by
        return out


@dataclass(frozen=True)
class Pins:
    """A chat's pins, oldest first, and the store their ids belong to."""

    store: str = ""
    pins: tuple[Pin, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"store": self.store, "pins": [p.to_json() for p in self.pins]}

    def find(self, kind: str, record_id: str) -> Pin | None:
        return next((p for p in self.pins if p.ref == (kind, record_id)), None)

    def without(self, kind: str, record_id: str) -> Pins:
        return replace(self, pins=tuple(p for p in self.pins if p.ref != (kind, record_id)))

    def with_pin(self, pin: Pin) -> Pins:
        return replace(self, pins=(*self.pins, pin))


def effective_mode(config) -> str:
    """``memory.pinned_memory`` of a loaded *config*, as the runtime applies it.

    The one place that decides the mode: the runtime (:func:`configured_mode`), the
    Settings GET, the change cards, the All Settings body, ``diagnose_settings`` and
    ``kirocrew config get`` all read it here, so none of them shows on while the
    runtime is off.

    A half-read config reads as ``off``: one whose ``config.json`` or
    ``config.local.json`` could not be read as one JSON object (unreadable, not
    UTF-8, invalid JSON or not an object; ``_base_unreadable`` /
    ``_overlay_unreadable``), or whose ``memory`` section this read discarded and
    rebuilt from defaults (``_read_degraded_sections``, e.g. an overlay
    ``"memory": null``). In both the loader filled field defaults over a file that
    may hold a stored ``off``. Any other config gives its stored value, or the
    field default (``enforce``) when the key is unset.
    """
    from kiro_crew.config.memory_sections import pinned_memory_mode_from

    if config._base_unreadable or config._overlay_unreadable:
        return MODE_OFF
    # Per read, not ``degraded_sections``: that one keeps a whole-config marker for
    # the process, which would hold a repaired config off until a restart.
    if "memory" in (config._read_degraded_sections or ()):
        return MODE_OFF
    return pinned_memory_mode_from(getattr(config.memory, "pinned_memory", None))


def configured_mode() -> str:
    """:func:`effective_mode` of the live config; ``off`` when it cannot be read.

    Every follow-up turn asks, so the value comes from ``config.load_memo`` while the
    config files are unchanged. A read that raises reads as ``off``, as a half-read
    config does.
    """
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        return load_memo.memoized("pinned_memory.mode", KiroCrewConfig.load, effective_mode)
    except Exception:
        logger.debug("Could not read memory.pinned_memory; treating it as off", exc_info=True)
        return MODE_OFF


def kind_of_key(key: str) -> str:
    """The kind a semantic row's key makes it: a lesson key is a directive."""
    return "directive" if key.startswith("lesson.") else "fact"


def _pin_from_json(raw: object) -> Pin | None:
    if not isinstance(raw, dict):
        return None
    kind, record_id, token = raw.get("kind"), raw.get("id"), raw.get("incarnation", "")
    if kind not in KINDS or not isinstance(record_id, str) or not record_id:
        return None
    if not isinstance(token, str):
        return None
    pinned_at = raw.get("pinned_at")
    said = raw.get("said")
    by = raw.get("by", "")
    return Pin(
        kind,
        record_id,
        token,
        float(pinned_at) if isinstance(pinned_at, (int, float)) else 0.0,
        tuple(s for s in said if s in _SAID) if isinstance(said, list) else (),
        by if isinstance(by, str) else "",
    )


def pins_from_json(raw: object) -> Pins | None:
    """A stored :data:`FIELD` value, or ``None`` when it is not one this module wrote."""
    if not isinstance(raw, dict) or not isinstance(raw.get("pins"), list):
        return None
    store = raw.get("store", "")
    if not isinstance(store, str):
        return None
    pins = []
    for item in raw["pins"]:
        pin = _pin_from_json(item)
        if pin is None:
            return None
        pins.append(pin)
    return Pins(store, tuple(pins))


class ReadError(Exception):
    """The chat's pins could not be read; nothing may be sent or changed from a guess."""


def _log(log: Any) -> Any:
    if log is not None:
        return log
    from kiro_crew.history import ConversationLog

    return ConversationLog()


def _stored(metadata: Mapping[str, Any]) -> Pins | None:
    """The pins *metadata* holds: empty when it holds none, ``None`` when it is malformed."""
    raw = metadata.get(FIELD)
    return Pins() if raw is None else pins_from_json(raw)


def load(session_key: str, log: Any = None) -> Pins:
    """The chat's pins, read from its transcript's metadata line each time.

    Raises :class:`ReadError` when the line cannot be read or the field is malformed,
    so an unreadable list is never taken for an empty one.
    """
    try:
        metadata, readable = _log(log).get_metadata_status(session_key)
    except Exception as exc:
        logger.warning("pinned memory: metadata unreadable for %s", session_key)
        raise ReadError(session_key) from exc
    pins = _stored(metadata) if readable and isinstance(metadata, dict) else None
    if pins is None:
        raise ReadError(session_key)
    return pins


def can_hold_pins(session_key: str, log: Any = None) -> bool:
    """Whether the chat has a transcript whose metadata line the pin writer can write.

    Asks the writer's own rule (the projection's line replacement), so a legacy
    transcript whose first line is a message, which the writer leaves as it is,
    answers ``False``.
    """
    from kiro_crew.history import TRANSCRIPT_HEADER_MAX_BYTES

    log = _log(log)
    try:
        with open(log._path(session_key), encoding="utf-8", errors="replace") as handle:
            head = handle.readline(TRANSCRIPT_HEADER_MAX_BYTES)
    except FileNotFoundError:
        return False
    return log._metadata_projection._metadata_replacement(session_key, head, {}) is not None


def may_pin(session_key: str) -> bool:
    """Whether pin code may act for *session_key* now, by :func:`chat_binding`'s rule.

    A refusal answers ``False``; an unreadable chat raises, so a caller can ask again.
    """
    try:
        chat_binding(session_key)
    except Refused as exc:
        if exc.reason == "binding_unknown":
            # A read that failed, not a chat that may not pin: ask again later.
            raise
        return False
    return True


def is_told(session_key: str) -> bool:
    """Whether a prompt built for *session_key* now says pinned memory is on.

    Only while the switch is on and the chat may pin. An unreadable chat is not told,
    since the tool refuses it too.
    """
    if configured_mode() == MODE_OFF:
        return False
    try:
        return may_pin(session_key)
    except Exception:
        logger.debug("pinned memory: eligibility unreadable", exc_info=True)
        return False


class HeaderFull(Exception):
    """The metadata line cannot hold these pins; nothing was written."""


def _line_bytes(metadata: Mapping[str, Any], fields: Mapping[str, Any]) -> int:
    """The bytes of the metadata line *metadata* becomes with *fields*, as the writer serializes it."""
    from kiro_crew.history_projection import metadata_record_for_update

    record = metadata_record_for_update(dict(metadata), dict(fields), healing_corrupt_line=False)
    return len(json.dumps(record).encode("utf-8")) + 1


def header_fits(
    metadata: Mapping[str, Any], pins: Pins, extra: Mapping[str, Any] | None = None
) -> bool:
    """Whether the line *metadata* holds stays within :data:`HEADER_MAX_BYTES` with *pins*."""
    return _line_bytes(metadata, {FIELD: pins.to_json(), **(extra or {})}) <= HEADER_MAX_BYTES


def room_for_one_more(metadata: Mapping[str, Any], pins: Pins, kind: str) -> bool:
    """Whether one more pin of *kind* fits the line, before its id is known."""
    # shortcut: the id and life are sized at 256 and 64 characters, past any key a
    # writer mints today; size the real pin if a longer id ever appears.
    probe = Pin(kind, "x" * 256, "x" * 64, time.time())
    return header_fits(metadata, pins.with_pin(probe))


def newest_that_fit_header(metadata: Mapping[str, Any], pins: Pins) -> Pins:
    """*pins* cut to the most recently pinned the line *metadata* holds can keep, in pin order."""
    room = HEADER_MAX_BYTES - _line_bytes(metadata, {FIELD: replace(pins, pins=()).to_json()})
    kept: set[tuple[str, str]] = set()
    for pin in sorted(reversed(pins.pins), key=lambda p: p.pinned_at, reverse=True):
        # Each pin costs its JSON, and every one after the first the ", " before it.
        room -= len(json.dumps(pin.to_json()).encode("utf-8")) + (2 if kept else 0)
        if room < 0:
            break
        kept.add(pin.ref)
    return replace(pins, pins=tuple(p for p in pins.pins if p.ref in kept))


def save(
    session_key: str,
    before: Pins,
    after: Pins,
    log: Any = None,
    *,
    binding: Binding | None = None,
    extra: Mapping[str, Any] | None = None,
    guard: Callable[[Mapping[str, Any]], bool] | None = None,
    check_room: bool = False,
) -> bool:
    """Write *after* when the line still holds *before*; ``True`` once it is on disk.

    A transcript that does not exist (deleted meanwhile) is never recreated, and a
    write another writer beat is refused rather than overwritten. With *binding*,
    the chat's mode is checked again against the line the write holds. *extra* are
    more fields for the same line, written only when *guard* also accepts it. With
    *check_room*, a write that would pass :data:`HEADER_MAX_BYTES` is refused with
    :class:`HeaderFull`, checked against the line the write holds.
    """
    fields = {FIELD: after.to_json(), **(extra or {})}
    full = False

    def _accept(metadata: Mapping[str, Any]) -> bool:
        nonlocal full
        if not (
            _stored(metadata) == before
            and (guard is None or guard(metadata))
            and (binding is None or still_bound(binding, metadata))
        ):
            return False
        full = check_room and _line_bytes(metadata, fields) > HEADER_MAX_BYTES
        return not full

    try:
        saved = bool(
            _log(log).update_metadata_if(
                session_key, fields, _accept, require_existing=True, require_write=True
            )
        )
    except Exception:
        logger.warning("pinned memory: could not write the pins of %s", session_key, exc_info=True)
        return False
    if full:
        raise HeaderFull(session_key)
    return saved


# ── Records ──


@dataclass(frozen=True)
class Record:
    """What a pinned id names in its store right now."""

    live: bool
    #: The token of the record's current life (``""`` before tokens were kept).
    incarnation: str = ""
    #: The text a block sends: redacted and with look-alike frames neutralized.
    text: str = ""
    expired: bool = False
    #: The lesson key that replaced a superseded lesson, else ``""``.
    successor: str = ""


def _vectors_for(store: str) -> Any:
    """The vector tier of *store* (``""`` for Global) when it is open, else ``None``."""
    from kiro_crew.context import ContextBuilder

    return ContextBuilder.get_memory_for(memory_store=store or None).vector_store


def _successor(vectors: Any, key: str) -> str:
    """The key that superseded the lesson *key*, from its supersede event, else ``""``."""
    row = vectors._fetch_one_locked(
        "SELECT new_value FROM memory_events WHERE memory_key = ? AND event_type = 'delete' "
        "ORDER BY id DESC LIMIT 1",
        (key,),
    )
    try:
        value = json.loads(row[0]) if row is not None and row[0] else None
    except (TypeError, ValueError):
        return ""
    winner = value.get("superseded_by") if isinstance(value, dict) else None
    return winner if isinstance(winner, str) and winner.startswith("lesson.") else ""


def _value_text(kind: str, key: str, value_json: object) -> str:
    """A semantic row as prose: a lesson's rule with its NOT clause and scope, a fact's key and value."""
    from kiro_crew.vector_memory_runtime.lessons import _lesson_display_text, _lesson_scope

    try:
        decoded = json.loads(value_json) if isinstance(value_json, str) else value_json
    except (TypeError, ValueError, RecursionError):
        decoded = value_json
    if kind == "directive":
        text = _lesson_display_text(decoded)
        scope = _lesson_scope(decoded)
        return f"{text} (scope: {scope})" if text and scope else text
    shown = decoded if isinstance(decoded, str) else json.dumps(decoded, ensure_ascii=False)
    return f"{key}: {shown}"


def _scrubbed(text: str) -> str:
    """*text* redacted and neutralized as recalled memory is, on one line."""
    from kiro_crew.context import _neutralize_structural_markers
    from kiro_crew.context_assembly.markers import (
        neutralize_memory_frame,
        neutralize_pinned_memory_frame,
    )
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    redacted = _redact_memory_field(text)
    cleaned = neutralize_pinned_memory_frame(
        neutralize_memory_frame(_neutralize_structural_markers(redacted))
    )
    return " ".join(cleaned.split())


def _row_sql(kind: str, record_id: str) -> str:
    """The SELECT that reads *kind*/*record_id*'s row, ``""`` for an id of another kind."""
    if kind == "episode":
        return "SELECT id, text, is_deleted FROM episodic_memories WHERE id = ?"
    if kind_of_key(record_id) == kind:
        return "SELECT key, value_json, is_deleted FROM semantic_memory WHERE key = ?"
    return ""


def read_record(vectors: Any, kind: str, record_id: str) -> Record:
    """The record *kind*/*record_id* names in *vectors*, read by id; raises on a failed read."""
    from kiro_crew.memory_record_metadata import (
        eligible,
        get_record_metadata,
        incarnation_of,
        record_id_for,
    )

    sql = _row_sql(kind, record_id)
    if not sql:
        return Record(live=False)
    meta_id = record_id_for(kind, record_id)
    # One lock and one connection for the row, its metadata and its life id, so a
    # delete and re-create of the same key cannot land between them.
    with vectors._db_lock:
        row = vectors.db.execute(sql, (record_id,)).fetchone()
        meta = get_record_metadata(vectors.db, meta_id)
        token = incarnation_of(vectors.db, meta_id)
    status = meta.get("status") or "active"
    if row is not None and row[2] and status != "expired":
        # Tombstoned. A record retired as expired keeps its row and is still sent.
        row = None
    if row is None:
        successor = ""
        if kind == "directive" and status == "superseded":
            successor = _successor(vectors, record_id)
        return Record(live=False, incarnation=token, successor=successor)
    if status not in ("active", "expired"):
        return Record(live=False, incarnation=token)
    # Expired: the status says so, or the validity window has closed.
    expired = status == "expired" or not eligible({**meta, "status": "active", "valid_from": ""})
    return Record(
        live=True, incarnation=token, text=entry_text(kind, record_id, row[1]), expired=expired
    )


def life_for_pin(vectors: Any, kind: str, record_id: str) -> str:
    """The life id a pin of this record takes, minting one for a record that has none.

    Called only after a read found the record live with no life id. ``""`` when the
    store keeps no life ids at all (such a store cannot pin), and when the record is
    gone or already has a life id: a write gave it one since that read, so the record
    may be a new one under the same key, and the caller must not pin it unread.
    """
    from kiro_crew.memory_record_metadata import (
        assign_life,
        get_record_metadata,
        has_incarnation_table,
        incarnation_of,
        record_id_for,
    )

    sql = _row_sql(kind, record_id)
    meta_id = record_id_for(kind, record_id)
    with vectors._db_lock:
        if not sql or not has_incarnation_table(vectors.db):
            return ""
        row = vectors.db.execute(sql, (record_id,)).fetchone()
        # A tombstoned row is gone unless it was retired as expired (read_record).
        status = get_record_metadata(vectors.db, meta_id).get("status") or "active"
        gone = row is None or (row[2] and status != "expired")
        if gone or incarnation_of(vectors.db, meta_id):
            return ""
        token = assign_life(vectors.db, meta_id)
        vectors.db.commit()
    return token


def row_text(kind: str, record_id: str, sent: str) -> str:
    """What a chat row shows of a memory whose sent text is *sent*.

    The agent gets a fact as ``key: value``; a person reads the value alone, as the
    Memory page shows it.
    """
    prefix = f"{record_id}: "
    return sent[len(prefix) :] if kind == "fact" and sent.startswith(prefix) else sent


def entry_text(kind: str, record_id: str, stored: object) -> str:
    """The text a block sends for a record of *kind* whose stored value is *stored*.

    *stored* is an episode's text or a semantic row's ``value_json``. The pin route
    renders a memory it is about to save the same way, to check its size first.
    """
    raw = stored if kind == "episode" else _value_text(kind, record_id, stored)
    return _scrubbed(str(raw or ""))


# ── Notices ──

#: Gives one notice row in a chat: ``(session_key, text, meta) -> given``. The
#: dashboard registers one that appends through the chat's live window; without one,
#: or when it gives nothing, the row is appended to the transcript.
NoticeSink = Callable[[str, str, dict[str, Any]], bool]
_notice_sink: NoticeSink | None = None  # process-cache-ok: reset per test by _reset_pinned_memory


def set_notice_sink(sink: NoticeSink | None) -> None:
    """Register the dashboard's notice writer; ``None`` unregisters."""
    global _notice_sink
    _notice_sink = sink


def row_meta(
    session_key: str, reason: str, *, text: str = "", pin: Pin | None = None
) -> dict[str, Any]:
    """The meta of one pinned-memory row: its kind and reason, and its ``pinned`` card.

    *reason* is ``pinned``, ``unpinned`` or a ``SAID_*`` reason; *text* is the memory's
    first characters for a pin or an unpin. The row's own text is the English line
    shown wherever a card is not drawn.
    """
    from kiro_crew.dashboard.chat_cards import pinned_memory_card

    meta: dict[str, Any] = {
        "kind": NOTICE_KIND,
        "reason": reason,
        "card": pinned_memory_card(session_key.removeprefix("dashboard:"), reason, text),
    }
    if pin is not None:
        meta["memory"] = {"kind": pin.kind, "id": pin.id}
    return meta


#: Characters of a memory a notice row names.
_NOTICE_QUOTE: Final = 80


def _say(session_key: str, reason: str, pin: Pin, log: Any, *, memory: str = "") -> None:
    """Give the notice for *reason* in the chat; *memory* is the text it names. Never raises."""
    short = memory if len(memory) <= _NOTICE_QUOTE else memory[: _NOTICE_QUOTE - 1] + "…"
    _give(session_key, _NOTICES[reason].format(text=short), reason, log, pin=pin, memory=short)


def _give(
    session_key: str,
    text: str,
    reason: str,
    log: Any,
    *,
    pin: Pin | None = None,
    memory: str = "",
) -> None:
    """Append one notice row, through the dashboard's sink when it takes it."""
    try:
        meta = row_meta(session_key, reason, text=memory, pin=pin)
        sink = _notice_sink
        if sink is not None and sink(session_key, text, meta):
            return
        _log(log).append(session_key, ROW_ROLE, text, cls=ROW_CLASS, extra_meta=meta)
    except Exception:
        logger.warning("pinned memory: notice for %s not given", session_key, exc_info=True)


# ── Sends ──


@dataclass
class _Settled:
    """A send's outcome: the list to write back, what to say, and what to send."""

    after: Pins
    said: list[tuple[str, Pin]] = field(default_factory=list)
    entries: list[tuple[Pin, Record]] = field(default_factory=list)
    #: The pins too many to fit the block, in pin order: named to the agent only.
    left_out: list[tuple[Pin, Record]] = field(default_factory=list)
    #: By each read pin's ref, the ref of the pin its rule is kept under after this send:
    #: its own, the lesson it moved to, or the pin already holding its replacement.
    kept_under: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)


def _with_said(pin: Pin, reason: str, on: bool) -> Pin:
    said = [s for s in pin.said if s != reason] + ([reason] if on else [])
    return replace(pin, said=tuple(said))


def _settle(pins: Pins, vectors: Any, *, now: float, kinds: frozenset[str]) -> _Settled:
    """Resolve each pin of *kinds* against *vectors* and decide what changes.

    A pin of a kind this send withholds is kept as it is, unread. Raises on a failed
    read.
    """
    out = _Settled(after=replace(pins, pins=()))
    taken = {p.ref for p in pins.pins}
    handed: dict[tuple[str, str], str] = {}
    for pin in pins.pins:
        if pin.kind not in kinds:
            out.after = out.after.with_pin(pin)
            continue
        record = read_record(vectors, pin.kind, pin.id)
        # An empty id never matches: it cannot tell two lives of one key apart.
        same_life = bool(pin.incarnation) and record.incarnation == pin.incarnation
        if record.live and same_life:
            kept = _with_said(pin, SAID_EXPIRED, record.expired)
            if SAID_EXPIRED in kept.said and SAID_EXPIRED not in pin.said:
                out.said.append((SAID_EXPIRED, kept))
            out.after = out.after.with_pin(kept)
            out.entries.append((kept, record))
            out.kept_under[pin.ref] = kept.ref
            continue
        live = (
            _live_successor(vectors, record.successor, pin.id)
            if record.successor and same_life and "directive" in kinds
            else None
        )
        if live is not None and ("directive", live[0]) not in taken:
            # A lesson rewritten as a new one, perhaps more than once: followed to the
            # live lesson that replaced it, and said once.
            key, successor = live
            life = successor.incarnation or life_for_pin(vectors, "directive", key)
            if not life:
                out.after = out.after.with_pin(pin)
                continue
            # The starter's mark moves with the rule, so a corrected rule does not
            # quietly become one the worker may drop.
            moved = Pin("directive", key, life, now, by=pin.by)
            taken.add(moved.ref)
            out.after = out.after.with_pin(moved)
            out.said.append((SAID_REPLACED, moved))
            out.entries.append((moved, successor))
            out.kept_under[pin.ref] = moved.ref
            continue
        if live is not None:
            out.kept_under[pin.ref] = ("directive", live[0])
        if live is not None and pin.by:
            # The lesson that replaced it is pinned already: that pin takes the mark.
            handed[("directive", live[0])] = pin.by
        if live is not None and any(
            p.ref == ("directive", live[0])
            and bool(p.incarnation)
            and p.incarnation == live[1].incarnation
            for p in pins.pins
        ):
            # The lesson that replaced it is pinned already, in its current life (a
            # person taught the correction here, which pinned it): the old pin goes,
            # and nothing is said, since the rule the person sees is still pinned.
            continue
        out.said.append((SAID_DELETED, pin))
    if handed:
        _hand_over(out, handed)
    return _fit(out)


def _hand_over(out: _Settled, handed: dict[tuple[str, str], str]) -> None:
    """Give each pin in *handed* the starter mark of the pin that was dropped for it."""

    def _marked(pin: Pin) -> Pin:
        by = handed.get(pin.ref, "")
        return replace(pin, by=by) if by and not pin.by else pin

    out.after = replace(out.after, pins=tuple(_marked(p) for p in out.after.pins))
    out.entries = [(_marked(p), r) for p, r in out.entries]


def _fit(out: _Settled) -> _Settled:
    """Keep the most recently pinned entries that fit :data:`HARD_CHARS`, sent in pin order.

    The rest go to ``left_out``, in pin order, for the block's last line. The same pins
    and texts always give the same split, so every compaction sends the same block.
    """
    chars, kept = 0, set()
    # A starter's pins first, since the worker cannot unpin them; then newest pinned
    # first; of two pinned at the same time, the later in the list.
    order = sorted(
        reversed(out.entries), key=lambda e: (bool(e[0].by), e[0].pinned_at), reverse=True
    )
    for pin, record in order:
        if chars + len(record.text) <= HARD_CHARS:
            chars += len(record.text)
            kept.add(pin.ref)
    out.left_out = [e for e in out.entries if e[0].ref not in kept]
    out.entries = [e for e in out.entries if e[0].ref in kept]
    return out


def measure(pins: Pins, vectors: Any) -> tuple[int, list[Pin]]:
    """Characters the next send of *pins* takes, and the pins its size guard leaves out.

    Reads the records as the send does (:func:`_settle`, which writes nothing): a
    replaced lesson is followed to the live one and a record of another life is not
    counted. The left-out pins are the chat's own, in pin order, as the block's last
    line names them: a starter's pin is not the chat's to unpin.
    """
    settled = _settle(pins, vectors, now=time.time(), kinds=frozenset(KINDS))
    chars = sum(len(r.text) for _, r in (*settled.entries, *settled.left_out))
    return chars, [pin for pin, _ in settled.left_out if not pin.by]


def preview(pins: Pins, vectors: Any) -> tuple[int, dict[tuple[str, str], Record]]:
    """The next send of *pins*, read as the send does (:func:`_settle`), for the list.

    Answers the characters the block takes, as :func:`measure` counts them, and, by each
    stored pin's ref, the record its rule is sent as: its own, or a replaced lesson's
    live successor, whether the send moves the pin there or the chat already pins it.
    A pin the size guard leaves out keeps its record. A pin whose rule the send drops
    has none, nor does one it keeps unsent (a replacement it could not give a life id).
    """
    settled = _settle(pins, vectors, now=time.time(), kinds=frozenset(KINDS))
    sent = {pin.ref: record for pin, record in (*settled.entries, *settled.left_out)}
    chars = sum(len(r.text) for _, r in (*settled.entries, *settled.left_out))
    return chars, {ref: sent[under] for ref, under in settled.kept_under.items() if under in sent}


def _live_successor(vectors: Any, key: str, start: str) -> tuple[str, Record] | None:
    """The live lesson the recorded replacements from *start* end on, through *key*.

    ``None`` when a lesson on the way has no recorded successor or the chain loops.
    """
    seen = {start}
    while key and key not in seen:
        seen.add(key)
        record = read_record(vectors, "directive", key)
        if record.live:
            return key, record
        key = record.successor
    return None


def render(
    entries: list[tuple[Pin, Record]], left_out: list[tuple[Pin, Record]] | None = None
) -> str:
    """The pinned memories as one block, ``""`` when there are none.

    *entries* already fit the block (:func:`_fit`); *left_out* are the pins that did
    not, named on the block's last line.
    """
    if not entries and not left_out:
        return ""
    lines = [f"- [{_label(pin)}] {record.text}\n" for pin, record in entries]
    # The line asks the agent to unpin, so it names only pins the chat may unpin; the
    # starter hears of its own left-out pins in its pin answer.
    own_left_out = [e for e in left_out or () if not e[0].by]
    if own_left_out:
        lines.append(_left_out_line(own_left_out))
    if not lines:
        return ""
    from_starter = any(pin.by for pin, _ in (*entries, *(left_out or ())))
    intro = _BLOCK_INTRO_WITH_STARTER if from_starter else _BLOCK_INTRO
    return PINNED_MEMORY_PREFIX + "\n" + intro + "".join(lines) + PINNED_MEMORY_END + "\n"


def _label(pin: Pin) -> str:
    """A pin's ``<kind> <id>``, tagged when the chat's starter pinned it."""
    return f"{pin.kind} {pin.id}{_STARTER_TAG if pin.by else ''}"


def starter_pins_fit(pins: Pins, vectors: Any, by: str) -> bool:
    """Whether every pin *by* made in *pins* fits the block, as the next send settles it.

    The list is not written back and no notice is given.
    """
    left_out = _settle(pins, vectors, now=time.time(), kinds=frozenset(KINDS)).left_out
    return not any(pin.by == by for pin, _ in left_out)


def _left_out_line(left_out: list[tuple[Pin, Record]]) -> str:
    """The agent's line naming *left_out* by kind, id and first words; a fact by its value."""
    names = [
        f"[{pin.kind} {pin.id}] “{_quote(row_text(pin.kind, pin.id, record.text))}”"
        for pin, record in left_out[:_LEFT_OUT_NAMED]
    ]
    rest = len(left_out) - len(names)
    if rest:
        names.append(f"and {rest} more")
    return _LEFT_OUT_LINE.format(names=", ".join(names))


def _quote(text: str) -> str:
    return text if len(text) <= _LEFT_OUT_QUOTE else text[: _LEFT_OUT_QUOTE - 1] + "…"


class Refused(Exception):
    """Pin code may not act for this chat; ``reason`` names why, for the tool to say."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Binding:
    """A chat pin code may act for: its store (``""`` for Global) and its mode."""

    session_key: str
    store: str
    mode: str
    log: Any = field(compare=False, repr=False, default=None)


#: Facts only the dashboard knows about a chat it holds: ``(mode or None, connected
#: to a channel)``. Registered by the dashboard; without one, the transcript says.
LiveSource = Callable[[str], "tuple[str | None, bool]"]
_live_source: LiveSource | None = None  # process-cache-ok: reset per test by _reset_pinned_memory


def set_live_source(source: LiveSource | None) -> None:
    """Register the dashboard's reader of a live chat's mode and channel link."""
    global _live_source
    _live_source = source


def _supported_key(session_key: str) -> bool:
    """Whether *session_key* names a dashboard chat: ordinary, a bot's, or a bot's work chat."""
    from kiro_crew.members import is_member_app_turn_key

    return (
        session_key.startswith("dashboard:")
        and session_key != "dashboard:ui"
        and not is_member_app_turn_key(session_key)
    )


def _channel_key(session_key: str) -> bool:
    """Whether *session_key* is a messaging channel's own session (a Slack thread and the like)."""
    from kiro_crew.messaging.link import is_channel_session_key
    from kiro_crew.validation import SLACK_THREAD_TS_RE

    return is_channel_session_key(session_key) or bool(SLACK_THREAD_TS_RE.fullmatch(session_key))


def _mode_and_link(session_key: str, metadata: Mapping[str, Any], execution: Any) -> str:
    """The chat's strictest mode now; raises :class:`Refused` for a channel chat or a
    mode that cannot be told."""
    if metadata.get("linked_session_key") or metadata.get("channel_origin"):
        raise Refused("channel_chat")
    modes = [str(metadata.get("memory_mode") or "persistent")]
    if execution is not None:
        modes.append(str(execution.memory_mode))
    source = _live_source
    if source is not None:
        live_mode, linked = source(session_key)
        if linked:
            raise Refused("channel_chat")
        if live_mode is not None:
            modes.append(str(live_mode))
    from kiro_crew.execution_context import stricter_memory_mode

    try:
        mode = stricter_memory_mode(*modes)
    except ValueError as exc:
        raise Refused("restricted_session") from exc
    if mode == "temporary":
        raise Refused("restricted_session")
    return mode


def chat_binding(session_key: str, log: Any = None) -> Binding:
    """The store and mode of *session_key*, or :class:`Refused` with the reason.

    The only way pin code learns a chat's store. The store is the one the chat's
    execution record names; with no record, a chat whose transcript names no store is
    an ordinary Global chat, and one whose transcript names a store is refused, since
    that store cannot be verified. An unreadable record is refused, never Global.
    """
    from kiro_crew import execution_context
    from kiro_crew.memory_provider.chokepoints import session_route

    if not _supported_key(session_key):
        raise Refused("channel_chat" if _channel_key(session_key) else "unsupported_chat")
    log = _log(log)
    if not can_hold_pins(session_key, log):
        raise Refused("no_transcript")
    try:
        metadata, readable = log.get_metadata_status(session_key)
    except Exception as exc:
        raise Refused("binding_unknown") from exc
    if not readable or not isinstance(metadata, dict):
        raise Refused("binding_unknown")
    try:
        # From the line just read: the transcript is not opened again, and the line and
        # the record it carries describe one moment.
        execution = execution_context.read_session_execution_from(session_key, metadata)
    except Exception as exc:
        raise Refused("binding_unknown") from exc
    recorded = metadata.get("memory_store", "")
    if not isinstance(recorded, str):
        raise Refused("binding_unknown")
    recorded = "" if recorded == "default" else recorded
    store = execution.store.legacy_name if execution is not None else ""
    if recorded and recorded != store:
        raise Refused("binding_unknown")
    mode = _mode_and_link(session_key, metadata, execution)
    if session_route(store, session_key).replaces:
        raise Refused("provider_memory")
    return Binding(session_key, store, mode, log)


def still_bound(binding: Binding, metadata: Mapping[str, Any] | None = None) -> bool:
    """Whether *binding* still holds right now: same store, and no stricter mode.

    Called right before each write and each send. *metadata* is the line a
    compare-and-set already holds, so it is not read again under that lock.
    """
    from kiro_crew import execution_context

    try:
        if metadata is None:
            line, readable = _log(binding.log).get_metadata_status(binding.session_key)
            if not readable or not isinstance(line, dict):
                return False
            metadata = line
        execution = execution_context.read_session_execution(binding.session_key)
        store = execution.store.legacy_name if execution is not None else ""
        mode = _mode_and_link(binding.session_key, metadata, execution)
    except Exception:
        return False
    return store == binding.store and (mode == binding.mode or mode == "persistent")


def send_block(session_key: str, log: Any = None, kinds: frozenset[str] = frozenset(KINDS)) -> str:
    """The chat's pinned memories of *kinds* as they read now, settling any that changed.

    Pins whose memory is gone are dropped and a replaced lesson is followed, each
    said once in the chat. A failed read of the list or the store sends nothing and
    changes nothing, and so does a chat whose memory another provider serves.
    """
    return _send(session_key, log, kinds)[0]


def _send(session_key: str, log: Any, kinds: frozenset[str]) -> tuple[str, frozenset[str]]:
    """:func:`send_block`'s text and the keys of the lessons it carries whole."""
    log = _log(log)
    try:
        binding = chat_binding(session_key, log)
        pins = load(session_key, log)
        if not pins.pins or not kinds:
            return "", frozenset()
        if pins.store != binding.store:
            # Pins taken while the chat read another store name none of this one's.
            return "", frozenset()
        vectors = _vectors_for(binding.store)
        if vectors is None:
            return "", frozenset()
        settled = _settle(pins, vectors, now=time.time(), kinds=kinds)
    except Refused:
        return "", frozenset()
    except Exception:
        logger.warning("pinned memory: not sent for %s", session_key, exc_info=True)
        return "", frozenset()
    if settled.after != pins and save(session_key, pins, settled.after, log, binding=binding):
        # An expired memory is still sent, so its row names it.
        texts = {
            p.ref: row_text(p.kind, p.id, r.text) for p, r in (*settled.entries, *settled.left_out)
        }
        for reason, pin in settled.said:
            if still_bound(binding):
                memory = texts.get(pin.ref, "") if reason == SAID_EXPIRED else ""
                _say(session_key, reason, pin, log, memory=memory)
    # The mode is checked once more right before the block leaves.
    if not still_bound(binding):
        return "", frozenset()
    # Only what is sent whole: a pin left out by the size guard stays in the ranked block.
    sent = frozenset(pin.id for pin, _ in settled.entries if pin.kind in LESSON_KINDS)
    if sent:
        _stamp_sent(binding.store)
    if kinds == frozenset(KINDS):
        # A send of fewer kinds measures less than the block holds.
        _measured(session_key, settled)
    return render(settled.entries, settled.left_out), sent


def _stamp_sent(store: str) -> None:
    """Stamp *store* for Dreaming after a send carried a lesson whole; never raises.

    The compaction prompt leaves a lesson sent whole out of the ranked block its
    receipt names, and a mid-turn send has no receipt, so the store is stamped
    (``injection_receipts.stamp_unreceipted``) and ``retire_unused`` holds its
    lessons rather than read a pinned one as unused. A mid-turn send stamps before
    the steer is tried, so a steer that does not land still holds the store.

    shortcut: the stamp holds every experience of the store for 30 days, as a
    non-auto recall's does; naming the sent keys on the compaction receipt would
    hold only those, once ``retire_unused`` needs to tell them apart.
    """
    try:
        from kiro_crew import injection_receipts

        injection_receipts.stamp_unreceipted(store or None)
    except Exception:  # noqa: BLE001 -- an observation must never fail the send
        logger.debug("pinned memory: send not stamped", exc_info=True)


def _measured(session_key: str, settled: _Settled) -> None:
    """Tell the upkeep reminder how big this send's pins are and which it left out."""
    try:
        from kiro_crew import pinned_memory_upkeep

        chars = sum(len(r.text) for _, r in (*settled.entries, *settled.left_out))
        # Only the chat's own pins: it cannot unpin what its starter pinned (render).
        left_out = [f"{pin.kind} {pin.id}" for pin, _ in settled.left_out if not pin.by]
        pinned_memory_upkeep.measured(session_key, chars, left_out, HARD_CHARS)
    except Exception:
        logger.debug("pinned memory: block not measured for %s", session_key, exc_info=True)


# ── Per-process memory ──


@dataclass
class _Session:
    #: The pin kinds the newest prompt build of this session could carry, for the
    #: mid-turn send.
    kinds: frozenset[str] = frozenset()


_lock = threading.Lock()
_sessions: OrderedDict[str, _Session] = OrderedDict()


def _session(session_key: str) -> _Session:
    """The process's record for *session_key*; the caller holds ``_lock``."""
    record = _sessions.get(session_key)
    if record is None:
        record = _sessions[session_key] = _Session()
        while len(_sessions) > _SESSIONS_KEPT:
            _sessions.popitem(last=False)
    else:
        _sessions.move_to_end(session_key)
    return record


def reset_for_tests() -> None:
    global _notice_sink, _live_source
    with _lock:
        _sessions.clear()
    _notice_sink = None
    _live_source = None


def remember_render(session_key: str, kinds: frozenset[str]) -> None:
    """Keep which pin kinds this session's prompt build could carry, for the mid-turn send."""
    with _lock:
        _session(session_key).kinds = frozenset(kinds)


def compaction_block(session_key: str, kinds: frozenset[str] = frozenset(KINDS)) -> str:
    """The pinned memories of *kinds*, for the first prompt after a compaction or rebuild.

    *kinds* are the kinds the prompt build's context groups admit.
    """
    return compaction_send(session_key, kinds)[0]


def compaction_send(
    session_key: str, kinds: frozenset[str] = frozenset(KINDS)
) -> tuple[str, frozenset[str]]:
    """:func:`compaction_block`'s text and the keys of the lessons it sends whole.

    The caller leaves those lessons out of the ranked lessons block of the same prompt.
    """
    remember_render(session_key, kinds)
    if configured_mode() == MODE_OFF:
        return "", frozenset()
    return _send(session_key, None, kinds)


def midturn_text(session_key: str) -> str:
    """The block for a steer right after a mid-turn compaction, ``""`` when none.

    Carries only the kinds the turn's own prompt build could carry, so a session the
    build gave no lessons or memory to gets none of that kind here.
    """
    with _lock:
        kinds = _session(session_key).kinds
    if not kinds or configured_mode() == MODE_OFF:
        return ""
    return send_block(session_key, kinds=kinds)

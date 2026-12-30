"""Keep a consolidation pass from putting an old value back over a newer stored fact.

A pass reads one chat, often hours after its words were said. Another chat may have
corrected the fact in between, so a pass may change or remove a stored fact only on words
said after that fact was. Three steps, all for the V1 store (a member store keeps every
inferred change as a proposal its owner reviews):

* the prompt asks each semantic item for ``said``, a quote of the words it relies on
  (:data:`SAID_RULE`);
* :func:`stamp_said` looks the quote up in the messages the model read and replaces it
  with the times of those words, so the model never supplies a time itself;
* :func:`newer_fact_kept` compares those times with the stored fact's.

The age of a stored fact is the time of its words, not of the pass that wrote it: a pass
over the newer chat may run first. A deliberate save (:data:`_SAVED_ON_PURPOSE`) happens
when the words are said, so its ``updated_at`` is that time. A pass records the time of
its words in the record's ``source_ref`` (:func:`said_metadata`). Every other row, one an
earlier version's pass wrote included, has no known age and is written as before.

The guard refuses only what it can show to be older. Where it cannot tell, the write goes
on to the store's own rules, so it never turns down a correction made in the same chat.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from kiro_crew.history_consolidation import HistoryConsolidator, _RunCommitState
    from kiro_crew.vector_memory import VectorMemoryStore

#: What the prompt says after the item's fields.
SAID_RULE: Final = (
    '"delete": false, "said": "<quote>"}. '
    '"said" is REQUIRED: an exact quote, at most 200 characters, copied from the NEWEST '
    "user message of the conversation below that states this fact or asks for its removal; "
    "quote the assistant only when no user message does. "
    "The stored memory may hold what the user said later in another chat, so a stored "
    "fact saved after the quoted words is kept: never restate this conversation's older "
    "value for it under any key. "
    'Whether a stored fact changes is decided after your answer, so "history_entry", '
    '"episodic" and "lessons" tell what was said in this conversation, never that a '
    "stored value was replaced or removed. "
)

#: Set by the person: only the person's own later words may change or remove it.
_SET_BY_THE_PERSON: Final = frozenset({"user_explicit", "owner"})
_SAVED_ON_PURPOSE: Final = _SET_BY_THE_PERSON | {"agent_learn_add"}

#: A shorter quote ("ok", "443") counts only as a whole word: "44" is not in "443".
_MIN_QUOTE_CHARS: Final = 4
#: A letter or digit that joins a word. Thai, Lao, Chinese, Japanese and Korean letters do not:
#: these write a value next to other words without a space.
_JOINS: Final = (
    r"(?:\d|[^\W\u0e00-\u0eff\u1100-\u11ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])"
)
#: How long after the words a save may still be the answer to them. A save does not name its
#: chat, and a turn can run for hours while the person corrects the fact in another one.
_ANSWERED_WITHIN: Final = timedelta(minutes=2)
_SAID_MARK: Final = "#said:"


class Kept(NamedTuple):
    """What the pass does with an item: ``stands`` when the stored fact is left as it is.

    ``refused`` says a different value was turned down (an item that restates the stored
    value is not a refusal). ``revision`` is the live row's when the item may be written,
    and ``dated`` is false when the write must not give the value a date.
    """

    stands: bool
    refused: bool = False
    revision: int | None = None
    dated: bool = True


#: How a model retypes a quote: one apostrophe, one hyphen, no Markdown emphasis or code marks.
_RETYPED: Final = str.maketrans(
    dict.fromkeys('\u2018\u2019\u201b\u201c\u201d\u201e\u201f"', "'")
    | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")
    | dict.fromkeys("*_`", "")
)


def _folded(text: object) -> str:
    """*text* as both sides of a quote comparison read it."""
    from kiro_crew.memory_tier_policy import _normalized

    return _normalized(str(text or "").translate(_RETYPED))


def _said_at(message: dict) -> str:
    """When *message* was sent, in UTC, or ``""``. A time without an offset is local time."""
    from kiro_crew.history_schema import transcript_sort_key

    unreadable, epoch = transcript_sort_key(message.get("ts") or "")
    if unreadable:
        return ""
    try:
        at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=epoch)
    except OverflowError:  # an offset can move a time at the edge of the calendar past it
        return ""
    return at.isoformat(timespec="microseconds")


def _persons_words(message: dict) -> str:
    """The part of *message* a person wrote, or ``""``, by the marks its writer left on the row.

    Every path that writes a page's, an app's, a cron run's or the gateway's text marks it. A
    row without such a mark counts as a person's: the message channels, an edited message and
    an API request write a person's row with no mark at all. An API request sent with earlier
    messages names the person's own part of it.
    """
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
    from kiro_crew.dashboard.chat_regenerate import PERSON_REQUEST_META_KEY
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        CARRIED_USER_SEGMENT_META_KEY,
        TEXT_INJECTED_META_KEY,
    )
    from kiro_crew.dashboard.session_deliver import WAKE_META_KEY
    from kiro_crew.history_schema import HUMAN_TURN_META_KEY
    from kiro_crew.shared_crew.attribution import message_author
    from kiro_crew.shared_crew.contracts import PrincipalKind
    from kiro_crew.transcript_person_rows import is_person_sent_row

    if not is_person_sent_row(message):
        return ""
    meta = message.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if meta.get(CARD_ORIGIN_META_KEY) is True or meta.get(WAKE_META_KEY) or meta.get("relay"):
        return ""
    if meta.get(TEXT_INJECTED_META_KEY) is True:
        if meta.get(PERSON_REQUEST_META_KEY) is not True:  # an agent's request has no such mark
            return ""
        return str(meta.get(CARRIED_USER_SEGMENT_META_KEY) or "")
    if meta.get(HUMAN_TURN_META_KEY) is not True and (
        meta.get(TURN_ACTOR_META_KEY, "") not in ("", "user")
        or message_author(meta).kind in (PrincipalKind.SYSTEM, PrincipalKind.MACHINE)
    ):
        return ""
    return str(message.get("content") or "")


class _Row(NamedTuple):
    #: When it was sent, and until when a save may be the answer to it (:func:`_answered_by`).
    at: str
    until: str
    role: str
    text: str
    persons: str


def _answered_by(at: str, turn_end: str) -> str:
    """The end of the turn a message of *at* belongs to, at most :data:`_ANSWERED_WITHIN` later."""
    try:
        latest = datetime.fromisoformat(at) + _ANSWERED_WITHIN
    except (ValueError, OverflowError):
        return at
    return min(turn_end, latest.isoformat(timespec="microseconds"))


def _read(messages: list[dict]) -> list[_Row]:
    from kiro_crew.image_refs import strip_image_refs
    from kiro_crew.memory_origin_gate import classify_turn

    rows: list[_Row] = []
    turn_end = ""
    for message in reversed(messages):
        at = _said_at(message)
        turn_end = max(turn_end, at)
        # The prompt shows a message without the names of its pictures.
        text, persons = (
            _folded(strip_image_refs(part))
            for part in (str(message.get("content") or ""), _persons_words(message))
        )
        role = str(message.get("role") or "")
        rows.append(_Row(at, _answered_by(at, turn_end), role, text, persons))
        if classify_turn(message) is not None:  # an input opens a turn
            turn_end = ""
    return rows[::-1]


def _holds(text: str, wanted: str) -> bool:
    if len(wanted) >= _MIN_QUOTE_CHARS:
        return wanted in text
    return re.search(rf"(?<!{_JOINS}){re.escape(wanted)}(?!{_JOINS})", text) is not None


def _times(rows: list[_Row], wanted: str) -> dict[str, object] | None:
    """The times the quote *wanted* stands for (:func:`stamp_said`), ``None`` when unknown."""
    found = [i for i, row in enumerate(rows) if wanted and _holds(row.text, wanted)]
    if found:
        newest = rows[found[-1]]
        spoken = [rows[i] for i in found if _holds(rows[i].persons, wanted)]
        if newest.role == "assistant":
            # It may answer "yes" or "the other one", so the person's message before it counts.
            persons = [row for row in rows[: found[-1]] if row.persons]
        else:
            persons = spoken
        # A repetition by anyone else does not make the value newer.
        since = (spoken[-1] if spoken else rows[found[0]]).at
        if not newest.at or not since or (persons and not persons[-1].at):
            return None
        person_at = persons[-1].until if persons else ""
        return {
            "at": newest.until,
            "person_at": person_at,
            "since": since,
            "spoken": bool(spoken),
        }
    if not rows or not all(row.at for row in rows):
        return None
    oldest = min(row.at for row in rows)
    if not wanted:
        return {"since": oldest}
    return {
        "at": max(row.until for row in rows),
        "person_at": max((row.until for row in rows if row.persons), default=""),
        "since": oldest,
    }


def stamp_said(result: dict, messages: list[dict]) -> dict:
    """*result* with each semantic item's ``said`` quote replaced by the times it stands for.

    *messages* are the rows the model read, no others, oldest first. ``said`` becomes
    ``since``, the time the written value is dated with, and, for an item that gave a quote,
    ``at`` and ``person_at``: the newest message holding the quote, and the newest of a
    person that does (``""`` for none). ``since`` is the newest message of a person holding
    the quote (``spoken``), or else the oldest holding it: the assistant or a job that
    repeats an old value does not make it newer. When the newest is the assistant's, the person's is
    the last one before it. Both are the end of that message's turn, at most two minutes
    later: a fact the agent saved in answer to the words is not newer than they are.

    Where the time of the words is unknown the item is compared as leniently as possible: a
    quote no message holds counts as the newest message and is dated as the oldest, an item
    without a quote is dated as the oldest and compared with nothing, and a message with an
    unreadable time dates nothing.
    """
    items = result.get("semantic") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return result
    rows = _read(messages)

    def stamp(item: object) -> object:
        if not isinstance(item, dict):
            return item
        quote = item.get("said")
        item = {name: value for name, value in item.items() if name != "said"}
        said = _times(rows, _folded(quote) if isinstance(quote, str) else "")
        return item if said is None else {**item, "said": said}

    return {**result, "semantic": [stamp(item) for item in items]}


def _stamped(item: dict) -> dict | None:
    said = item.get("said")
    return said if isinstance(said, dict) and isinstance(said.get("since"), str) else None


def said_metadata(item: dict, source: str) -> dict | None:
    """Record metadata that dates the value *item* writes, or ``None`` when it has no date."""
    said = _stamped(item)
    if said is None:
        return None
    ref = f"{source}{_SAID_MARK}{said['since']}"
    return {"source_ref": ref} if len(ref) <= 1024 else None


def newer_fact_kept(
    consolidator: HistoryConsolidator,
    vector_store: VectorMemoryStore,
    item: dict,
    source: str,
    key: str,
    commit_state: _RunCommitState | None,
    confidence: float = 1.0,
) -> Kept:
    """Whether the stored fact under *item*'s key outlives what the pass of chat *key* says.

    A refused value or removal is logged and leaves a ``conflict_skip`` row in
    ``memory_events``. An item without a date (:func:`stamp_said` did not run), one the
    store itself refuses and a member store's item always go on to the store's own rules.
    """
    from kiro_crew.memory_record_metadata import _timestamp
    from kiro_crew.vector_memory_runtime.semantic import _json_value_equal

    said = _stamped(item)
    if said is None or getattr(vector_store, "algorithm_version", "v1") == "v2":
        return Kept(False)
    delete = bool(item.get("delete"))
    # Before the lookup and the event below: neither may meet a key or a value the store
    # would not take.
    if vector_store._validate_key(item["key"]) or (
        not delete
        and vector_store.validate_semantic(item["key"], item.get("value"), confidence, source)
    ):
        return Kept(False)
    # One statement, so the row and its record metadata are of one moment.
    with vector_store._db_lock:
        row = vector_store.db.execute(
            "SELECT s.value_json, s.source, s.updated_at, m.revision, m.source_ref "
            "FROM semantic_memory s LEFT JOIN memory_record_meta m "
            "ON m.record_id = 'key:' || s.key WHERE s.key = ? AND s.is_deleted = 0",
            (item["key"],),
        ).fetchone()
    if row is None:
        return Kept(False)
    writer, ref = str(row["source"] or ""), str(row["source_ref"] or "")
    set_by_person = writer in _SET_BY_THE_PERSON
    if writer in _SAVED_ON_PURPOSE:
        stored_at = row["updated_at"]
    else:
        stored_at = ref.partition(writer + _SAID_MARK)[2] if writer else ""
    try:
        stored_at = _timestamp(stored_at, "stored_at")
    except ValueError:
        stored_at = ""
    revision = int(row["revision"] or 0)
    value_json = None if delete else json.dumps(item.get("value"), ensure_ascii=False)
    if value_json is not None and _json_value_equal(row["value_json"], value_json):
        # Nothing to change: the person's row stays theirs, and a known age never goes back.
        # Only words of a person that state the value give it a newer one.
        spoken = bool(said.get("spoken"))
        stands = set_by_person or said["since"] < stored_at or bool(stored_at and not spoken)
        return Kept(stands, revision=revision, dated=spoken)
    # Only the person's own words change what the person set.
    at = said.get("person_at" if set_by_person else "at")
    if at is None or (at and at >= stored_at):
        return Kept(False, revision=revision)
    consolidator._logger.info(
        "Semantic consolidation kept the stored value of %r: %s",
        item["key"],
        (
            "it is newer than the words the pass relies on"
            if at
            else "the person set it, and the pass quotes no words of theirs that change it"
        ),
    )
    with consolidator._publication_hold_checked(key, commit_state) as publication:
        event = vector_store._log_event(
            "conflict_skip", "semantic", item["key"], row["value_json"], value_json, source
        )
        if event is not None:
            publication.mark_committed()
    return Kept(True, refused=True)

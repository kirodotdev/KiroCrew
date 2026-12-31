"""``memory_recall`` ``open``: the turns around where a member memory was recorded.

Only a member (V2) store shows turns; a global (V1) memory gets its text and
:data:`NOTICE_MEMBER_ONLY` (:func:`open_global`).

The rule for a member store: ``open`` shows turns only of a conversation
``get_chat_session`` would give the same caller, and no turn the record says
another person wrote. :func:`decide` alone applies it; :func:`open_memory` builds the
reply from its verdict. Every condition must pass, in this order:

1. the memory has a stored position (:data:`NOTICE_NO_POSITION`);
2. the memory was not written again after the position was stored. A fact,
   lesson or experience edited outside a consolidation pass keeps its id, so the
   stored span would be the one its earlier value came from
   (:data:`NOTICE_CHANGED_SINCE`);
3. the caller's session is not marked as driven by a Slack shared user
   (:data:`NOTICE_UNAVAILABLE`);
4. the SOURCE transcript still exists (a deleted or trashed session has no live
   file, so archive segments that linger after a delete are never read for it),
   is persistent (checked on the metadata line and again by the guarded reader
   under the transcript lock), is in the caller's workspace bucket and has an
   execution record naming the caller's own store. The read joins every
   transcript file of the source's tab and serves a file's archive even when its
   live file is gone, so this is checked again for every file that was read,
   after the read (:data:`NOTICE_UNAVAILABLE`);
5. no row of the recorded span, the ones the turn cap leaves out included, and no
   shown context row has a recorded sender who is a person other than the owner
   (:data:`NOTICE_UNAVAILABLE`). These rows are
   the ones ``get_chat_session`` reads: ``REPLAY_ROLES``, never a steered wake or a
   warm task brief;
6. the span's first and last rows are still in the transcript, found by ``ts``
   (and ``meta.mid`` where recorded). A regenerate, rewind or fork archives the
   rows it drops as discarded content, which the reader never serves, so a
   rewritten span is not found (:data:`NOTICE_SPAN_REWRITTEN`, which says the
   turns were rewritten and that the memory shown is what was kept).

:func:`decide` tests 6 before 5: the rows 5 reads are the ones 6 finds. A
transcript whose lock was not taken, or that could not be read, answers the
retryable ``transcript_busy``; one that cannot be decoded fails 4.

A recorded sender is a fact the gateway writes on a row: a dashboard row's
server-stamped author (``meta.author``), or a Slack row's ``source_user`` when it
is a Slack member id. A Slack member id is another person's unless it is the Slack
owner's, so while no owner id is known every one is. A row with neither has no
recorded sender and passes 5, as ``get_chat_session`` reads it.

The memory's own text and kind are always in the reply. Its quote is there only
with the turns, when every condition passed; a correction citation
(``<session key>#message:<n>: <statement>``) also needs the cited session to pass
4 and the cited statement's rows to have no recorded sender who is another person.

The reply is data. The route redacts it whole and only then cuts each turn
(:func:`bound_turns`), so a credential the cut would split is removed first; the
MCP tool bounds what it renders.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Final

from kiro_crew import memory_record_position as record_position
from kiro_crew import memory_schema, memory_v2
from kiro_crew.context_assembly.replay import REPLAY_ROLES, is_steered_wake
from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

NOTICE_UNAVAILABLE: Final = "The original conversation is no longer available"
NOTICE_SPAN_REWRITTEN: Final = (
    "The turns this memory was recorded from were rewritten later and cannot be shown. "
    "The memory above is what was kept."
)
NOTICE_CHANGED_SINCE: Final = (
    "This memory was changed after it was recorded, so the turns of its earlier value "
    "are not shown."
)
NOTICE_NO_POSITION: Final = "No transcript position was recorded for this memory"
NOTICE_NOTEBOOK: Final = (
    "That id names a notebook page. open shows no turns for it; "
    "the recall reply that listed it has a snippet from the page."
)
NOTICE_MEMBER_ONLY: Final = "Nearby turns are shown only for a Bot's own memory"

#: Recall-role turns shown on each side of the span.
CONTEXT_TURNS: Final = 2
#: Turns shown at most; a longer span keeps its first and last turns.
MAX_TURNS: Final = 20
#: Characters kept of one turn's content.
TURN_CHARS: Final = 600

_HASH: Final = re.compile(r"[0-9a-f]{64}")
#: The quote a verified correction stores (``memory_record_metadata.verified_correction``).
_CITATION: Final = re.compile(r"(?P<key>[^#\s]+)#message:\d+: (?P<statement>.+)", re.S)


def _ws_bucket(value: object) -> str:
    return value if isinstance(value, str) and value else "default"


def _quote(source_ref: object) -> str | None:
    """The model-authored evidence quote, or ``None`` for a bare span link."""
    if not isinstance(source_ref, str) or not source_ref.strip():
        return None
    text = source_ref.strip()
    if _HASH.fullmatch(text) or text.startswith("consolidation:") or text == "consolidation":
        return None
    return text


def find_record(store: Any, record_id: str, *, project_dir: str | None) -> dict | None:
    """The live, eligible record *record_id* in *store*, with its quote and position.

    A lesson is found only when ordinary recall would show it for the caller's
    *project_dir* (``lessons._renderable_entries``, the rule the search modes use).
    """
    with store._db_lock:
        db = store.db
        if record_id.startswith("key:"):
            key = record_id[len("key:") :]
            row = db.execute(
                "SELECT key, value_json, updated_at FROM semantic_memory "
                "WHERE key=? AND is_deleted=0",
                (key,),
            ).fetchone()
            if row is None:
                return None
            kind = "lesson" if key.startswith("lesson.") else "fact"
            if kind == "lesson":
                from kiro_crew.vector_memory_runtime.lessons import _renderable_entries

                if not _renderable_entries([{"key": key, "value_json": row[1]}], project_dir):
                    return None
            text = f"{row[0]}: {memory_v2.visible_json(row[1])}"
            written_at = row[2]
            shown = {"value_json": row[1]}
        else:
            # Only the Crew episode table records edits; the legacy table has no timestamp for them.
            stamp = "updated_at" if store._lineage == memory_schema.LINEAGE_CREW else "NULL"
            row = db.execute(
                f"SELECT text, {stamp} FROM {store._epi_rel} "
                f"WHERE id=? AND is_deleted=0{store._epi_guard}",
                (record_id,),
            ).fetchone()
            if row is None:
                return None
            kind, text, written_at = "episode", str(row[0]), row[1]
            shown = {"text": row[0]}
        meta = db.execute(
            "SELECT source_ref FROM memory_record_meta WHERE record_id=?", (record_id,)
        ).fetchone()
        position = record_position.read(db, record_id)
        from kiro_crew import memory_verdicts

        shown_version = memory_verdicts.version(shown, memory_verdicts.key(store, db))
    # Outside the hold: the eligibility read takes the store lock itself.
    if record_id in store._ineligible_ids([record_id]):
        return None
    changed = position is not None and written_at is not None and position.predates(written_at)
    return {
        "id": record_id,
        # The version of the value read here, which the reference shows and memory_rate checks.
        "version": shown_version,
        "kind": kind,
        "text": text,
        "quote": _quote(meta[0] if meta else None),
        "position": position,
        "changed": changed,
    }


def _turn(row: dict, in_span: bool) -> dict:
    """One shown turn, with its whole text: :func:`bound_turns` cuts it after redaction."""
    content = row.get("content")
    text = content if isinstance(content, str) else str(content or "")
    return {"role": str(row.get("role", "")), "ts": row.get("ts"), "text": text, "in_span": in_span}


def bound_turns(answer: dict) -> dict:
    """Cut each turn of an already redacted *answer* to :data:`TURN_CHARS`.

    The cut comes after redaction on purpose: a credential is recognised whole, and
    one the cut split would leave its first part in the reply.
    """
    turns = answer.get("turns")
    if isinstance(turns, list):
        for turn in turns:
            text = turn.get("text") if isinstance(turn, dict) else None
            if isinstance(text, str) and len(text) > TURN_CHARS:
                turn["text"] = text[: TURN_CHARS - 1] + "…"
    return answer


def _matches(row: dict, ts: str | None, mid: str | None) -> bool:
    if not ts or row.get("ts") != ts:
        return False
    if mid is None:
        return True
    meta = row.get("meta")
    return isinstance(meta, dict) and meta.get("mid") == mid


def excerpt(
    rows: list[dict], position: record_position.Position
) -> tuple[list[dict], int, int, list[dict]] | None:
    """The turns of *position*'s span plus context, how many were left out, and where.

    The third value is the number of shown turns before the gap; the fourth is the
    rows the sender check reads: the shown context and every row of the recorded
    span, the ones the cut leaves out included. ``None`` when the span's first or
    last row is not in *rows*.
    """
    first = next(
        (i for i, row in enumerate(rows) if _matches(row, position.first_ts, position.first_mid)),
        None,
    )
    if first is None:
        return None
    last = next(
        (
            i
            for i in range(first, len(rows))
            if _matches(rows[i], position.last_ts, position.last_mid)
        ),
        None,
    )
    if last is None:
        return None

    def shown(part: list[dict]) -> list[dict]:
        # The rows get_chat_session reads: never a steered wake or a warm task brief.
        return [
            row
            for row in part
            if row.get("role") in REPLAY_ROLES
            and not is_steered_wake(row)
            and not is_warm_task_brief_message(row)
        ]

    before = shown(rows[:first])[-CONTEXT_TURNS:]
    span = shown(rows[first : last + 1])
    after = shown(rows[last + 1 :])[:CONTEXT_TURNS]
    checked = before + span + after
    room = MAX_TURNS - len(before) - len(after)
    omitted = max(0, len(span) - room)
    head = len(span)
    if omitted:
        head = room - room // 2
        span = span[:head] + span[len(span) - (room - head) :]
    turns = (
        [_turn(row, False) for row in before]
        + [_turn(row, True) for row in span]
        + [_turn(row, False) for row in after]
    )
    return turns, omitted, len(before) + head, checked


def _source_visible(log: Any, source_key: str, caller_key: str, store_name: str) -> bool:
    from kiro_crew.context import store_of_session

    if not source_key or not log.has_log(source_key):
        return False
    meta = log.get_metadata(source_key)
    if not isinstance(meta, dict) or (meta.get("memory_mode") or "persistent") != "persistent":
        return False
    caller_meta = log.get_metadata(caller_key) if caller_key else {}
    caller_ws = caller_meta.get("workspace") if isinstance(caller_meta, dict) else None
    if _ws_bucket(meta.get("workspace")) != _ws_bucket(caller_ws):
        return False
    try:
        return store_of_session(log, source_key) == store_name
    except Exception:  # noqa: BLE001 -- an unreadable binding is not the caller's store
        return False


def _slack_owner_id() -> str:
    """The Slack owner's member id: the running Slack handler's, else the configured one.

    ``""`` when neither is known in this process.
    """
    from kiro_crew.config.loader_credentials import CRED_OWNER_ID

    try:
        from kiro_crew.slack import handler

        live = str(getattr(handler, "_owner_id", "") or "")
    except Exception:  # noqa: BLE001 -- no Slack runtime: fall back to the configured id
        live = ""
    return live or os.environ.get(CRED_OWNER_ID, "").strip()


def _sender_damaged(row: dict, meta: object) -> bool:
    """Whether the fields naming *row*'s sender read with U+FFFD.

    The row's and its ``meta``'s key names (a damaged ``source_user`` key hides
    the value), the ``source_user`` value and the stamped author. Other ``meta``
    values (a file snapshot read with U+FFFD) say nothing about the sender.
    """
    from kiro_crew.shared_crew.attribution import MESSAGE_AUTHOR_META_KEY

    keys: list[object] = list(row)
    author: object = None
    if isinstance(meta, dict):
        keys += list(meta)
        author = meta.get(MESSAGE_AUTHOR_META_KEY)
    return _holds_replacement((keys, row.get("source_user"), author))


def _holds_replacement(value: object) -> bool:
    """Whether any string inside *value* holds U+FFFD."""
    if isinstance(value, str):
        return "\ufffd" in value
    if isinstance(value, dict):
        return any(_holds_replacement(k) or _holds_replacement(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_holds_replacement(v) for v in value)
    return False


def _by_another_person(row: object, slack_owner: str) -> bool | None:
    """Whether *row*'s recorded sender is a person other than the owner.

    ``None`` when the row has no recorded sender: no person as its stamped author
    and no Slack member id in ``source_user``. A Slack member id counts as another
    person's unless it is the owner's *slack_owner* id, so while that id is not
    known every Slack member id does. A sender field that reads with U+FFFD (a
    byte on disk that was not UTF-8, as every transcript reader reads it) cannot
    be told apart from another person's, so it counts as one
    (:func:`_sender_damaged`).
    """
    from kiro_crew.config.sections_slack import is_slack_user_id
    from kiro_crew.shared_crew.attribution import is_person, message_author
    from kiro_crew.shared_crew.owner import is_owner_principal
    from kiro_crew.slack.shared_access import is_owner_id

    if not isinstance(row, dict):
        return None
    meta = row.get("meta")
    if _sender_damaged(row, meta):
        return True
    author = message_author(meta if isinstance(meta, dict) else None)
    if is_person(author):
        return not is_owner_principal(author)
    sender = row.get("source_user")
    if not is_slack_user_id(sender):
        return None
    return not is_owner_id(str(sender), slack_owner)


def _readable_rows(
    log: Any, source_key: str, caller_key: str, store_name: str
) -> list[dict] | None:
    """Condition 4 for *source_key*, before and after its chained read: its rows, or ``None``.

    Raises ``TranscriptBusy`` when the transcript lock could not be taken, and
    ``OSError`` when a transcript or its metadata could not be read.
    """
    from kiro_crew.history_derivation import TranscriptBusy, TranscriptWithheld

    if log is None or not _source_visible(log, source_key, caller_key, store_name):
        return None
    try:
        rows, keys = log.derive_messages_chained_full_with_keys(source_key)
    except TranscriptBusy:
        # A subclass of TranscriptWithheld: a lock that was not taken is a retry, not a refusal.
        raise
    except TranscriptWithheld:
        return None
    # The read joins every transcript file of the source's tab, and serves a file's
    # archive even when its live file is gone. So every file that was read is checked,
    # and checked after the read: a session deleted or made private meanwhile, or a
    # chain member of another store or workspace, shows no turns.
    if not all(_source_visible(log, key, caller_key, store_name) for key in keys):
        return None
    return rows


def _citation_shown(
    log: Any, quote: object, caller_key: str, store_name: str, slack_owner: str
) -> bool:
    """Whether a correction-citation *quote* may go out beside the turns; any other quote may.

    Its cited session must pass condition 4, and the rows holding its statement must
    exist and have no recorded sender who is another person. A cited session that is
    busy, could not be read or could not be decoded withholds the quote only.
    """
    from kiro_crew.history_derivation import TranscriptBusy

    cited = _CITATION.fullmatch(quote) if isinstance(quote, str) else None
    if cited is None:
        return True
    try:
        rows = _readable_rows(log, cited["key"], caller_key, store_name)
    except (TranscriptBusy, OSError, UnicodeDecodeError):
        return False
    if rows is None:
        return False
    statement = cited["statement"].strip()
    holders = [
        row
        for row in rows
        if row.get("role") == "user"
        and isinstance(row.get("content"), str)
        and row["content"].strip() == statement
    ]
    return bool(holders) and not any(_by_another_person(row, slack_owner) for row in holders)


@dataclass(frozen=True)
class Verdict:
    """What :func:`decide` lets out: the notice of the first failed condition (``None``
    when all passed), whether the quote goes out (only beside the turns), the excerpt
    and the source's title when all passed, and an error answer that replaces the
    whole reply."""

    notice: str | None = None
    quote: bool = False
    shown: tuple[list[dict], int, int] | None = None
    error: dict | None = None
    title: str | None = None


def decide(
    log: Any,
    store_name: str,
    quote: object,
    position: record_position.Position | None,
    changed: bool,
    caller_key: str,
) -> Verdict:
    """Apply ``open``'s rule to one memory: the only place its turns, source and quote
    are let out. See the module docstring for the conditions and their order."""
    from kiro_crew.history_derivation import TranscriptBusy
    from kiro_crew.slack.turn_requester import shared_session_marked

    if position is None:  # 1
        return Verdict(NOTICE_NO_POSITION)
    if changed:  # 2
        return Verdict(NOTICE_CHANGED_SINCE)
    if caller_key and shared_session_marked(caller_key):  # 3
        return Verdict(NOTICE_UNAVAILABLE)
    slack_owner = _slack_owner_id()
    # Every transcript read below; a store read is the route's to answer.
    try:
        rows = _readable_rows(log, position.session_key, caller_key, store_name)  # 4
        if rows is None:
            return Verdict(NOTICE_UNAVAILABLE)
        found = excerpt(rows, position)
        if found is None:  # 6
            # The caller may read this conversation, so saying what happened to the span
            # tells it nothing it could not see there.
            return Verdict(NOTICE_SPAN_REWRITTEN)
        turns, omitted, gap_at, shown_rows = found
        if any(_by_another_person(row, slack_owner) for row in shown_rows):  # 5
            return Verdict(NOTICE_UNAVAILABLE)
        quote_ok = _citation_shown(log, quote, caller_key, store_name, slack_owner)
        meta = log.get_metadata(position.session_key)
    except UnicodeDecodeError:
        # A transcript that cannot be decoded is a source that cannot be read.
        return Verdict(NOTICE_UNAVAILABLE)
    except (TranscriptBusy, OSError):
        # A lock that was not taken, or a transcript that could not be read: a retry.
        return Verdict(
            error={
                "error": "That conversation is being written right now; try again in a moment.",
                "code": "transcript_busy",
            }
        )
    title = meta.get("title") if isinstance(meta, dict) else None
    return Verdict(None, quote_ok, (turns, omitted, gap_at), title=title)


def open_global(store: Any, record_id: str, project_dir: str | None = None) -> dict:
    """Answer ``open`` for *record_id* in a global (V1) store: its text only, never turns.

    A V1 store is filled from every workspace's unowned sessions, so its source
    turns are not shown, and a quote goes out only beside turns that passed the
    sender check. *project_dir* is the caller's project: a lesson scoped to another
    one is not found. Blocking database IO: run it off the event loop.
    """
    record = find_record(store, record_id, project_dir=project_dir)
    if record is None:
        return {"error": "No live memory has that id.", "code": "memory_not_found"}
    record.pop("position")
    record.pop("changed")
    record.pop("quote")
    return {"memory": record, "notice": NOTICE_MEMBER_ONLY}


def open_memory(
    log: Any,
    store: Any,
    store_name: str,
    record_id: str,
    caller_key: str,
    project_dir: str | None = None,
) -> dict:
    """Answer ``open`` for *record_id* in *store*, the caller's own member store.

    *project_dir* is the caller's project: a lesson scoped to another one is not
    found. The reply carries what :func:`decide` lets out and nothing more. Blocking
    file and database IO: run it off the event loop.
    """
    record = find_record(store, record_id, project_dir=project_dir)
    if record is None:
        return {"error": "No live memory has that id.", "code": "memory_not_found"}
    position = record.pop("position")
    changed = record.pop("changed")
    verdict = decide(log, store_name, record.get("quote"), position, changed, caller_key)
    if verdict.error is not None:
        return dict(verdict.error)
    if not verdict.quote:
        record.pop("quote", None)
    answer: dict = {"memory": record}
    if verdict.notice is not None or verdict.shown is None or position is None:
        answer["notice"] = verdict.notice or NOTICE_UNAVAILABLE
        return answer
    turns, omitted, gap_at = verdict.shown
    answer["source"] = {
        "session_key": position.session_key,
        "title": verdict.title or position.session_key,
        "first_ts": position.first_ts,
        "last_ts": position.last_ts,
    }
    answer["turns"] = turns
    if omitted:
        answer["omitted_turns"] = omitted
        answer["omitted_after"] = gap_at
    return answer

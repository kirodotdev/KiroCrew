"""``memory_recall`` ``open``: the turns around where a member memory was recorded.

Only a member (V2) store shows turns; a global (V1) memory gets its text, quote
and :data:`NOTICE_MEMBER_ONLY` (:func:`open_global`). A member store is filled
from the sessions bound to that member (its own chat and its workers), so showing the caller the
turns of a source session crosses no person or workspace boundary as long as the
source is checked again at read time. :func:`open_memory` shows turns only when
every check passes for the SOURCE session:

* the transcript still exists (a deleted or trashed session has no live file, so
  archive segments that linger after a delete are never read for it);
* it is persistent, never temporary or incognito, checked on the metadata line
  and again by the guarded reader under the transcript lock;
* it is in the caller's workspace bucket, the rule ``get_chat_session`` applies;
* its execution record names the caller's own store;
* the span's first and last rows are still in the transcript, found by ``ts``
  (and ``meta.mid`` where recorded). A regenerate, rewind or fork archives the
  rows it drops as discarded content, which the reader never serves, so a
  rewritten span is not found.

Otherwise the answer is the memory's text and its stored quote, with one notice.
The reply is data; the route redacts it and the MCP tool bounds what it renders.
"""

from __future__ import annotations

import re
from typing import Any, Final

from kiro_crew import memory_record_position as record_position
from kiro_crew import memory_v2
from kiro_crew.context_assembly.replay import RECALL_ROLES

NOTICE_UNAVAILABLE: Final = "The original conversation is no longer available"
NOTICE_NO_POSITION: Final = "No transcript position was recorded for this memory"
NOTICE_MEMBER_ONLY: Final = "Nearby turns are shown only for a Bot's own memory"

#: Recall-role turns shown on each side of the span.
CONTEXT_TURNS: Final = 2
#: Turns shown at most; a longer span keeps its first and last turns.
MAX_TURNS: Final = 20
#: Characters kept of one turn's content.
TURN_CHARS: Final = 600

_HASH: Final = re.compile(r"[0-9a-f]{64}")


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


def find_record(store: Any, record_id: str) -> dict | None:
    """The live, eligible record *record_id* in *store*, with its quote and position."""
    with store._db_lock:
        db = store.db
        if record_id.startswith("key:"):
            key = record_id[len("key:") :]
            row = db.execute(
                "SELECT key, value_json FROM semantic_memory WHERE key=? AND is_deleted=0", (key,)
            ).fetchone()
            if row is None:
                return None
            kind = "lesson" if key.startswith("lesson.") else "fact"
            text = f"{row[0]}: {memory_v2.visible_json(row[1])}"
        else:
            row = db.execute(
                "SELECT text FROM episodic_memories WHERE id=? AND is_deleted=0", (record_id,)
            ).fetchone()
            if row is None:
                return None
            kind, text = "episode", str(row[0])
        meta = db.execute(
            "SELECT source_ref FROM memory_record_meta WHERE record_id=?", (record_id,)
        ).fetchone()
        position = record_position.read(db, record_id)
    # Outside the hold: the eligibility read takes the store lock itself.
    if record_id in store._ineligible_ids([record_id]):
        return None
    return {
        "id": record_id,
        "kind": kind,
        "text": text,
        "quote": _quote(meta[0] if meta else None),
        "position": position,
    }


def _turn(row: dict, in_span: bool) -> dict:
    content = row.get("content")
    text = content if isinstance(content, str) else str(content or "")
    if len(text) > TURN_CHARS:
        text = text[:TURN_CHARS] + "…"
    return {"role": str(row.get("role", "")), "ts": row.get("ts"), "text": text, "in_span": in_span}


def _matches(row: dict, ts: str | None, mid: str | None) -> bool:
    if not ts or row.get("ts") != ts:
        return False
    if mid is None:
        return True
    meta = row.get("meta")
    return isinstance(meta, dict) and meta.get("mid") == mid


def excerpt(
    rows: list[dict], position: record_position.Position
) -> tuple[list[dict], int, int] | None:
    """The turns of *position*'s span plus context, how many were left out, and where.

    The third value is the number of shown turns before the gap. ``None`` when
    the span's first or last row is not in *rows*.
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
        return [row for row in part if row.get("role") in RECALL_ROLES]

    before = shown(rows[:first])[-CONTEXT_TURNS:]
    span = shown(rows[first : last + 1])
    after = shown(rows[last + 1 :])[:CONTEXT_TURNS]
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
    return turns, omitted, len(before) + head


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


def open_global(store: Any, record_id: str) -> dict:
    """Answer ``open`` for *record_id* in a global (V1) store: its text and quote, never turns.

    A V1 store is filled from every workspace's unowned sessions, so its source
    turns are not shown. Blocking database IO: run it off the event loop.
    """
    record = find_record(store, record_id)
    if record is None:
        return {"error": "No live memory has that id.", "code": "memory_not_found"}
    record.pop("position")
    return {"memory": record, "notice": NOTICE_MEMBER_ONLY}


def open_memory(log: Any, store: Any, store_name: str, record_id: str, caller_key: str) -> dict:
    """Answer ``open`` for *record_id* in *store*, the caller's own member store.

    Blocking file and database IO: run it off the event loop.
    """
    from kiro_crew.history_derivation import TranscriptBusy, TranscriptWithheld

    record = find_record(store, record_id)
    if record is None:
        return {"error": "No live memory has that id.", "code": "memory_not_found"}
    position = record.pop("position")
    answer: dict = {"memory": record}
    if position is None:
        answer["notice"] = NOTICE_NO_POSITION
        return answer
    if log is None or not _source_visible(log, position.session_key, caller_key, store_name):
        answer["notice"] = NOTICE_UNAVAILABLE
        return answer
    try:
        rows, _keys = log.derive_messages_chained_full_with_keys(position.session_key)
    except TranscriptBusy:
        return {
            "error": "That conversation is being written right now; try again in a moment.",
            "code": "transcript_busy",
        }
    except (TranscriptWithheld, OSError):
        answer["notice"] = NOTICE_UNAVAILABLE
        return answer
    found = excerpt(rows, position)
    if found is None:
        answer["notice"] = NOTICE_UNAVAILABLE
        return answer
    turns, omitted, gap_at = found
    meta = log.get_metadata(position.session_key)
    answer["source"] = {
        "session_key": position.session_key,
        "title": (meta.get("title") if isinstance(meta, dict) else None) or position.session_key,
        "first_ts": position.first_ts,
        "last_ts": position.last_ts,
    }
    answer["turns"] = turns
    if omitted:
        answer["omitted_turns"] = omitted
        answer["omitted_after"] = gap_at
    return answer

"""What a running Claude Code sub-agent's unfinished calls keep across a parent turn.

Claude Code sends every call of a sub-agent's message at once and runs them one after
another, so a call's ``tool_call``, with its full input, can arrive in one parent turn
and its permission request in a later one, after the parent's turn ended. A turn's start
clears the per-call caches a request is judged by, so without this the later request had
no input the gates could trust.

Both transports use it (``AcpClient`` and the shared runtime's ``AcpSessionHandle``): each
keeps ``_claude_open_calls``, the calls every announced child has sent on its own session
and not finished, and holds those calls' cache rows over the clear
(:func:`open_call_rows`). A call leaves the record with its result, its child's end, a
Stop of the child or of the turn, or its session. Everything else is cleared as before:
the parent's calls, a finished call's, and one past :data:`MAX_OPEN_CALLS` or
:data:`MAX_KEPT_CHARS`, whose request then asks as an unverified one.

Rows are held whole and under the key they were written with, so nothing is inferred
here: a request still has to name the same child and call, and one whose arguments
contradict the held ones is refused as a reused id (``build_permission_event``).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp._dispatch import (
    TOOL_CALL_CACHE_MAX_ENTRIES,
    TOOL_CALL_CACHE_MAX_KEY_CHARS,
    TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS,
    _dumps_degraded,
    _params_chars_for_admission,
    release_tool_call_provenance,
    scoped_tool_cache_key,
)
from kiro_crew.acp.types import (
    TERMINAL_TOOL_STATUSES,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    JsonRpcMessage,
)

#: The most unfinished child calls one session follows at once, over all its children.
MAX_OPEN_CALLS = TOOL_CALL_CACHE_MAX_ENTRIES

#: The most characters of input the kept calls of one session hold together.
MAX_KEPT_CHARS = TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS

#: Every per-call cache a permission request is judged by. The two transports name the
#: structured input differently, and only the client keeps the unclassified mark.
_CALL_CACHES = (
    "_tool_call_inputs",
    "_tool_call_input_redacted",
    "_tool_call_is_shell",
    "_tool_call_unclassified",
    "_tool_call_params",
    "_tool_call_raw_params",
    "_tool_call_diff_path",
    "_tool_call_mcp_server",
    "_tool_call_tool_name",
    "_tool_call_harness_tool_name",
    "_tool_call_identity_unreadable",
)


def _open(reader: Any) -> dict[str, set[str]]:
    """The reader's record; an empty one for an instance built without ``__init__``."""
    return getattr(reader, "_claude_open_calls", {})


def forget_all(reader: Any) -> None:
    """Drop the whole record: a person stopped the turn, or the process ended."""
    _open(reader).clear()


def forget_child(reader: Any, child_sid: str) -> None:
    """Drop one child's calls and their rows: it ended, or a person stopped it."""
    for call_id in _open(reader).pop(child_sid, ()):
        release_tool_call_provenance(_key(reader, child_sid, call_id), *_caches(reader))


def _caches(reader: Any) -> list[dict[str, Any]]:
    return [vars(reader)[name] for name in _CALL_CACHES if name in vars(reader)]


def _scopes(reader: Any) -> bool:
    """Whether *reader* is the session handle, which names its caches' keys by session."""
    return "_tool_call_raw_params" in vars(reader)


def _key(reader: Any, child_sid: str, call_id: str) -> str:
    """The key *reader* stores the call under: the handle scopes it, the client does not."""
    return scoped_tool_cache_key(child_sid if _scopes(reader) else "", call_id)


def note_call_frame(reader: Any, session_id: object, update: dict[str, Any]) -> None:
    """Follow a child's call from its ``tool_call`` to its result.

    Called for each frame of a session that reads claude children, before the frame is
    parsed into the caches. A ``tool_call`` states its call afresh, so what a followed
    call left under the same key is dropped first. Where the key does not tell two
    sessions apart, any frame of another session that names the id drops it too.
    """
    kind, call_id = update.get("sessionUpdate"), update.get("toolCallId")
    if kind not in (UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE):
        return
    if not isinstance(call_id, str) or not call_id:
        return
    child_sid = session_id if isinstance(session_id, str) else ""
    open_calls = _open(reader)
    key = _key(reader, child_sid, call_id)
    for sid, call_ids in open_calls.items():
        restated = kind == UPDATE_TOOL_CALL or sid != child_sid
        if restated and call_id in call_ids and _key(reader, sid, call_id) == key:
            call_ids.discard(call_id)
            release_tool_call_provenance(key, *_caches(reader))
    if kind == UPDATE_TOOL_CALL:
        row = reader._native_child_rows.get(child_sid)
        running = row is not None and row["status"].get("type") == "working"
        if (
            running
            and len(child_sid) + len(call_id) < TOOL_CALL_CACHE_MAX_KEY_CHARS
            and sum(map(len, open_calls.values())) < MAX_OPEN_CALLS
        ):
            open_calls.setdefault(child_sid, set()).add(call_id)
    if update.get("status") in TERMINAL_TOOL_STATUSES:
        open_calls.get(child_sid, set()).discard(call_id)


def note_discarded_frame(reader: Any, msg: JsonRpcMessage) -> None:
    """A result a turn's start discards unread still ends its call and drops its rows."""
    params = msg.params if isinstance(msg.params, dict) else {}
    update, child_sid = params.get("update"), params.get("sessionId")
    if not isinstance(update, dict) or update.get("status") not in TERMINAL_TOOL_STATUSES:
        return
    call_id = update.get("toolCallId")
    if isinstance(call_id, str) and call_id in _open(reader).get(str(child_sid), ()):
        _open(reader)[str(child_sid)].discard(call_id)
        release_tool_call_provenance(_key(reader, str(child_sid), call_id), *_caches(reader))


def _kept_chars(reader: Any, key: str) -> int:
    """The size of a call's row: its path, and its arguments or its text if longer.

    A file write's text is its diff, which is cut, so the arguments are measured too.
    """
    name = "_tool_call_raw_params" if _scopes(reader) else "_tool_call_params"
    params = _dumps_degraded(vars(reader)[name].get(key, {}))
    text = reader._tool_call_inputs.get(key, "")
    path = str(reader._tool_call_diff_path.get(key, ""))  # the client stores it unchecked
    return len(path) + max(_params_chars_for_admission(params), _params_chars_for_admission(text))


def open_call_rows(reader: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Each per-call cache with the rows it holds for unfinished child calls.

    Read before a turn's start clears the caches; :func:`restore_rows` puts them back.
    A call that does not fit leaves the record, so a later update cannot leave half
    a row that the next turn would keep.
    """
    keys: list[str] = []
    chars = 0
    for child_sid, call_ids in _open(reader).items():
        for call_id in sorted(call_ids):
            key = _key(reader, child_sid, call_id)
            size = _kept_chars(reader, key)
            if chars + size <= MAX_KEPT_CHARS:
                chars += size
                keys.append(key)
            else:
                call_ids.discard(call_id)
    return [(cache, {k: cache[k] for k in keys if k in cache}) for cache in _caches(reader)]


def restore_rows(rows: list[tuple[dict[str, Any], dict[str, Any]]]) -> None:
    """Put back what :func:`open_call_rows` read."""
    for cache, kept in rows:
        cache.update(kept)


def drop_unless_asked_by_its_child(reader: Any, msg: JsonRpcMessage) -> None:
    """Drop a followed call's rows when a request for its id names another session.

    For the client, whose keys carry no session: without it the parent, or another
    child, could name a running child's call and be judged by that call's input.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    call_id = tool_call.get("toolCallId") if isinstance(tool_call, dict) else None
    if not isinstance(call_id, str):
        return
    for child_sid, call_ids in _open(reader).items():
        if call_id in call_ids and child_sid != params.get("sessionId"):
            call_ids.discard(call_id)
            release_tool_call_provenance(_key(reader, child_sid, call_id), *_caches(reader))

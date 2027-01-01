"""Where a dashboard turn hands on what its engine said of each tool call.

:func:`note` runs before the turn handles an event: it redacts the frame's fields
(``dashboard/crew_tool_data.py``), merges them into the call's, and gives them to the
turn's live stream record, so the item the handler's own frame opens or ends carries
them. :func:`stamp` runs after the handler, when the call's row exists, and saves the
kind and the status on it (``crew_tool_data.to_save``). No dashboard frame carries them.

Two calls of one turn can have ids that are shown as one (``crew_tool_data.shown_id``).
From the frame that tells the second from the first on, neither has any of these fields,
and an approval names no call (:func:`_shared`). What an event of the live stream already
said of the first call stays said, and says nothing of the second.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import replace
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_COMPLETE, EVENT_TOOL_RESULT
from kiro_crew.dashboard import crew_api_chat_stream, crew_tool_data
from kiro_crew.dashboard.crew_tool_data import ApprovalAsk
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.tool_row_prefix import tool_row_kind

logger = logging.getLogger(__name__)

#: The longest part of a result kiro-cli's session file is read back with
#: (``acp/client_tool_events._jsonl_tool_results``): a text this long can be cut.
_READ_BACK_PART_CHARS = 4000
#: The most characters of input, edits and places read on the event loop, each value
#: counted as :data:`_VALUE_CHARS` more. Reading them is Python work alone: a worker thread
#: holds the interpreter for it too, and the turn then waits for the interpreter twice,
#: 0.4 ms on an idle gateway and tens of ms on a busy one. A command line this long takes
#: about 2 ms, a row of credentials up to 50 ms. Nearly every shell call is shorter.
_INLINE_CHARS = 2048
_VALUE_CHARS = 16
#: The deepest they go: a field, its items and the parts of an item. The redactor may scan
#: a value again for each level it is in (:func:`crew_tool_data._settle`).
_INLINE_LEVELS = 3


def _read_back(output: str, held: dict[str, Any] | None) -> dict[str, Any]:
    """What is known of *output*, a result read back from the engine's session file: it
    replaces the row's output, and its size replaces the size of the one before it."""
    if held and held.get("output_truncated"):
        return {"output_truncated": True, "output_bytes": None}
    if len(output) >= _READ_BACK_PART_CHARS:
        return {"output_truncated": None, "output_bytes": None}
    size = len(crew_tool_data.scan(output).encode("utf-8", "replace"))
    return {"output_truncated": False, "output_bytes": size}


def _shown_once(facts: Any, sent: dict[str, str]) -> tuple[dict[str, Any], dict[str, int]]:
    """:func:`crew_tool_data.shown_facts` of *facts* less each long part that is the one
    *sent* says the call's last frame carried. An empty one is noted too: the list it
    takes away is new when it comes again. Blocks for a time that grows with its text."""
    for name in ("raw_input", "diffs", "locations"):
        value = getattr(facts, name)
        if value is None:
            continue
        try:
            text = json.dumps(value)
        except (RecursionError, ValueError, TypeError):
            sent.pop(name, None)
            continue
        digest = hashlib.sha256(text.encode()).hexdigest()
        if sent.get(name) == digest:
            facts = replace(facts, **{name: None})
        sent[name] = digest
    return crew_tool_data.shown_facts(facts)


def _is_short(facts: Any) -> bool:
    """Whether what :func:`_shown_once` reads of *facts* is at most :data:`_INLINE_CHARS`
    in :data:`_INLINE_LEVELS`. It stops at the value that passes that, so a long one costs
    no more than a short one."""
    left = _INLINE_CHARS
    values: list[Any] = [facts.raw_input, facts.diffs, facts.locations]
    for _ in range(_INLINE_LEVELS):
        below: list[Any] = []
        for value in values:
            left -= _VALUE_CHARS
            if isinstance(value, (str, dict, list, tuple)):
                left -= len(value)
            elif isinstance(value, int):
                left -= value.bit_length() // 3  # about its digits
            if left < 0:
                return False
            if isinstance(value, dict):
                below.extend(value)
                below.extend(value.values())
            elif isinstance(value, (list, tuple)):
                below.extend(value)
        values = below
    return not values


async def _patch(turn: Any, call: str, event: Any) -> tuple[dict[str, Any], dict[str, int]]:
    facts = getattr(event, "tool_facts", None)
    if facts is None:
        output = getattr(event, "tool_output", "") or ""
        if event.kind == EVENT_TOOL_RESULT and output:
            return _read_back(output, turn._tool_data.get(call)), {}
        return {}, {}
    if any(value is not None for value in (facts.raw_input, facts.diffs, facts.locations)):
        sent = turn._tool_data_sent.setdefault(call, {})
        if _is_short(facts):
            return _shown_once(facts, sent)
        if runtime_fabric_on() and event.kind == EVENT_TOOL_RESULT:
            from kiro_crew.hook_audit_fabric import ahead_of_hooks  # noqa: PLC0415 -- on only

            # A finished call's hooks come next, with them the audit line of a command.
            read = asyncio.to_thread(_shown_once, facts, sent)
            return await ahead_of_hooks(read) or ({}, {})
        return await asyncio.to_thread(_shown_once, facts, sent)
    return crew_tool_data.shown_facts(facts)


def _rows_of(turn: Any, call: str) -> list[dict[str, Any]]:
    """The tool rows of this turn with the id *call*, the newest first."""
    if runtime_fabric_on():
        from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only

        return tool_rows_fabric.own_rows(turn, call)
    rows = []
    for message in reversed(turn.slot.messages):
        if str(message.get("ts") or "") in turn._rows_before_turn:
            break
        meta = message.get("meta")
        if (
            message.get("role") == "tool"
            and isinstance(meta, dict)
            and meta.get("tool_call_id") == call
        ):
            rows.append(message)
    return rows


def _forget(turn: Any, call: str) -> None:
    """Take back everything kept of *call*: in the turn, its stream record and its rows."""
    turn._tool_data.pop(call, None)
    turn._tool_data_sent.pop(call, None)
    turn._tool_data_unsaved.discard(call)
    crew_api_chat_stream.forget_tool_data(turn.state, turn.slot.key, call)
    for row in _rows_of(turn, call):
        if row["meta"].pop(crew_tool_data.META_KEY, None) is not None:
            turn.slot._dirty = True


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _shared(turn: Any, call: str) -> bool:
    """Whether the id *call* is, or can be, shown as another call's of this turn: the same
    after :func:`crew_tool_data.shown_id`, which redacts whatever the owner's setting, or
    already the same in the turn (``turn_entry``, ``_tcid_collapsed``). The first time
    that is known, what was kept of both calls is taken back, so no value of one can be
    read as the other's."""
    from kiro_crew.dashboard.chat_runner import _MAX_TCID_SOURCES, _tcid_identity_key

    ids, form = turn._tool_data_ids, _digest(crew_tool_data.shown_id(call) or "")
    key = _tcid_identity_key(call)
    # An id with no key is too long for the turn to track: nothing is kept of its call.
    name = call if key else _digest(call)
    if form not in ids:
        if len(ids) >= _MAX_TCID_SOURCES:
            return True  # The turn tracks no more ids, so it cannot say this one is alone.
        ids[form] = name
    first = ids.get(form, name)
    if first == name and key not in turn._tcid_collapsed:
        return False
    if first:
        _forget(turn, first)
        _forget(turn, call)
    if form in ids:
        ids[form] = ""  # Known: no id is empty.
    return True


async def ask(turn: Any, event: Any) -> ApprovalAsk:
    """What the owner is shown of the request *event* (``crew_tool_data.hold_ask``). It
    names no call when two of the turn's calls share the id, or when the id is one the turn
    does not track: too long, or past its first ``_MAX_TCID_SOURCES``. Never raises."""
    from kiro_crew.dashboard.chat_runner import _tcid_identity_key

    try:
        call, options = event.tool_call_id, getattr(event, "engine_options", None)
        named = call and _tcid_identity_key(call) and not _shared(turn, call)
        shown = crew_tool_data.shown_id(call) if named else None
        # A list this short is read at once: the turn then yields nothing here.
        if len(options or ()) <= 8 and len(str(options)) <= crew_tool_data.MAX_OPTIONS_BYTES:
            held = crew_tool_data.shown_options(options)
        else:
            held = await asyncio.to_thread(crew_tool_data.shown_options, options)
        withheld = bool(call) and shown is None
        return ApprovalAsk(shown, *held, withheld, crew_tool_data.kinds_that_answer(options))
    except Exception as exc:  # noqa: BLE001 - the prompt never fails for it
        logger.warning("Approval details not kept: %s", type(exc).__name__)
        return ApprovalAsk()


def _names_no_call(turn: Any, call: str) -> bool:
    """Whether the redacted id *call* does not name one call of this turn (:func:`_shared`),
    or is one the turn does not track (``turn_entry``, ``_tcid_first_source``): a row found
    by it can be another call's."""
    from kiro_crew.dashboard.chat_runner import _tcid_identity_key

    return _shared(turn, call) or _tcid_identity_key(call) not in turn._tcid_first_source


async def note(turn: Any, event: Any) -> None:
    """Take in what *event* says of its call, or of the turn's end. Never raises."""
    if runtime_fabric_on():
        from kiro_crew.hook_audit_fabric import stop_if_cut  # noqa: PLC0415 -- on only

        # A turn cut at a result (:func:`_patch`) goes on for that call alone.
        await stop_if_cut()
    try:
        if event.kind == EVENT_COMPLETE:
            word = crew_tool_data.stop_word(getattr(event, "engine_stop_reason", ""))
            crew_api_chat_stream.note_stop_reason(turn.state, turn.slot.key, word)
            return
        call = event.tool_call_id
        if not call or not isinstance(call, str):
            return
        if _names_no_call(turn, call):
            return
        patch, sizes = await _patch(turn, call, event)
        held = turn._tool_data.get(call)
        # A call the engine said nothing of is held too: its flags are then false, not null.
        if not patch and held is not None:
            return
        data = crew_tool_data.merged(held, patch)
        if held is None and len(turn._tool_data) >= crew_api_chat_stream.MAX_PARTS:
            return
        # A long part in the patch is a new one (_shown_once). The stream's record holds it,
        # within its budget; the turn keeps only whether there is one.
        long = [name for name in crew_tool_data.LONG if name in data]
        if any(name in patch for name in long) or data != held:
            turn._tool_data[call] = {**data, **{name: bool(data[name]) for name in long}}
            turn._tool_data_unsaved.add(call)
            crew_api_chat_stream.note_tool_data(turn.state, turn.slot.key, call, patch, sizes)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Tool call data not kept: %s", type(exc).__name__)


def stamp(turn: Any, event: Any) -> None:
    """Save the call's kind and status on the row of this turn that its history item is made
    from: the first one that is not an approval's. Never raises."""
    try:
        call = event.tool_call_id
        if call not in turn._tool_data_unsaved:
            return
        if _names_no_call(turn, call):
            return
        row = None
        for message in _rows_of(turn, call):
            if tool_row_kind(str(message.get("content") or "")) not in ("approved", None):
                row = message
        if row is not None:
            turn._tool_data_unsaved.discard(call)
            kept = crew_tool_data.to_save(turn._tool_data[call])
            if kept != (row["meta"].get(crew_tool_data.META_KEY) or {}):
                row["meta"][crew_tool_data.META_KEY] = kept
                turn.slot._dirty = True
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Tool call data not saved: %s", type(exc).__name__)

"""What a dashboard turn's tool rows persist and broadcast: row meta, the WS payload, the
refinement rewrite, the tool-call identity key and the rows-only save, and the stream's
tool-call and tool-update arms (``_on_tool_call``, ``_on_tool_call_update``)."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from dataclasses import fields, is_dataclass, replace
from sys import getsizeof
from typing import TYPE_CHECKING, Any

from kiro_crew import redaction_seams
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
from kiro_crew.agent_sdk.elicitation import ELICITATION_CANCEL
from kiro_crew.agent_sdk.spec_hooks import post_tool_identity
from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.dashboard.chat_utils import (
    _tool_identity_fields,
    folder_round_row_id,
    open_construct_at_end,
    restore_replacement_if_handover_did_not_land,
    slack_mirror_is_paused,
    slot_history_key,
    tighten_replacement_to_restricted_original,
)
from kiro_crew.dashboard.engine_fallback import hook_session_model
from kiro_crew.dashboard.engine_subagent_cards import SHOWN_LOOKAHEAD
from kiro_crew.dashboard.session_directive_apply import TERMINAL_DIRECTIVES
from kiro_crew.dashboard.slack_reconnect_wait import wait_for_slack_reconnect
from kiro_crew.dashboard.state import row_mid
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.hook_output import keep_post_tool_input
from kiro_crew.hooks import hook_tool_input
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.slack.step_labels import slack_step_label
from kiro_crew.slack.stream_window import message_landed_since, messages_noted
from kiro_crew.tool_call_title import derive_tool_call_title, format_raw_command
from kiro_crew.tool_row_prefix import tool_row, tool_row_kind
from kiro_crew.wakatime.heartbeats import is_coding_event

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _MAX_TOOL_PURPOSE,
        EVENT_COMPLETE,
        EVENT_ELICITATION_REQUEST,
        EVENT_PERMISSION_REQUEST,
        EVENT_SUBAGENT_ACTIVITY,
        EVENT_TODO_UPDATE,
        EVENT_TOOL_CALL_FACTS,
        EVENT_TOOL_CALL_UPDATE,
        EVENT_TOOL_RESULT,
        STOP_REASON_CANCELLED,
        AcpAuthRequired,
        AcpError,
        AcpProcessDied,
        LLMEvent,
        _git_repo_touches,
        _on_complete,
        _redact_tool_field,
        capabilities_of,
        chat_tool_data,
        crew_log_emit,
        fire_tool_hooks,
        logger,
        note_engine_end,
        provider_last_turn_usage,
        redact_credentials,
        redact_exfiltration_urls,
        save_slot_off_loop,
        sel,
        session_directive,
    )
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_after_cancel,
    )
    from kiro_crew.dashboard.chat_turn.file_change_shapes import _client_cwd, _snapshot_tool_writes
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _failed_write_entries,
        _record_turn_snapshot,
        _settle_unwritten,
    )
    from kiro_crew.dashboard.chat_turn.mirror_stream_renewal import (
        _arm_mirror_stream_renewal,
        _move_mirror_stream,
        _note_mirror_stream_opened,
    )
    from kiro_crew.dashboard.chat_turn.native_cards import (
        _append_native_output,
        _post_native_question_card,
    )
    from kiro_crew.dashboard.chat_turn.recipient import (
        _retire_mirror_thinking,
        cross_surface_withheld,
        slack_publication_withheld,
    )
    from kiro_crew.dashboard.chat_turn.session_events import _on_todo_update
    from kiro_crew.dashboard.chat_turn.tool_results import (
        _dispatch_subagent_activity,
        _on_tool_progress,
        _release_quiet_call,
    )
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _cut_segment


async def _persist_tool_result_rows(state: Any, slot: Any) -> Any:
    """Persist tool rows without leaving a same-file replacement looser."""
    history_key = slot_history_key(slot)
    try:
        tightening = tighten_replacement_to_restricted_original(state, slot.key, slot)
    except UnknownMemoryStore:
        tightening = None
        logger.warning(
            "Slot %s: replacement rebound twice during tightening; writing the tail "
            "under the ratcheted line without tightening the live replacement",
            slot.key,
        )
    try:
        committed = await save_slot_off_loop(state, slot, rows_only=True)
    except Exception:
        await restore_replacement_if_handover_did_not_land(state, slot.key, tightening, history_key)
        raise
    if not committed:
        await restore_replacement_if_handover_did_not_land(state, slot.key, tightening, history_key)
    return committed


def _refined_tool_row_content(existing: str, new_title: str) -> str | None:
    """The rewritten content for a tool row a ``tool_call_update`` refines, or None.

    kiro-cli sends the resolved title after a permission is answered, and the row
    is re-rendered as ``"<icon> <title>"``, preserving whichever leading icon the
    row already carries (``Tool:`` running / ``Approved:`` approved / ``Refused:``
    refused, or the glyph an older gateway wrote in its place).

    Returns None for a REFUSAL row, which must be left alone: it is terminal (the
    tool will not run, so a better title adds nothing) and its content is
    ``"Refused: <title> — <reason>"``, so re-rendering from the title alone deletes the
    reason. That tail is the user's only visible explanation, and the model has
    already been told the reason in-band — dropping it leaves the human looking at
    a blocked row with no cause while the agent acts on one they cannot see.
    """
    kind = tool_row_kind(existing) or "call"
    if kind == "refused":
        return None
    return tool_row(kind, new_title)


# Distinct redacted tool_call_ids one turn tracks a source digest for. The ids
# come from the LLM, so their number is not the runner's to trust; past this a
# further id is treated as collapsed, which withholds its app notice rather than
# letting the turn's state grow with the stream. Far above any real turn's tool
# count, so a genuine conversation never reaches it.
_MAX_TCID_SOURCES = 512


# Bytes of a redacted tool_call_id this turn will track an identity for. The ids
# come from the LLM, so neither their number nor their LENGTH is the runner's to
# trust, and a bound on the count alone still retains 512 unbounded strings. Well
# under `_MAX_TOOL_FIELD`, so a tracked id is never one `_redact_tool_field`
# truncates -- two different over-long ids share a truncated prefix, so a
# truncated id cannot be told from another and must not be tracked at all.
_MAX_TCID_LEN = 1024

# A WIRE KEY the dashboard reads: a tool row carries it, true, when the write
# it makes is recorded for the turn's changed-files card, so TurnBlock may fold
# the row's diff card. A row without it keeps today's rule and stays out of both
# folds (rfc-fold-recorded-edit-cards.md).
FILE_CHANGE_RECORDED_META = "file_change_recorded"


def _tcid_identity_key(tcid: str | None) -> str:
    """Bounded key for a redacted ``tool_call_id``, or ``""`` when it names nothing.

    The key is a digest, so what the turn retains is 16 characters however long the
    id was. It is taken over ``_redact_tool_field``'s output -- the same call the
    reader makes -- because that, not the raw field, is the value rows are stored
    and compared under, and deriving the key with the reader's own function is what
    makes the two ends agree by construction rather than by assumption.

    An absent or over-long id returns ``""``, which no caller treats as identifying,
    so both fail towards withholding the notice.
    """
    if not tcid:
        return ""
    if len(tcid.encode("utf-8", "replace")) > _MAX_TCID_LEN:
        return ""
    canonical = _redact_tool_field(tcid)
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()[:16]


def _redact_tool_call_id(turn: _ChatTurn, event: LLMEvent) -> None:
    """Record collisions before the wire id is lost, including during cancellation."""
    raw = getattr(event, "tool_call_id", "")
    if not raw:
        return
    tcid, _ = redact_exfiltration_urls(raw)
    event.tool_call_id, _ = redact_credentials(tcid)
    key = _tcid_identity_key(event.tool_call_id)
    if not key or key in turn._tcid_collapsed:
        return
    # An unchanged id can itself be a redaction tag. Record both sources,
    # leaving over-cap keys unrecorded so they never identify a call.
    digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]
    sources = turn._tcid_first_source
    if key not in sources:
        if len(sources) < _MAX_TCID_SOURCES:
            sources[key] = digest
    elif sources[key] != digest:
        turn._tcid_collapsed.add(key)


def _sel_label_digest(text: str) -> str:
    """Fixed-size stand-in for a model-authored title or kind; ``""`` stays ``""``."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() if text else ""


def _note_sel_tool_label(turn: _ChatTurn, tool_call_id: str | None, title: str, kind: str) -> bool:
    """Record the title and kind the SEL now holds for a call; False when unchanged.

    A ``tool_call_update`` omits a field it does not change, so an empty title or
    kind keeps the recorded value, and an update that changes neither adds
    nothing to the audit trail. Only a key that names one call is tracked, so the
    turn's first-source map bounds how many calls this record holds, and each
    field is kept as a digest, because a shell title is the whole command and has
    no length bound. Any other id returns True: its update is logged rather than
    compared with another call's record.
    """
    key = _tcid_identity_key(tool_call_id)
    if not key or key not in turn._tcid_first_source or key in turn._tcid_collapsed:
        return True
    prev = turn._sel_tool_labels.get(key)
    title_d, kind_d = _sel_label_digest(title), _sel_label_digest(kind)
    label = (title_d or prev[0], kind_d or prev[1]) if prev else (title_d, kind_d)
    if label == prev:
        return False
    turn._sel_tool_labels[key] = label
    return True


def _tool_meta(event: "LLMEvent", *, refusal: bool = False) -> dict[str, str] | None:
    """Build the meta dict persisted on a tool message — `tool_call_id`,
    `purpose`, and the full redacted `input`. Output is appended later by the
    EVENT_TOOL_RESULT handler. The inline detail panel is the only source of
    truth for what an agent ran, so the meta carries the full content (capped
    at 1 MB and 8 KB respectively as defensive safety nets).

    `tool_call_id` is redacted to match `_broadcast_auto_tool` in
    `chat_utils.py`, which has always redacted before the WS broadcast.
    Keeping it consistent across persisted meta and live broadcast means the
    frontend join (`toolLog[i].tool_call_id` ↔ `message.meta.tool_call_id`)
    works whether the entry came from the live tool-call event or from a
    historical replay. Comparison sites (e.g. EVENT_TOOL_RESULT) must
    redact `event.tool_call_id` before matching against the stored value."""
    if not event.tool_call_id:
        return None
    meta: dict[str, Any] = {
        "tool_call_id": _redact_tool_field(event.tool_call_id),
        "purpose": _redact_tool_field(event.tool_purpose, limit=_MAX_TOOL_PURPOSE),
        "input": _redact_tool_field(event.tool_input),
        # ACP tool kind (read/edit/execute/…). The dashboard gates the inline
        # diff-card promotion on kind == "edit" so a shell command whose input
        # happens to look like a diff is never promoted; persisting it keeps
        # historical rows gate-able identically to live ones.
        "kind": _redact_tool_field(event.tool_kind, limit=64),
        # Trusted tool identity from ``_meta.kiro``, present only when the backend
        # sent one (``_tool_identity_fields`` omits rather than writes empty). The
        # dashboard's title derivation reads these for MCP calls so a replayed row
        # does not have to parse ``@server/tool`` out of the title; both are
        # optional there, so a row without them still renders.
        **_tool_identity_fields(event),
        # The argument naming a read call's file, present only when the backend
        # marked one (``AcpEvent.read_path_arg``): the row's thumbnail strip reads
        # the input under that name, so a live row and a replayed one preview alike.
        **_read_path_fields(event),
    }
    if getattr(event, "folder_round", False) is True and not refusal:
        # KAS's folder round of a shell call gets a row of its own, done once drawn: a
        # result or patch keyed on the call id stays on the command's row. A refusal
        # row (``refusal=True``) keeps the command's id: the folder round draws no row
        # of its own, and the command's row is the one the refusal stopped.
        meta["tool_call_id"] = folder_round_row_id(meta["tool_call_id"])
        meta["done"] = True
    return meta


def _read_path_fields(event: "LLMEvent") -> dict[str, str]:
    """``read_path_arg`` for a tool row, present only when the event carries one."""
    arg = getattr(event, "read_path_arg", "")
    return {"read_path_arg": arg} if isinstance(arg, str) and arg else {}


def _session_tag(session_id: Any) -> str:
    """A fixed-size tag for a backend session id, or ``""`` when there is none."""
    if not isinstance(session_id, str) or not session_id:
        return ""
    return hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:16]


def _note_turn_tool_rows(turn: _ChatTurn) -> None:
    """Note, in memory, the backend session of each tool row *turn* appended.

    A backend's ``tool_call_id`` names a call within its session, and nothing keeps
    it apart from another session's ids, so after a session ends (a reset that keeps
    the transcript, a crash and respawn) the next session can issue an id that an
    earlier row holds. The turn's rows are every tool row absent from its
    ``_rows_before_turn``: ``_on_tool_call``'s, the approval and refusal rows, and
    any other writer's in the turn. All get the turn client's session. Called when
    ``_on_tool_call`` appends its row (so a stop that clears the session id later
    cannot leave that row unnoted), at each tool result, and when the turn releases
    its session; a row keeps the first note it got. Kept on the slot by ``meta.mid``,
    never in ``meta``, so stored rows do not change, and pruned to the rows the slot
    still holds; a row restored from disk has no note.
    """
    try:
        client = turn.client
        before = turn._rows_before_turn
    except (AttributeError, UnboundLocalError):
        return
    tag = _session_tag(getattr(client, "session_id", None))
    notes = getattr(turn.slot, "_tool_row_sessions", None)
    if not tag or not isinstance(notes, dict):
        return
    if runtime_fabric_on():
        from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only

        if tool_rows_fabric.note(turn, tag, notes):
            return
    kept: dict[str, str] = {}
    for m in turn.slot.messages:
        mid = row_mid(m) if m.get("role") == "tool" else None
        if mid is None or not m.get("meta", {}).get("tool_call_id"):
            continue
        if str(m.get("ts") or "") not in before:
            kept[mid] = notes.get(mid, tag)
        elif mid in notes:
            kept[mid] = notes[mid]
    notes.clear()
    notes.update(kept)


def _rows_of_other_sessions(turn: _ChatTurn, tcid: str) -> frozenset[str]:
    """The ``meta.mid`` of the rows holding *tcid* that another backend session appended.

    Empty unless a row the result's own session appended holds the id too: only then
    is the result known to be that session's call. A row with no note counts as the
    result's, so it stays id-wide. A ``session/load`` keeps the session id, so a
    resumed session's rows stay its own.
    """
    _note_turn_tool_rows(turn)
    tag = _session_tag(getattr(turn.client, "session_id", None))
    notes = getattr(turn.slot, "_tool_row_sessions", None)
    if not tag or not notes:
        return frozenset()
    if runtime_fabric_on():
        from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only
    holders = [
        row_mid(m)
        for m in (
            tool_rows_fabric.rows_of_call(turn, tcid) if runtime_fabric_on() else turn.slot.messages
        )
        if m.get("role") == "tool" and m.get("meta", {}).get("tool_call_id") == tcid
    ]
    if all(mid is None or notes.get(mid) != tag for mid in holders):
        return frozenset()
    return frozenset(mid for mid in holders if mid is not None and notes.get(mid, tag) != tag)


def _withdraw_read_path_arg(state: Any, slot: Any, tcid: str, keep_mids: frozenset[str]) -> None:
    """Clear ``read_path_arg`` from the tool rows of call *tcid*, stored and live.

    For a read that ended without completing (failed, refused or cancelled): it read
    no file, so its row previews none. Claude Code's own permission refusal arrives
    that way, as a ``failed`` update. Each marked row is patched by its own ``ts``
    with an empty mark, which the open tab's meta merge reads as "no file named".
    A row whose ``meta.mid`` is in *keep_mids* holds the id for another call and
    keeps its mark.
    """
    for row in slot.messages:
        meta = row.get("meta") if row.get("role") == "tool" else None
        if not isinstance(meta, dict) or meta.get("tool_call_id") != tcid:
            continue
        if row_mid(row) in keep_mids:
            continue
        if meta.pop("read_path_arg", None) is None:
            continue
        ts = str(row.get("ts") or "")
        if not ts:
            continue
        try:
            state.broadcast_ws(
                "chat_message_update",
                {"slot": slot.key, "ts": ts, "meta": {"read_path_arg": ""}},
            )
        except Exception:
            # The stored row is already unmarked; a client reconciles from slot
            # detail on its next fetch.
            logger.debug("read mark withdrawal broadcast failed", exc_info=True)


def _mark_call_failed(
    state: Any, slot: Any, tcid: str, keep_mids: frozenset[str], before: frozenset[str]
) -> None:
    """Mark the tool rows of call *tcid* as not having done what was asked, stored and live.

    ``meta.done`` says only that the call returned, and its output is content nobody can tell
    an error by. Each row is patched by its own ``ts``, so the mark holds whichever frame
    closes the call, and reaches the drawn ``Tool:`` row and its ``Approved:`` sibling alike.
    A row of another call that holds the same id keeps none: one another session appended
    (*keep_mids*), and one the turn started with (*before*).
    """
    for row in slot.messages:
        meta = row.get("meta") if row.get("role") == "tool" else None
        if not isinstance(meta, dict) or meta.get("tool_call_id") != tcid:
            continue
        ts = str(row.get("ts") or "")
        if row_mid(row) in keep_mids or ts in before or meta.get("tool_failed"):
            continue
        meta["tool_failed"] = True
        try:
            patch = {"slot": slot.key, "ts": ts, "meta": {"tool_failed": True}}
            state.broadcast_ws("chat_message_update", patch)
        except Exception:
            # The stored row has it; a client reads it with its next fetch of the chat.
            logger.debug("failed call broadcast failed", exc_info=True)


def _refine_approved_call_row(
    state: Any,
    slot: Any,
    tcid: str,
    title: str,
    meta_patch: dict[str, str],
    before: frozenset[str],
) -> None:
    """Write a refinement of approved call *tcid* to its drawn ``Tool:`` row, stored and live.

    An approval appends a hidden ``Approved:`` row under the same id, so that row is
    the newest match the id-keyed patch reaches, while the pill a reload draws reads
    its title, arguments and purpose from the ``Tool:`` row before it. A backend can
    send the arguments only after the answer, so the refinement is copied there too,
    and the live patch names the row by its ``ts``: the open tab applies an id-keyed
    patch to the newest row holding the id. Only this turn's row is touched (*before*
    holds the ``ts`` of the rows the turn started with); an id an earlier turn's row
    holds names another call.
    """
    for row in reversed(slot.messages):
        meta = row.get("meta") if row.get("role") == "tool" else None
        if not isinstance(meta, dict) or meta.get("tool_call_id") != tcid:
            continue
        if tool_row_kind(row.get("content", "") or "") != "call":
            continue
        ts = str(row.get("ts") or "")
        if not ts or ts in before:
            return
        patch: dict[str, Any] = {"slot": slot.key, "ts": ts}
        if isinstance(meta.get("mid"), str) and meta["mid"]:
            patch["mid"] = meta["mid"]
        if title:
            row["content"] = patch["content"] = tool_row("call", title)
            slot.invalidate_source_links()
        if meta_patch:
            meta.update(meta_patch)
            patch["meta"] = dict(meta_patch)
        slot._dirty = True
        try:
            state.broadcast_ws("chat_message_update", patch)
        except Exception:
            # The stored row is refined; a client reconciles from slot detail on
            # its next fetch.
            logger.debug("approved-call refinement broadcast failed", exc_info=True)
        return


def _stamp_recorded_call_row(state: Any, slot: Any, tcid: str) -> None:
    """Stamp ``FILE_CHANGE_RECORDED_META`` on call *tcid*'s ``Tool:`` row, stored and live.

    Only that row draws the diff card. An approval for the same call appends its
    own row later, and the refinement's ``tool_call_id`` patch lands on the
    newest match, so the stamp is written to the call row by its ``ts`` instead.
    """
    for row in reversed(slot.messages):
        meta = row.get("meta") if row.get("role") == "tool" else None
        if not isinstance(meta, dict) or meta.get("tool_call_id") != tcid:
            continue
        if tool_row_kind(row.get("content", "") or "") != "call":
            continue
        if meta.get(FILE_CHANGE_RECORDED_META) is True:
            return
        meta[FILE_CHANGE_RECORDED_META] = True
        slot._dirty = True
        ts = str(row.get("ts") or "")
        if not ts:
            return
        patch: dict[str, Any] = {
            "slot": slot.key,
            "ts": ts,
            "meta": {FILE_CHANGE_RECORDED_META: True},
        }
        if isinstance(meta.get("mid"), str) and meta["mid"]:
            patch["mid"] = meta["mid"]
        try:
            state.broadcast_ws("chat_message_update", patch)
        except Exception:
            # The stored row is stamped; a client reconciles from slot detail
            # on its next fetch.
            logger.debug("recorded-write stamp broadcast failed", exc_info=True)
        return


def _tool_call_ws_payload(event: "LLMEvent") -> dict[str, str | bool]:
    """Build the live dashboard payload for a tool invocation.

    ``is_shell`` is intentionally an explicit capability signal rather than a
    frontend guess based on the tool title. Shell commands usually have no
    trustworthy total, so the dashboard can render an indeterminate status
    today while future tools can add a real progress mode without changing the
    tool-card data flow.
    """
    title, _ = redact_exfiltration_urls(event.title)
    title, _ = redact_credentials(title)
    kind, _ = redact_exfiltration_urls(event.tool_kind)
    kind, _ = redact_credentials(kind)
    return {
        "slot": "",  # Filled by the caller because it belongs to the session.
        "tool": title,
        "kind": kind,
        "is_shell": event.is_shell,
        "tool_call_id": _redact_tool_field(event.tool_call_id),
        "purpose": _redact_tool_field(event.tool_purpose, limit=_MAX_TOOL_PURPOSE),
        "input_preview": _redact_tool_field(event.tool_input),
        **_tool_identity_fields(event),
    }


def _mirror_task_label(event: Any, call: Any = None) -> str:
    """The Slack mirror's task-step label for a tool call with no purpose line.

    The same derivation the dashboard transcript's rows and the channel task
    labels render (``tool_call_title``, the Python half of
    ``toolCallTitle.ts``), so a step reads "Git status" or "Wait" rather than
    the raw ``@server/tool`` id. Falls back to the transport title only when
    the derivation has nothing at all. For a ``tool_call_update`` *event*,
    *call* is the ``tool_call`` it refines: an update need not repeat the
    call's title, kind or identity, so those fall back to the call's.
    """
    call = call or event
    derived = derive_tool_call_title(
        title=event.title or call.title or "",
        kind=event.tool_kind or call.tool_kind or "",
        raw_input=event.tool_input or "",
        is_shell=bool(event.is_shell or call.is_shell),
        tool_name=event.tool_name or call.tool_name or "",
        mcp_server=event.mcp_server_name or call.mcp_server_name or "",
    )
    return derived.title or event.title or call.title or ""


def _mirror_step_title(event: Any, call: Any = None, cwd: str = "") -> str:
    """The redacted, cut title the Slack mirror gives a tool call's step.

    Scrubbed as the channel renderer scrubs its step labels (``slack_step_label``,
    relative to the session's *cwd*): a thread is read by the whole channel.
    """
    title = slack_step_label(event.tool_purpose or _mirror_task_label(event, call), cwd)
    # The thread's task title is a channel post: it never stands down
    # with the turn's CHAT seam.
    with redaction_seams.output_seam(redaction_seams.CHANNELS):
        title, _ = redact_exfiltration_urls(title)
        title, _ = redact_credentials(title)
    # Slack shows a collapsed step's title on one line: the same cut the channel
    # renderer gives its card titles (first line, word boundary, ``…``), taken
    # after redaction so the cut never leaves a partial key the redactor
    # cannot match.
    return format_raw_command(title)


async def _refine_mirror_step(turn: _ChatTurn, event: Any) -> None:
    """Rename the mirror's open step with the title a ``tool_call_update`` refines.

    Only on a backend whose capabilities say ``refines_tool_call_titles``, only
    for the call the open step shows, and only while no purpose line titles it,
    as the channel task cards rename theirs (``_AnswerStream.on_tool_title``).
    Unlike those cards, a purpose line the update carries titles the step and
    ends its renaming, as it does the dashboard row. The step takes the title in
    place under its task id; an unchanged title sends nothing.
    """
    if turn._mirror_reply_only or not capabilities_of(turn.client).refines_tool_call_titles:
        return
    call = turn._mirror_refinable_call
    if call is None or not event.tool_call_id or event.tool_call_id != call.tool_call_id:
        return
    state = turn.state
    slot = turn.slot
    if not (turn._mirror_active_task and turn._mirror_stream_ts and state.slack_client):
        return
    # Fenced as the step's first append is: a refinement is published too.
    publishes = not cross_surface_withheld(state, slot) and not slack_publication_withheld(
        state, slot, turn._mirror_chan, turn._mirror_thread
    )
    if not publishes:
        return
    if not (event.title or event.tool_purpose or event.tool_input):
        # Nothing to title from: deriving off the stored first frame alone would
        # roll a step already renamed back to that frame's stub.
        return
    title = _mirror_step_title(event, call, _client_cwd(turn.client))
    if not title or title == turn._mirror_active_task_title:
        return
    _mirror_active_task_title = title
    turn._mirror_active_task_title = _mirror_active_task_title
    if event.tool_purpose:
        turn._mirror_refinable_call = None
    async with turn._mirror_stream_lock:
        # A renewal under way moves the step: the rename follows it to the stream it opens.
        if not turn._mirror_stream_ts:
            return
        try:
            await state.slack_client.append_task(
                turn._mirror_chan,
                turn._mirror_stream_ts,
                turn._mirror_active_task,
                _mirror_active_task_title,
                "in_progress",
            )
        except Exception:
            logger.debug("Mirror tool task rename failed", exc_info=True)


def _may_repeat_quiet_end(turn: _ChatTurn, tcid: str) -> bool:
    # A person can step in between the announcement and the tool's result.
    return (
        turn._terminal_directive_applied
        and tcid not in turn._native_child_tc
        and not turn._person_steered_turn
        and not person_pending_steers(turn.slot)
    )


def _note_directive_frame(turn: _ChatTurn, event: LLMEvent, *, initial: bool) -> str:
    """Keep the directive selector even while its call has no row.

    Only the initial trusted core pair admits a marker. A wire title or a
    later Claude stamp can select a parked record, never grant that trust.
    """
    tcid = event.tool_call_id
    server, name = event.mcp_server_name or "", event.tool_name or ""
    stamp = event.claude_mcp_tool_name
    if initial:
        # A reused call id must not inherit a previous call's selector or trust.
        turn._pending_dir_for_digest.pop(tcid, None)
        turn._pending_input_digest.pop(tcid, None)
        trusted = session_directive.directive_tool_for(server, name)
        if trusted:
            turn._pending_dir_tool[tcid] = trusted
        else:
            turn._pending_dir_tool.pop(tcid, None)
            turn._seen_tool_identity[tcid] = (server, name)
    selectors = turn._pending_dir_for_digest
    tool = selectors.get(tcid, "")
    if tcid not in selectors or (stamp and tcid not in turn._pending_dir_tool):
        resolved = session_directive.directive_tool_from_call(
            server, name, event.wire_title or "", claude_mcp_tool_name=stamp
        )
        if tool != resolved:
            turn._pending_input_digest.pop(tcid, None)
        tool = resolved
        # Cache even an empty verdict for a stamped frame: it supersedes a title.
        if tool or stamp:
            selectors[tcid] = tool
    if tool and event.raw_tool_params is not None:
        # A refinement can carry the first complete input.
        turn._pending_input_digest[tcid] = session_directive.event_input_digest(
            tool, event.raw_tool_params, server, name
        )
    return tool


def _unnamed_call(event: LLMEvent) -> bool:
    return not event.claude_mcp_tool_name and all(
        (name or "").lower() in ("", "tool") for name in (event.tool_name, event.wire_title)
    )


def _quiet_frame_input(event: LLMEvent) -> dict | None:
    if event.raw_tool_params is None and event.tool_facts:
        return event.tool_facts.raw_input
    return event.raw_tool_params


def _quiet_frame_digest(tool: str, event: LLMEvent) -> str:
    raw = _quiet_frame_input(event)
    if raw is None:
        return ""
    return session_directive.event_input_digest(tool, raw, event.mcp_server_name, event.tool_name)


# Allow the transport its cancel grace and a read poll. A provider without a
# grace timer must not keep the slot busy forever.
_QUIET_CANCEL_DRAIN_SECS = 15.0


async def _cancel_quiet_repeat(turn: _ChatTurn) -> None:
    cancel = getattr(turn.client, "cancel", None)
    if not callable(cancel):
        return
    # A failure inside cancel must never retry recovery as a person's Stop.
    signature = inspect.signature(cancel)
    try:
        signature.bind(recovery=True)
    except TypeError:
        await cancel()
    else:
        await cancel(recovery=True)


async def _drain_sibling(turn: _ChatTurn, event: LLMEvent) -> None:
    await chat_tool_data.note(turn, event)
    if event.kind == EVENT_SUBAGENT_ACTIVITY:
        await _dispatch_subagent_activity(turn, event)
    elif event.kind == EVENT_TOOL_CALL_FACTS:
        chat_tool_data.stamp(turn, event)
    else:
        await _on_tool_progress(turn, event)


async def _quiet_cancel_response(
    turn: _ChatTurn, repeat_id: str = "", repeat_tool: str = ""
) -> LLMEvent:
    """Finish open calls and answer requests while waiting for the prompt response."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _QUIET_CANCEL_DRAIN_SECS
    try:
        async with asyncio.timeout_at(deadline) as timer:
            try:
                await _cancel_quiet_repeat(turn)
            except (AcpAuthRequired, AcpProcessDied):
                raise
            except Exception:
                logger.warning("Quiet end cancel failed for %s", turn.slot.key, exc_info=True)
            last_result = ""
            async for event in turn._event_stream:
                # A terminal result retires the pending id before the same
                # wire update can supply its final title or purpose.
                refining = last_result if event.kind == EVENT_TOOL_CALL_UPDATE else ""
                last_result = ""
                if event.kind == EVENT_COMPLETE:
                    if event.stop_reason == STOP_REASON_CANCEL_UNACKED:
                        break
                    return event
                if event.kind == EVENT_ELICITATION_REQUEST:
                    await turn.client.answer_elicitation(
                        event.request_id, ELICITATION_CANCEL, None, person=False
                    )
                elif event.kind == EVENT_PERMISSION_REQUEST:
                    await _reject_after_cancel(turn, event)
                elif event.kind == EVENT_TODO_UPDATE:
                    await _on_todo_update(turn, event)
                elif event.kind in (
                    EVENT_SUBAGENT_ACTIVITY,
                    EVENT_TOOL_CALL_FACTS,
                    EVENT_TOOL_CALL_UPDATE,
                    EVENT_TOOL_RESULT,
                ):
                    _redact_tool_call_id(turn, event)
                    tcid = event.tool_call_id
                    if tcid and tcid == repeat_id:
                        # The name can arrive before the arguments. Only the
                        # digest belongs to this call, never a row or a hook.
                        if repeat_tool and (digest := _quiet_frame_digest(repeat_tool, event)):
                            turn._pending_input_digest[tcid] = digest
                    # KAS reports a child's entire call as activity. Its id
                    # never enters the parent's pending tools.
                    elif event.kind == EVENT_SUBAGENT_ACTIVITY or (
                        tcid
                        and (
                            tcid in turn._pending_tools
                            or tcid == refining
                            or (event.kind == EVENT_TOOL_CALL_FACTS and tcid in turn._tool_data)
                        )
                    ):
                        # The cancel deadline bounds the wait for the provider.
                        # It must not split a finished call from its hooks.
                        remaining = deadline - loop.time()
                        timer.reschedule(None)
                        await _drain_sibling(turn, event)
                        if event.kind == EVENT_TOOL_RESULT:
                            last_result = tcid
                        deadline = loop.time() + remaining
                        timer.reschedule(deadline)
                # An already buffered stream need never suspend for the timer.
                if loop.time() >= deadline:
                    break
    except (AcpAuthRequired, AcpProcessDied):
        raise
    except (TimeoutError, AcpError):
        logger.debug("No quiet end response for %s", turn.slot.key, exc_info=True)
    return LLMEvent(
        kind=EVENT_COMPLETE,
        stop_reason=STOP_REASON_CANCELLED,
        synthetic_completion=True,
        usage=provider_last_turn_usage(turn.client, since=turn._turn_stats0, consume=False),
    )


async def _end_repeated_terminal_directive(turn: _ChatTurn, tool: str, tcid: str) -> None:
    logger.warning(
        "Slot %s: %s was called again after the quiet end already applied; ending the turn",
        turn.slot.key,
        tool,
    )
    event = await _quiet_cancel_response(turn, tcid, tool)
    turn._quiet_repeat = True
    note_engine_end(turn, event)
    if not event.synthetic_completion:
        await chat_tool_data.note(turn, event)
    await _on_complete(turn, event)


# Only the short gap between an announcement and its name needs buffering.
# An unnamed call might need its full input for hooks and file snapshots.
_MAX_HELD_QUIET_CALLS = 8
_MAX_HELD_QUIET_FRAMES = 4
_MAX_HELD_QUIET_BYTES = 64 * 1024


def _quiet_frame_fits(event: LLMEvent) -> bool:
    """Charge nested input, diffs and hook output without serializing a second copy."""
    remaining = _MAX_HELD_QUIET_BYTES
    stack: list[Any] = [event]
    while stack:
        value = stack.pop()
        remaining -= getsizeof(value)
        if remaining < 0:
            return False
        if isinstance(value, dict):
            stack.extend(value)
            stack.extend(value.values())
        elif isinstance(value, (list, tuple, frozenset)):
            stack.extend(value)
        elif is_dataclass(value):
            stack.extend(getattr(value, field.name) for field in fields(value))
    return True


def _quiet_input_preview(event: LLMEvent) -> str:
    """Keep the note as valid JSON so the row and both hooks read the same preview."""
    raw = _quiet_frame_input(event)
    note = raw.get("note") if raw else None
    if not isinstance(note, str):
        return ""
    # Scan past the tool's own note limit so the cut cannot split a credential.
    window = note[: MAX_SHORT_STRING + SHOWN_LOOKAHEAD]
    safe = hook_tool_input({"note": window}, None)
    if not safe or not isinstance(safe.get("note"), str):
        return ""
    text = safe["note"]
    if len(text) > MAX_SHORT_STRING or len(window) < len(note):
        text = text[:MAX_SHORT_STRING] + "…"
    return json.dumps({"note": text}, ensure_ascii=False)


def _quiet_frame_to_hold(turn: _ChatTurn, tool: str, event: LLMEvent) -> LLMEvent | None:
    if _quiet_frame_fits(event):
        return event
    if tool not in TERMINAL_DIRECTIVES:
        return None
    # A long note is valid. Keep the identity and digest while child
    # ownership is pending, without retaining the unbounded input.
    if event.raw_tool_params is None and (digest := _quiet_frame_digest(tool, event)):
        turn._pending_input_digest[event.tool_call_id] = digest
    small = replace(
        event, tool_input=_quiet_input_preview(event), raw_tool_params=None, tool_facts=None
    )
    if _quiet_frame_fits(small):
        return small
    small.tool_input = ""
    return small if _quiet_frame_fits(small) else None


async def _on_tool_call(turn: _ChatTurn, event) -> None:
    """Wait for child attribution before publishing a possible repeat."""
    turn.leave_quiet_end()
    tcid = event.tool_call_id
    tool = _note_directive_frame(turn, event, initial=True) if tcid else ""
    if (
        tcid
        and _may_repeat_quiet_end(turn, tcid)
        and (tool in TERMINAL_DIRECTIVES or (not tool and _unnamed_call(event)))
        and (frame := _quiet_frame_to_hold(turn, tool, event)) is not None
    ):
        held = turn._held_quiet_calls
        if len(held) >= _MAX_HELD_QUIET_CALLS:
            await _release_quiet_call(turn, next(iter(held)))
        held[tcid] = [frame]
        return
    await _write_tool_call(turn, event)


async def _write_tool_call(turn: _ChatTurn, event) -> None:
    """Count a tool call, write its row and open its card."""
    _activity_after_terminal = turn._activity_after_terminal
    _crew_log_sid = turn._crew_log_sid
    _crew_log_turn_no = turn._crew_log_turn_no
    _mirror_active_task = turn._mirror_active_task
    _mirror_active_task_title = turn._mirror_active_task_title
    _mirror_chan = turn._mirror_chan
    _mirror_stream_ts = turn._mirror_stream_ts
    _mirror_task_counter = turn._mirror_task_counter
    _mirror_thread = turn._mirror_thread
    _native_card_output = turn._native_card_output
    _native_card_output_len = turn._native_card_output_len
    _native_tc_card = turn._native_tc_card
    _pending_tools = turn._pending_tools
    _repeat_loop = turn._repeat_loop
    _shell_tool_calls = turn._shell_tool_calls
    _tcid_collapsed = turn._tcid_collapsed
    _tcid_first_source = turn._tcid_first_source
    _turn_flushed_visible_text = turn._turn_flushed_visible_text
    _turn_tool_calls = turn._turn_tool_calls
    _turn_tool_identities = turn._turn_tool_identities
    _wt_pending_coding = turn._wt_pending_coding
    _wt_pending_dropped = turn._wt_pending_dropped
    client = turn.client
    in_tool_group = turn.in_tool_group
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    _turn_tool_calls += 1
    turn._turn_tool_calls = _turn_tool_calls
    _repeat_loop.note_call(
        event.tool_call_id,
        event.tool_name or "",
        event.tool_input,
        event.title,
        wire_title=event.wire_title or "",
    )
    if turn._terminal_directive_applied:
        _activity_after_terminal += 1
        turn._activity_after_terminal = _activity_after_terminal
    if event.is_shell and event.tool_call_id and len(_shell_tool_calls) < _MAX_TCID_SOURCES:
        _shell_tool_calls.add(event.tool_call_id)
    if event.tool_call_id:
        if is_coding_event(
            event.tool_name or "",
            event.tool_kind or "",
            bool(event.is_shell),
            event.mcp_server_name or "",
        ):
            # Retain only ids that the turn's shared identity tracker
            # still proves name one call. Its first-source map is
            # already capped at `_MAX_TCID_SOURCES`, so this set stays
            # within the same bound without an independent admission
            # cap. A key omitted by that cap is tallied; a collapsed
            # key is withheld as ambiguous rather than misreported as
            # a cap drop.
            _wt_key = _tcid_identity_key(event.tool_call_id)
            if _wt_key and _wt_key in _tcid_first_source and _wt_key not in _tcid_collapsed:
                _wt_pending_coding.add(_wt_key)
            elif _wt_key and _wt_key not in _tcid_first_source:
                _wt_pending_dropped += 1
                turn._wt_pending_dropped = _wt_pending_dropped
    _turn_tool_identities.append(
        (
            event.tool_call_id or "",
            event.mcp_server_name or "",
            event.tool_name or "",
            event.tool_identity_trusted is True,
        )
    )
    # Flush pre-tool text silently (no broadcast) so it persists,
    # but keep the streaming message in place for correct tool ordering.
    # The call does not end the reply, so the run the wire redactor
    # still withholds waits for the text after it (_cut_segment).
    if not in_tool_group and turn.assistant_text:
        _open_construct = open_construct_at_end(turn.assistant_text)
        if _open_construct:
            turn._deferred_cut_text = turn.assistant_text
            logger.debug(
                "segment cut deferred on %s — %s still open",
                slot.key,
                _open_construct,
            )
        else:
            _cut_segment(turn, broadcast=False)
            _turn_flushed_visible_text = True
            turn._turn_flushed_visible_text = _turn_flushed_visible_text
    # AFTER the flush, because seq is the order a reader folds on and
    # the model narrating before it calls a tool is the common case:
    # `_flush_segment` is what appends this turn's `message/sent`, so
    # emitting the call first put the tool ahead of the text that
    # preceded it and a fold would read the narration as the call's
    # result.
    crew_log_emit.on_tool_called(
        _crew_log_sid,
        _crew_log_turn_no,
        name=event.tool_name or "",
        server=event.mcp_server_name or "",
        kind=event.tool_kind or "",
        call_id=event.tool_call_id or "",
        # Digested to a hash and a size, never recorded: that answers
        # "same arguments as last time" and "how big was it" without
        # the crew log becoming where a shell command's secrets land.
        # This is the already-redacted display string, so a value the
        # user could not see is not hashed into a durable file either.
        args=event.tool_input or "",
    )
    in_tool_group = True
    turn.in_tool_group = in_tool_group
    _turn_emitted = True  # tool side effect — transient retry now unsafe
    turn._turn_emitted = _turn_emitted
    await _report_consumed(turn, irreversible=True)
    # Broadcast for real-time visibility and persist
    _tool_payload = _tool_call_ws_payload(event)
    _tool_payload["slot"] = slot.key
    # Snapshot file BEFORE write tools execute. Accumulates per-turn,
    # flushed to assistant message meta in _flush_file_changes on turn end.
    # Prefer the in-band diff_old_text from the ACP content block
    # (authoritative) over a disk read which races with the write.
    # Offloaded: strReplace reconstruction reads the file from
    # disk, and a slow/hung filesystem must not stall the loop.
    if runtime_fabric_on():
        from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only
    _file_snapshots = (
        []
        if runtime_fabric_on() and tool_rows_fabric.writes_no_file(event)
        else await asyncio.to_thread(_snapshot_tool_writes, event, _client_cwd(client))
    )
    for _file_snapshot in _file_snapshots:
        _record_turn_snapshot(
            slot,
            _file_snapshot,
            _tcid_identity_key(getattr(event, "tool_call_id", None)),
        )
    state.broadcast_ws(
        "tool_call",
        _tool_payload,
    )
    # A proposed call is not an executed touch. Snapshot only raw
    # strings here; the terminal result releases them to the walker.
    _git_repo_touches.note_tool_call(
        slot,
        event.raw_tool_params,
        tool_call_id=event.tool_call_id or "",
        background_tasks=getattr(state, "_background_tasks", None),
        tool_kind=event.tool_kind or "",
        diff_path=event.diff_path or "",
        is_shell=bool(event.is_shell),
    )
    _tool_row_meta: dict[str, Any] | None = _tool_meta(event)
    if _file_snapshots:
        # The turn's changed-files card records this write, so the
        # dashboard may fold the row's diff card (rfc-fold-recorded-edit-cards).
        _tool_row_meta = {**(_tool_row_meta or {}), FILE_CHANGE_RECORDED_META: True}
    slot.append(
        "tool", tool_row("call", str(_tool_payload["tool"])), "msg msg-tool", meta=_tool_row_meta
    )
    _note_turn_tool_rows(turn)
    _sel_title = _redact_display_text(event.title)
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=_sel_title,
        tool_kind=event.tool_kind,
        outcome="invoked",
    )
    _note_sel_tool_label(turn, event.tool_call_id, _sel_title, event.tool_kind or "")
    # AskUserQuestion: validate, then post through the server-side
    # owner so the card carries a ``card_id`` and retires with the
    # next user row / consumed steer like every other question card.
    if event.title == "AskUserQuestion" and event.tool_input:
        await _post_native_question_card(state, slot.key, event.tool_input)
    # Fire PreToolUse hooks for auto-approved tools.
    # NOTE: For EVENT_TOOL_CALL, hooks are informational only - the tool
    # is already running (auto-approved by kiro-cli). Hook results cannot
    # block execution. Hook scripts can log, audit, or trigger side effects.
    _raw = event.title or ""
    if _raw.startswith("Running: "):
        _raw = _raw[9:]
    if event.tool_call_id:
        _pending_tools[event.tool_call_id] = _raw
        # Written every time, so a reused id never keeps the names an earlier
        # call earned; its permission request may name it further.
        _post_identity = post_tool_identity(client, event, is_shell=bool(event.is_shell))
        if _post_identity is None:
            turn._pending_tool_ids.pop(event.tool_call_id, None)
        else:
            turn._pending_tool_ids[event.tool_call_id] = _post_identity
        # Fired below or not, the PreToolUse input; its permission request may replace it.
        keep_post_tool_input(turn._pending_tool_inputs, event)
        from kiro_crew import undelivered_call_watch
        from kiro_crew.dashboard import session_send_receipts

        session_send_receipts.note_call(turn._send_receipt_selectors, event, initial=True)
        if turn._undelivered_watch is None:
            turn._undelivered_watch = undelivered_call_watch.UndeliveredCallWatch(
                session_key or "", turn.client
            )
        turn._undelivered_watch.on_call(event)
    # If this tool call belongs to a native sub-agent (mapped via
    # _kiro.dev/session/update), stream it onto that sub-agent's card.
    _nat_card = _native_tc_card.get(event.tool_call_id) if event.tool_call_id else None
    if _nat_card:
        _ntool, _ = redact_exfiltration_urls(_raw or event.title or "")
        _ntool, _ = redact_credentials(_ntool)
        _ntool = _ntool[:80]
        _native_card_output_len[_nat_card] = _append_native_output(
            _native_card_output.setdefault(_nat_card, []),
            f"\u2192 {_ntool}\n",
            _native_card_output_len.get(_nat_card, 0),
        )
        state.broadcast_ws(
            "subagent_chunk",
            {"id": _nat_card, "slot": slot.key, "text": f"\u2192 {_ntool}\n"},
        )
    # Where Crew fires the spec's hooks, every call a PreToolUse hook
    # covers comes back as a permission request (the projection
    # withholds its auto-approval) and KAS sends this frame first, so
    # the permission request is where the hooks run; firing here too
    # would run each twice.
    if not capabilities_of(client).crew_fires_spec_hooks:
        await fire_tool_hooks(
            state._hook_store,
            event.title,
            event.tool_input,
            session_model=hook_session_model(client, in_prompt=True),
            # A bot- or folder-scoped hook names its caller from this key.
            session_key=session_key or None,
            raw_tool_params=getattr(event, "raw_tool_params", None),
        )
    # Mirror tool call to linked Slack stream. Fenced like the reply
    # legs: a tool's purpose line is the peer's steer showing through in
    # what the model chose to do next, published to a thread whose owner
    # is resolved live. The check is a dict emptiness test on the
    # overwhelming majority of turns -- `cross_surface_withheld` returns
    # before probing anything when no peer steer is recorded -- so paying
    # it per event costs nothing on a turn nobody interfered with. The
    # stream's destination is the thread cached at turn start, judged
    # as the room it is beside the live comparison. A Bot's Heartbeat wake
    # (``_mirror_reply_only``) opens no stream: the thread gets only its reply.
    _mirror_paused_in_wait = False
    if _mirror_chan and _mirror_thread and not state.slack_client and not turn._mirror_reply_only:
        # A reconnect took the client: wait for it, then re-read the pause as turn start does.
        await wait_for_slack_reconnect(state)
        _mirror_paused_in_wait = slack_mirror_is_paused(state, session_key)
    if (
        _mirror_chan
        and _mirror_thread
        and state.slack_client
        and not _mirror_paused_in_wait
        and not turn._mirror_reply_only
        and not cross_surface_withheld(state, slot)
        and not slack_publication_withheld(state, slot, _mirror_chan, _mirror_thread)
    ):
        async with turn._mirror_stream_lock:
            # The renewal timer may have replaced the stream since the turn read it.
            _mirror_stream_ts = turn._mirror_stream_ts
            _mirror_active_task = turn._mirror_active_task
            try:
                if not turn._mirror_stream_tried:
                    # First mirrored tool: the task stream takes over from
                    # the "Thinking…" placeholder, whose line would
                    # otherwise sit above the plan's own header for good.
                    turn._mirror_stream_tried = True
                    # Top-level (``None``) for a code channel's own session. The
                    # owner is the recipient: the only person the gateway answers
                    # on Slack, and an org-wide install refuses a stream naming nobody.
                    # The count is read before the request: a message that lands
                    # while Slack opens the stream is below it.
                    _noted = messages_noted()
                    _mirror_stream_ts = (
                        await state.slack_client.start_stream(
                            _mirror_chan,
                            turn._mirror_post_ts or "",
                            user_id=state.owner_id or None,
                        )
                        or ""
                    )
                    turn._mirror_stream_ts = _mirror_stream_ts
                    _note_mirror_stream_opened(turn, _noted)
                    if _mirror_stream_ts:
                        # Slack ends it 10 minutes on, whether or not a tool call comes.
                        _arm_mirror_stream_renewal(turn)
                        turn._mirror_thinking_ts = await _retire_mirror_thinking(
                            state.slack_client, _mirror_chan, turn._mirror_thinking_ts
                        )
            except Exception:
                logger.debug("Mirror task stream start failed", exc_info=True)
            if _mirror_stream_ts and message_landed_since(
                _mirror_chan, turn._mirror_post_ts, turn._mirror_stream_messages_noted
            ):
                # A person wrote in the thread below the step list, so this step and
                # the ones after it are drawn under their message.
                _mirror_stream_ts, _moved_noted = await _move_mirror_stream(
                    state.slack_client,
                    _mirror_chan,
                    turn._mirror_post_ts or "",
                    state.owner_id or None,
                    _mirror_stream_ts,
                    (_mirror_active_task, _mirror_active_task_title),
                )
                turn._mirror_stream_ts = _mirror_stream_ts
                _note_mirror_stream_opened(turn, _moved_noted)
                _mirror_active_task = ""
                turn._mirror_active_task = _mirror_active_task
                turn._mirror_refinable_call = None
            if _mirror_stream_ts:
                try:
                    if _mirror_active_task:
                        await state.slack_client.append_task(
                            _mirror_chan,
                            _mirror_stream_ts,
                            _mirror_active_task,
                            _mirror_active_task_title,
                            "complete",
                        )
                    _mirror_task_counter += 1
                    turn._mirror_task_counter = _mirror_task_counter
                    _mirror_active_task = f"tool_{_mirror_task_counter}"
                    turn._mirror_active_task = _mirror_active_task
                    _task_title = _mirror_step_title(event, cwd=_client_cwd(client))
                    _mirror_active_task_title = _task_title
                    turn._mirror_active_task_title = _mirror_active_task_title
                    turn._mirror_refinable_call = None if event.tool_purpose else event
                    await state.slack_client.append_task(
                        _mirror_chan,
                        _mirror_stream_ts,
                        _mirror_active_task,
                        _task_title,
                        "in_progress",
                    )
                except Exception:
                    logger.debug("Mirror tool task failed", exc_info=True)


async def _on_tool_call_update(turn: _ChatTurn, event) -> None:
    """An update to a tool call already on the turn."""
    _failed_write_calls = turn._failed_write_calls
    _pending_tools = turn._pending_tools
    _repeat_loop = turn._repeat_loop
    _shell_tool_calls = turn._shell_tool_calls
    _tcid_collapsed = turn._tcid_collapsed
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    if event.is_shell and event.tool_call_id and len(_shell_tool_calls) < _MAX_TCID_SOURCES:
        _shell_tool_calls.add(event.tool_call_id)
    # claude-agent-acp emits an initial `tool_call` with empty
    # input (title falls back to generic name like "Terminal" or
    # "grep") followed by a `tool_call_update` carrying the
    # populated rawInput and a refined title from the upstream
    # `toolInfoFromToolUse`.  Patch the existing pill (toolLog)
    # and the persisted message in place by tool_call_id so the
    # user sees the actual command rather than the stub.
    if not event.tool_call_id:
        return None
    if event.tool_input:
        _repeat_loop.note_call(
            event.tool_call_id,
            event.tool_name or "",
            event.tool_input,
            event.title,
            wire_title=event.wire_title or "",
        )
    from kiro_crew.dashboard import session_send_receipts

    session_send_receipts.note_call(turn._send_receipt_selectors, event, initial=False)
    try:
        _tcid_upd = _redact_tool_field(event.tool_call_id)
        _title_upd = ""
        if event.title:
            _title_upd, _ = redact_exfiltration_urls(event.title)
            _title_upd, _ = redact_credentials(_title_upd)
        _kind_upd = ""
        if event.tool_kind:
            _kind_upd, _ = redact_exfiltration_urls(event.tool_kind)
            _kind_upd, _ = redact_credentials(_kind_upd)
        _input_upd = _redact_tool_field(event.tool_input) if event.tool_input else ""
        _purpose_upd = (
            _redact_tool_field(event.tool_purpose, limit=_MAX_TOOL_PURPOSE)
            if event.tool_purpose
            else ""
        )
        # Snapshot file BEFORE the write tool actually executes.
        # Initial tool_call had empty rawInput so no snapshot was
        # taken there; this is the first event with the file path.
        # Prefer the in-band diff_old_text from the ACP content
        # block (authoritative) over a disk read which races with
        # the write. Offloaded: reconstruction reads from disk and
        # a slow/hung filesystem must not stall the loop.
        if runtime_fabric_on():
            from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only
        _file_snapshots_upd = (
            []
            if runtime_fabric_on() and tool_rows_fabric.writes_no_file(event)
            else await asyncio.to_thread(_snapshot_tool_writes, event, _client_cwd(turn.client))
        )
        for _file_snapshot_upd in _file_snapshots_upd:
            _record_turn_snapshot(
                slot,
                _file_snapshot_upd,
                _tcid_identity_key(getattr(event, "tool_call_id", None)),
            )
        if _file_snapshots_upd:
            # A refinement can follow its failed result, even as the
            # call's first snapshot: claim no diff, while the id still
            # names one call.
            _refined_writer = _tcid_identity_key(event.tool_call_id)
            if _refined_writer in _failed_write_calls and _refined_writer not in _tcid_collapsed:
                _refined_failed = _failed_write_entries(slot, _refined_writer)
                for _held in _refined_failed:
                    _held["unverified_write"] = True
                # kiro-cli v3 sends a failed call's whole-file block after its result.
                await _settle_unwritten(slot, _refined_failed)
        # Refresh the toolLog entry (sseToolActivity merges by id).
        state.broadcast_ws(
            "tool_call",
            {
                "slot": slot.key,
                "tool": _title_upd,
                "kind": _kind_upd,
                "tool_call_id": _tcid_upd,
                "input_preview": _input_upd,
                # The update is the event that supplies the real
                # shell title/input, so it must carry the same
                # capability signal as the initial tool_call.
                "is_shell": event.is_shell,
                "is_update": True,
                # Omitted rather than sent empty: consumers merge a
                # refinement field-by-field and read an absent
                # `purpose` as "keep what the initial tool_call
                # supplied", so an empty value would blank a good
                # purpose (the session list's running-status line).
                **({"purpose": _purpose_upd} if _purpose_upd else {}),
                **_tool_identity_fields(event),
            },
        )
        # The refinement may supply the first path (Claude streams
        # empty input first). Retain it until successful completion.
        _git_repo_touches.note_tool_call(
            slot,
            event.raw_tool_params,
            tool_call_id=event.tool_call_id,
            background_tasks=getattr(state, "_background_tasks", None),
            tool_kind=event.tool_kind or "",
            diff_path=event.diff_path or "",
            is_shell=bool(event.is_shell),
        )
        # Update the audit log so the SEL trail captures the
        # refined title/kind, not just the "Terminal"/"grep" stub
        # logged at the initial EVENT_TOOL_CALL. Backends re-send the
        # same title on most updates, so only a change is logged.
        if _note_sel_tool_label(turn, event.tool_call_id, _title_upd, _kind_upd):
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=_title_upd,
                tool_kind=_kind_upd,
                outcome="refined",
            )
        # Patch the persisted tool message in place so its content
        # shows the refined title and meta carries the populated
        # input.  Walk in reverse and break on the first match —
        # auto-approved tools may have a later "Approved: {title}" entry
        # with the same tool_call_id, and we don't want to
        # overwrite that post-approval marker. Preserve whatever
        # lead (Tool:/Approved:/Refused:) the existing message has.
        # When that match is an approval row, the drawn Tool: row is
        # refined too (_refine_approved_call_row).
        _meta_patch: dict[str, str] = {}
        if _input_upd:
            _meta_patch["input"] = _input_upd
        # A refinement is the only event carrying the purpose when the
        # initial tool_call streamed an empty rawInput, so the patch has
        # to reach the PERSISTED meta too: _tool_meta() wrote "" there,
        # and the reloaded transcript reads meta.purpose (ToolCallLine),
        # so a live-only fix would lose the purpose on the next reload.
        if _purpose_upd:
            _meta_patch["purpose"] = _purpose_upd
        _patched = False
        _patched_content: str | None = None
        _patched_approval = False
        for m in reversed(slot.messages):
            if m.get("role") != "tool":
                continue
            if m.get("meta", {}).get("tool_call_id") != _tcid_upd:
                continue
            _patched_approval = tool_row_kind(m.get("content", "") or "") == "approved"
            if _title_upd:
                _refined = _refined_tool_row_content(m.get("content", "") or "", _title_upd)
                # None == a refusal row: keep its reason (see the
                # helper). Meta patches below still apply; only the
                # content rewrite is skipped.
                if _refined is not None:
                    _patched_content = _refined
                    m["content"] = _patched_content
                    slot.invalidate_source_links()
            if _meta_patch:
                m_meta = m.setdefault("meta", {})
                m_meta.update(_meta_patch)
            _patched = True
            break
        if _patched:
            slot._dirty = True
            state.broadcast_ws(
                "chat_message_update",
                {
                    "slot": slot.key,
                    "tool_call_id": _tcid_upd,
                    **({"content": _patched_content} if _patched_content else {}),
                    **({"meta": _meta_patch} if _meta_patch else {}),
                },
            )
        if _patched_approval and (_title_upd or _meta_patch):
            _refine_approved_call_row(
                state, slot, _tcid_upd, _title_upd, _meta_patch, turn._rows_before_turn
            )
        # A refinement is often the first event naming the file, so its
        # snapshot is the one that lets the call row's diff card fold.
        if _file_snapshots_upd:
            _stamp_recorded_call_row(state, slot, _tcid_upd)
        # Update _pending_tools so PostToolUse hooks see the
        # refined name (e.g. "ls /tmp") instead of the stub
        # ("Terminal").  Strip the "Running: " prefix to match
        # the EVENT_TOOL_CALL handler's normalization — hooks
        # match by tool name and would miss otherwise.
        if event.title and event.tool_call_id in _pending_tools:
            _refined_name = event.title
            if _refined_name.startswith("Running: "):
                _refined_name = _refined_name[9:]
            _pending_tools[event.tool_call_id] = _refined_name
        # The linked Slack thread's step follows the row it mirrors.
        await _refine_mirror_step(turn, event)
    except Exception:
        logger.warning(
            "EVENT_TOOL_CALL_UPDATE handler failed for tool_call_id=%s",
            event.tool_call_id,
            exc_info=True,
        )

"""The checks a chat permission request passes after policy: PreToolUse, then lessons.

``_pre_tool_hooks_refused`` fires PreToolUse for an auto-approve rung unless the hook
gate already did, then runs ``_lesson_triggers_advise``. The hook gate runs the
lesson check itself and sets ``_pre_tool_hooks_fired``, so one request is checked once.
The lessons come from the memory store the session is bound to, the same store
``PUT /api/lessons/trigger`` writes for that session.

``_pre_tool_hook_note`` reads the note a PreToolUse hook that exited 0 may leave for
the model, and ``_steer_pre_tool_hook_notes`` steers a call's notes into the turn once
the call is approved.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from kiro_crew.constants import HOOK_DENY_REASON_MAX_CHARS
from kiro_crew.dashboard.deny_override import as_it_came
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, hook_tool_input

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _reject_hook_blocked,
        _reject_hook_error,
        _steer_repeat_loop_notice,
    )
    from kiro_crew.dashboard.chat_turn.tool_approval import _pre_tool_hooks_should_block
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _fire


#: A forged opener or closer of the block a hook note is steered in, in any case and
#: spacing: the note is the hook's text, so it must not close its own block early.
_HOOK_NOTE_MARKER = re.compile(r"\[\s*(?:end\s+(?:of\s+)?)?hook\s+context\s*:?\s*\]", re.IGNORECASE)


def _pre_tool_hook_note(stdout: str) -> str:
    """The note a PreToolUse hook that exited 0 left for the model, or "".

    Only ``{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
    "<text>"}}`` counts, Claude Code's shape. Every other key, ``permissionDecision``
    and ``decision`` included, is ignored: a note is never a verdict, so it cannot
    allow, approve or deny a call. Any other stdout gives no note, as before.
    """
    try:
        answer = json.loads(stdout)
    except (ValueError, RecursionError):
        # Nesting past the decoder's limit is no note either: the exit code alone
        # decides the call, so a hook's diagnostic JSON can never refuse it.
        return ""
    spec = answer.get("hookSpecificOutput") if isinstance(answer, dict) else None
    if not isinstance(spec, dict) or spec.get("hookEventName") != HOOK_EVENT_PRE_TOOL_USE:
        return ""
    note = spec.get("additionalContext")
    if not isinstance(note, str):
        return ""
    # The stdout was redacted as encoded JSON; decoding can rebuild a credential its
    # escapes hid (``\u0067hp_...``), so the decoded note is redacted again.
    from kiro_crew.platform.context import redact_via_context

    return redact_via_context(note).strip()


#: The note a hook gets when its stdout was clipped mid-note, by the 64 KiB stream cap
#: or by its spec's ``max_output_size``: the clipped JSON does not decode, so the model
#: and the feed are told the note was cut. It names no size, since either limit cuts.
_CUT_HOOK_NOTE = (
    "This hook left a note, but its output passed this hook's output limit and"
    " was cut, so the note could not be read."
)


def _pre_tool_hook_note_cut(stdout: str) -> bool:
    """Whether *stdout* is a note in Claude Code's shape that an output limit clipped.

    ``run_script_hook`` ends stdout clipped by the stream cap or by ``max_output_size``
    with ``_HOOK_TRUNCATION_MARKER``; a clipped note does not decode, so
    ``_pre_tool_hook_note`` gives "" for it.
    """
    from kiro_crew.hooks import _HOOK_TRUNCATION_MARKER

    return (
        stdout.endswith(_HOOK_TRUNCATION_MARKER.strip())
        and '"hookSpecificOutput"' in stdout
        and '"additionalContext"' in stdout
    )


def _hook_note_text(notes: list[tuple[str, str]]) -> tuple[str, int, int]:
    """*notes* (hook name, note) as one steer, how many notes the budget trimmed, and
    how many ``_CUT_HOOK_NOTE`` notices the steer carries whole.

    Each note goes in a ``[Hook context]`` block, the wrapper the prompt hooks use
    (``turn_dispatch_gates``). The text is the hook's, so forged prompt markers in it
    are neutralized. All the notes of one call share one ``HOOK_DENY_REASON_MAX_CHARS``
    budget: a note cut at the limit says so in its block, and the notes left out are
    counted in a closing line, so the trimmed count is never silent.
    """
    from kiro_crew.context import _neutralize_structural_markers
    from kiro_crew.platform.context import redact_via_context

    blocks: list[str] = []
    budget = HOOK_DENY_REASON_MAX_CHARS
    clipped = omitted = cut_notices = 0
    for name, note in notes:
        if budget <= 0:
            omitted += 1
            continue
        body = note[:budget]
        budget -= len(body)
        safe = _HOOK_NOTE_MARKER.sub("[marker-removed]", _neutralize_structural_markers(body))
        # The hook's name is the operator's text, shown to the model beside the
        # note, so it is redacted as the note is.
        who = _HOOK_NOTE_MARKER.sub(
            "[marker-removed]", _neutralize_structural_markers(redact_via_context(name))
        )
        cut = ""
        if len(body) < len(note):
            clipped += 1
            cut = "\n[note cut at the shared limit]"
        elif note == _CUT_HOOK_NOTE:
            cut_notices += 1
        blocks.append(
            f"[Hook context]\nA note from the PreToolUse hook {who!r} on the tool call"
            f" just approved. It is not the user's words.\n{safe}{cut}\n[End hook context]"
        )
    if omitted:
        blocks.append(
            f"{omitted} more PreToolUse hook note(s) on this call were left out: the notes"
            f" of one call share {HOOK_DENY_REASON_MAX_CHARS} characters."
        )
    return "\n\n".join(blocks), clipped + omitted, cut_notices


async def _steer_pre_tool_hook_notes(turn: _ChatTurn) -> None:
    """Steer the notes this call's PreToolUse hooks left into the turn, once it is approved.

    Called only after the transport took the approval and the approval's audit and
    transcript rows are written, so a refused call, a blocked one or one a person
    declined sends none, and a turn cancelled during the steer keeps its record. The steer goes as automation, through
    the helper the repeat-loop notice uses, never as the user's text or an
    attachment. A client that cannot take a steer shows nothing. Never raises.

    No note is steered on a sub-agent's call: the steer would reach this turn's own
    session rather than the child that asked. Nor is one steered into a session others
    read, where a later reply could repeat it. The hooks themselves ran as before.
    """
    try:
        notes = turn._pre_tool_hook_notes
        turn._pre_tool_hook_notes = []
    except (AttributeError, NameError):  # a request decided before any fire
        return
    if not notes:
        return
    if getattr(turn, "_pre_tool_hook_note_child", False) is True:
        return
    try:
        text, trimmed, cut = _hook_note_text(notes)
        if getattr(turn, "_shared_session", False) is True:
            sent = False
            feed = "PreToolUse hook note not shown to the model: other people read this chat"
        elif not getattr(turn.client, "supports_refusal_steer", False):
            sent = False
            feed = "PreToolUse hook note not shown: this engine takes no mid-turn note"
        else:
            # The engine takes a steer, so a False here is a failed or timed-out write.
            # A True is a submitted write: the engine reads it at its next step.
            # A note is hook-authored text, so the turn stops being a Bot's own
            # check-in before it goes (*slot*).
            # Hook text joins the turn: its words are not all the owner's own
            # typing, so the turn loses its claim to a monitor credential grant.
            turn.slot._turn_direct_owner_sent = False
            sent = await _steer_repeat_loop_notice(turn.client, text, turn.slot)
            feed = "PreToolUse hook note " + (
                "submitted to the model" if sent else "could not be sent to the model"
            )
        if sent and cut:
            feed += (
                f" ({cut} cut by the hook output limit: only a notice that it was cut" " was sent)"
            )
        if sent and trimmed:
            feed += (
                f" ({trimmed} of {len(notes)} cut or left out: the notes of one call"
                f" share {HOOK_DENY_REASON_MAX_CHARS} characters)"
            )
        turn.state.broadcast_ws(
            "activity_event", {"slot": turn.slot.key, "kind": "hook", "text": feed}
        )
    except Exception:  # noqa: BLE001 - a note must never stop a tool call
        logger.debug("PreToolUse hook note not sent", exc_info=True)


def _session_lesson_store(state: Any, session_key: str) -> tuple[str, Any]:
    """The store *session_key* reads its lessons from: its name, then its vector store.

    The name is "" for the global store. The vector store is None when the session reads none.
    """
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers._shared import _get_memory, _session_memory_store
    from kiro_crew.memory_provider.chokepoints import session_route

    named = _session_memory_store(state, session_key)
    if session_route(named, session_key or None).replaces:
        return named, None
    memory = ContextBuilder.get_memory_for(memory_store=named) if named else _get_memory(state)
    return named, getattr(memory, "vector_store", None)


def _lessons_withheld(slot: Any) -> bool:
    """Whether *slot*'s session gets no trigger check: a custom agent, or lessons withheld.

    Only the built-in agent is checked: its spec is generated, so it cannot opt out of
    stored lessons the way a custom agent's ``includeCrossSessionContext`` does.
    """
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.context import _config_scoped_groups
    from kiro_crew.context_assembly.inclusion import (
        CONTEXT_GROUP_LESSONS,
        SWITCHABLE_CONTEXT_GROUPS,
    )
    from kiro_crew.session_context_scope import _withheld_of

    agent = str(getattr(slot, "agent", "") or "")
    if agent and not is_kirocrew_default_agent(agent):
        return True
    kept = frozenset(SWITCHABLE_CONTEXT_GROUPS) - _withheld_of(slot)
    scoped = _config_scoped_groups(kept)
    return CONTEXT_GROUP_LESSONS not in (kept if scoped is None else scoped)


async def _lesson_triggers_advise(turn: _ChatTurn, event: Any) -> None:
    """Check the call against lessons that carry a trigger, after hooks and policy passed.

    A matching lesson is steered into the turn as advice and the call goes on; a
    trigger never refuses or allows. A lesson whose notice is not delivered is
    unmarked, so a client that cannot take a steer does not use it up. A session
    others read is not checked: its prompt carries no lessons either.
    """
    if getattr(turn, "_shared_session", False) is True:
        return
    from kiro_crew import lesson_triggers as _lt
    from kiro_crew import lesson_triggers_runtime as _ltr

    key = str(turn.session_key or "")
    try:
        if _ltr.configured_mode() == _ltr.MODE_OFF or getattr(turn.slot, "blocks_reads", False):
            return
        if _lessons_withheld(turn.slot):
            return
        named, store = await asyncio.to_thread(_session_lesson_store, turn.state, key)
        names = _ltr.trusted_names(
            str(getattr(event, "title", "") or ""),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
        )
        tool_input = hook_tool_input(
            event.raw_tool_params,
            event.tool_input,
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
        )
    except Exception:  # noqa: BLE001 - a trigger check must never stop a tool call
        logger.debug("lesson trigger check skipped", exc_info=True)
        return
    decision = await asyncio.to_thread(_ltr.check_call, store, names, tool_input, session_key=key)
    if not decision.notice:
        return
    # The steer helper reads the client's capability; an unsent notice is unmarked.
    if await _steer_repeat_loop_notice(turn.client, decision.notice):
        await asyncio.to_thread(_stamp_trigger_notice, named)
    else:
        _lt.WARN_LEDGER.forget(key, decision.shown_keys)


def _stamp_trigger_notice(store: str) -> None:
    """Tell Dreaming that the store named *store* showed a model a lesson no receipt names.

    A trigger's notice is a steer, and a steer writes no injection receipt line, so the
    store the lesson was read from is stamped, as a pinned lesson sent mid-turn stamps
    its own. Never raises.
    """
    try:
        from kiro_crew import injection_receipts

        injection_receipts.stamp_unreceipted(store or None)
    except Exception:  # noqa: BLE001 - an observation must never stop a tool call
        logger.debug("lesson trigger notice not stamped", exc_info=True)


async def _pre_tool_hooks_refused(
    turn: _ChatTurn,
    event: Any,
    validated_tool: str,
) -> bool:
    """Fire PreToolUse for *event* unless the hook gate above already did.

    True when a hook blocked the call or failed, with the refusal already sent.
    An auto-approve rung that approves with no card calls this first, so a hook's
    BLOCKED holds there as it does on the card.
    """
    if turn._pre_tool_hooks_fired:
        return False
    try:
        pre_hook_results = await _fire(
            turn,
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name=validated_tool,
            tool_input=hook_tool_input(
                event.raw_tool_params,
                as_it_came(event).tool_input,
                mcp_server=event.mcp_server_name,
                tool_identity=event.tool_name,
            ),
            tool_id=event.harness_tool_id,
            tool_identity=event.tool_name,
            mcp_server=event.mcp_server_name,
        )
    except Exception as hook_exc:
        await _reject_hook_error(
            turn.client,
            turn.slot,
            event,
            session_key=turn.session_key,
            error=str(hook_exc),
            refusal_notices=turn._refusal_notices,
            state=turn.state,
            refusal_reasons=turn._refusal_reasons,
        )
        return True
    if _pre_tool_hooks_should_block(pre_hook_results):
        await _reject_hook_blocked(
            turn.client,
            turn.slot,
            event,
            session_key=turn.session_key,
            pre_hook_results=pre_hook_results,
            refusal_reasons=turn._refusal_reasons,
            refusal_notices=turn._refusal_notices,
            refusal_causes=turn._refusal_causes,
            turn=turn,
        )
        return True
    await _lesson_triggers_advise(turn, event)
    return False

"""Hooks for a KAS sub-agent dispatch in a dashboard chat.

The engine's parent frame for ``invoke_sub_agent`` is taken for the roster, so the call
has no ``tool_call`` event and no ``tool_result``. The session handle puts the call's
``rawInput`` on the roster event of the frame that carries it, and its ``rawOutput`` on
the event of its closing frame (``session_handle_native_children._dispatch_hook_carry``).
This module keeps the input until the call's permission request fires PreToolUse, and
fires PostToolUse once, when the call closes.

Only the dashboard turn reads the carried keys. The permission event's ``tool_input`` and
``raw_tool_params`` stay empty, so the approval card, the grants and every other loop's
hook payload are as they were.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.kas_subagent_runs import (
    DISPATCH_INPUTS_KEPT,
    DISPATCH_KEY_MAX_CHARS,
    DISPATCH_NAME_MAX_CHARS,
    input_within_bound,
    liveness_key,
)
from kiro_crew.agent_sdk.spec_hooks_post_tool import PostToolIdentity, post_tool_hook_tool_id
from kiro_crew.dashboard.engine_subagent_cards import DISPATCH_TASKS_KEPT
from kiro_crew.hook_output import SPEC_HOOK_OUTPUT_CHAR_CAP, bounded_hook_output, spec_hook_output
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, hook_tool_input
from kiro_crew.security import redact_exfiltration_urls_then_credentials
from kiro_crew.security.redaction_switch import always_scan

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _fire


#: The ids ``kas_consent_tool`` reads off a dispatch's permission request.
DISPATCH_TOOL_ID = "invoke_sub_agent"
DISPATCH_CREW_NAME = "use_subagent"
#: The name a PostToolUse hook is told for a call that raised no request.
NO_REQUEST_NAME = "Sub-agent"


@dataclass
class DispatchCall:
    """One dispatch call of the turn, by its roster key."""

    input: dict[str, Any] | None = None
    name: str | None = None
    raw_id: str | None = None
    posted: bool = False
    refused: bool = False


def _entry(turn: _ChatTurn, key: str) -> DispatchCall | None:
    call = turn._dispatch_calls.get(key)
    if call is None and len(turn._dispatch_calls) < DISPATCH_TASKS_KEPT:
        call = turn._dispatch_calls[key] = DispatchCall()
    return call


def pre_tool_input(turn: _ChatTurn, event: Any, validated_tool: str) -> dict | None:
    """The ``tool_input`` of *event*'s PreToolUse, a dispatch's carried params included."""
    key = liveness_key(event.tool_call_id)
    if key and event.tool_name == DISPATCH_CREW_NAME and event.raw_tool_params is None:
        call = _entry(turn, key)
        if call is not None:
            call.name = validated_tool[:DISPATCH_NAME_MAX_CHARS]
            raw = event.tool_call_id
            call.raw_id = (
                raw if isinstance(raw, str) and len(raw) <= DISPATCH_KEY_MAX_CHARS else None
            )
    held = turn._dispatch_calls.get(key)
    params = event.raw_tool_params
    if params is None and held is not None and event.tool_name == DISPATCH_CREW_NAME:
        params = held.input
    return hook_tool_input(params, event.tool_input)


async def note_dispatch_rows(turn: _ChatTurn, event: Any) -> None:
    """Keep each dispatch's carried input, and fire PostToolUse for each call that closed."""
    if event.runtime_global:
        return
    for row in event.subagents or []:
        key = row.get("dispatch_call") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key:
            continue
        call = turn._dispatch_calls.get(key)
        params = row.get("input")
        fresh = call is None or (call.input is None and not call.posted and not call.refused)
        if isinstance(params, dict) and fresh:
            held = sum(1 for c in turn._dispatch_calls.values() if c.input is not None)
            if held < DISPATCH_INPUTS_KEPT:
                fits = await asyncio.to_thread(input_within_bound, params)
                call = call or _entry(turn, key)
                if call is not None:
                    call.input, call.refused = (params, False) if fits else (None, True)
        if row.get("finished") is True and not (call is not None and call.posted):
            call = call or _entry(turn, key)
            if call is not None:
                call.posted, call.input = True, None
            await _fire_post(turn, call, row.get("output"))


# A named call, so the redactor guards and the posture census still count this site.
def _scanned(reply: str) -> str:
    # A hook is a sink no seam lists, so the owner's redaction-off setting does not apply.
    with always_scan():
        return redact_exfiltration_urls_then_credentials(reply)


async def _fire_post(turn: _ChatTurn, call: DispatchCall | None, reply: object) -> None:
    try:
        text = await asyncio.to_thread(_scanned, reply) if isinstance(reply, str) else ""
        identity = turn._pending_tool_ids.pop(call.raw_id, None) if call and call.raw_id else None
        if identity is None:
            tool_id = post_tool_hook_tool_id(
                turn.client, harness_tool_id=DISPATCH_TOOL_ID, is_shell=False
            )
            identity = PostToolIdentity(tool_id=tool_id, tool_identity=DISPATCH_CREW_NAME)
        await _fire(
            turn,
            HOOK_EVENT_POST_TOOL_USE,
            tool_name=(call.name if call and call.name else NO_REQUEST_NAME),
            tool_response=bounded_hook_output(text),
            extra_hooks_tool_response=spec_hook_output(
                text[:SPEC_HOOK_OUTPUT_CHAR_CAP], len(text) > SPEC_HOOK_OUTPUT_CHAR_CAP
            ),
            tool_id=(identity.tool_id or None) if identity else None,
            tool_identity=identity.tool_identity if identity else "",
            mcp_server=identity.mcp_server if identity else "",
        )
    except Exception:
        logger.debug("PostToolUse hook error on a sub-agent dispatch", exc_info=True)

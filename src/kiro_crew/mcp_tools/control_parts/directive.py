"""The session-directive emitter and the tools whose whole effect is one directive.

:func:`_emit_directive` encodes a validated directive into the tool result and publishes
the call out of band. ``nothing_to_do``, ``set_project``, ``reset_conversation``,
``chat_tag``, ``chat_rename``, ``suggest_followup`` and ``suggest_crew_mode`` validate
their arguments and return its marker; the
session-aware consumer applies the directive to its own session, so none of them resolves
a session identity. The monitoring tools emit theirs through the same function.

This module is an owner of :mod:`kiro_crew.mcp_tools.control`, which serves every name
here and stays the import path and the patch seam: a patch through it reaches this module
too (:mod:`kiro_crew._facade_mirror`). It never imports the facade.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import mcp_core, session_directive
from kiro_crew.validation import (
    CHAT_RENAME_SCHEMA,
    CHAT_TAG_SCHEMA,
    NOTHING_TO_DO_SCHEMA,
    RESET_CONVERSATION_SCHEMA,
    SECTION_MARKER_SCHEMA,
    SET_PROJECT_SCHEMA,
    SUGGEST_CREW_MODE_SCHEMA,
    SUGGEST_FOLLOWUP_SCHEMA,
    validate_tool_args,
)


def _emit_directive(kind: str, args: dict[str, Any], human: str, *, after_text: str = "") -> str:
    """Encode a validated directive AND publish it out of band; return the text.

    Two delivery paths, one each way round:

    * The MARKER in the returned text is the original path. A consumer that can
      verify the call's ``_meta.kiro`` identity (kiro-cli) decodes and applies it
      from there, exactly as before — this function changes nothing for that
      backend.
    * The out-of-band POST is the provider-neutral path. ``_post`` already carries
      ``X-Session-Key`` (and the gateway kernel-verifies that claim on the unix
      socket), so the gateway parks the payload for the RIGHT session without the
      model's tool result being trusted for anything. What travels is the CALL
      (tool name + raw arguments), never the payload: the gateway re-runs this
      tool on those arguments to derive the payload and computes the claim key
      itself, and the consumer recomputes that key from the ``tool_call``
      frame — so neither the result body's shape nor a caller-authored payload
      decides what lands. A backend that emits no ``_meta.kiro`` identity has
      no other way to reach its own control plane.

    Order matters: encode FIRST. ``encode`` refuses an oversized payload by
    returning a marker-less error string, and a refused directive must NOT be
    published — otherwise the model is told "nothing was applied" while a record
    sits waiting to apply it.

    Fail-soft on the POST, and SILENT by design. An older gateway with no such
    route, or one that is simply down, must not turn a working tool call into an
    error: the marker is already in hand and the kiro-cli path still works. There
    is no log line because this module runs as a stdio MCP server, where the
    process's own streams are the protocol channel — and because the failure that
    matters is reported at the CONSUMER, which is the side that knows whether a
    directive actually landed.

    *after_text* is added to the confirmation when the gateway answers that the
    caller's running turn has already streamed reply text (``turn_wrote_text``).
    It goes before the marker line, so the marker the consumer decodes is the one
    ``encode`` produced. No answer, or an older gateway that sends no such field,
    leaves the result as it was.
    """
    out = session_directive.encode(kind, args, human)
    # STRUCTURAL test, not a content test: encode either produced a marker or it
    # refused. Asking ``is_refusal(out)`` instead matched any payload that merely
    # CONTAINED the refusal token — so a stop whose reason quoted that token was
    # classified as a refusal, skipped the publish and the vouch, and had its real
    # marker defanged downstream, losing the stop. That is the same
    # "infer provenance from imitable content" mistake this gate exists to remove.
    if not session_directive.has_marker(out):
        return out
    # Gateway-side derivation (mcp_core.derive_directive) re-runs this very
    # handler and wants the validated payload, not a POST.
    if mcp_core.capture_directive(kind, args):
        return out
    _tool = mcp_core.current_call_name()
    if not _tool:
        # Not inside a ``_call_tool`` dispatch (a direct handler call, e.g. from a
        # test): there is no call to report, and an empty one would only be
        # refused by the gateway as not derivable.
        return out
    try:
        # The gateway is sent the CALL, not the payload: the tool's name and the
        # raw arguments it was invoked with (recorded in _call_tool before
        # validation). The gateway re-derives the payload by re-running the tool
        # and computes the claim digest itself, so a caller who can reach the
        # route controls only what the victim's own call would produce.
        reply = mcp_core._post(
            "/api/session-directive",
            {
                "tool": _tool,
                "raw_args": mcp_core.current_call_raw_args(),
            },
        )
    except Exception:
        reply = None
    if after_text and isinstance(reply, dict) and reply.get("turn_wrote_text") is True:
        out = f"{human} {after_text}{out[len(human):]}"
    # POSITIVE PROVENANCE: this is the one place a real marker is produced, so it
    # is the one place that can say so. Without it the outermost gate has to infer
    # authenticity from the bytes, which a rejection echoing a model-chosen
    # argument name can imitate.
    return session_directive.vouch(out)


#: Added to the ``nothing_to_do`` result when the turn already wrote reply text,
#: so the model reads it in its history on the next turn.
QUIET_END_AFTER_TEXT_REMINDER = (
    "The text you wrote this turn was shown to the user. A quiet end writes "
    "nothing before this call; to report something, reply in text instead of "
    "calling nothing_to_do."
)


def nothing_to_do(name: str, args: dict[str, Any]) -> str:
    """The deliberate quiet exit of a turn, as a session directive.

    Stateless like every directive: the tool validates its one optional field
    and returns a marker; the session-aware consumer (chat_runner, TurnDriver)
    applies it against ITS OWN session and records the applied directive as the
    turn's terminal output, so the empty-response recovery does not treat the
    textless end as a failed generation. No surface gate and no identity gate:
    a quiet end is meaningful on every surface (dashboard, channel, cron wake),
    and it mutates nothing a wrong identity could misdirect — a sub-agent's call
    flows through the sub-agent's own runner (and a native child's result frame
    is refused by the consumer's identity gate), so it can never end its
    parent's turn.
    """
    args = validate_tool_args(args, NOTHING_TO_DO_SCHEMA)
    note = str(args.get("note") or "").strip()
    payload: dict[str, Any] = {"note": note} if note else {}
    return _emit_directive(
        "nothing_to_do",
        payload,
        f"Quiet end requested for this turn. Reply with exactly "
        f"{session_directive.QUIET_END_TOKEN} and nothing else, and call nothing "
        "after this: the turn is over. Kiro Crew drops that token, so nobody "
        "sees it. The consumer records the quiet step; if it refuses, the "
        "normal empty-reply handling applies instead.",
        after_text=QUIET_END_AFTER_TEXT_REMINDER,
    )


#: The one wording, shared by the replies of set_project, chat_tag and
#: suggest_followup, of the turns the user-origin gate
#: (``directive_origin.user_origin_gate_admits``) refuses.
#: The model reads only the reply: the gate runs after the tool has returned.
_REFUSED_TURNS = (
    "A message from a messaging channel may be refused as well, and any other "
    "turn (a heartbeat, a goal check-in, a worker report, a monitor wake, a "
    "cron job, a sub-agent, a task run, a turn an app started, a message "
    "another session sent) is refused and changes nothing"
)


def set_project(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SET_PROJECT_SCHEMA)
    # Stateless: the session-aware consumer (chat_runner) applies the
    # project change to ITS OWN slot — no session identity resolved here.
    return _emit_directive(
        "set_project",
        {"project": args.get("path", ""), "clear": bool(args.get("clear"))},
        "Project change requested for this session. It takes effect on the "
        "next message (cold-start with the new CWD and project steering) only "
        "when a person sent this turn, the path is valid and permitted, and no "
        "background job runs in this chat (the restart would stop it). "
        f"{_REFUSED_TURNS}. An invalid or sensitive path is rejected when this "
        "turn's result is processed. Tell the person the change was requested, not "
        "done. In a dashboard chat, if the change is refused, your next turn starts "
        "with that refusal; the person may not have seen it, so tell them then. A "
        "turn without a dashboard chat (a messaging channel) cannot switch projects "
        "at all.",
    )


def reset_conversation(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, RESET_CONVERSATION_SCHEMA)
    # Stateless: the session-aware consumer (chat_runner) queues the discard
    # against ITS OWN slot — no session identity resolved here. The payload is
    # empty because there is nothing to choose: a caller asking for a clean
    # context always wants a clean one, and the HTTP route carries a replay flag
    # for the rare caller that does not.
    return _emit_directive(
        "reset_conversation",
        {},
        "Conversation reset requested for this session. It takes effect at a "
        "turn boundary on a turn a person sent from a dashboard chat, or on a "
        "goal or ledger conductor's own patrol wake as the tool description "
        "allows; the next message then starts with no memory of this "
        "conversation. A message from a messaging channel may be refused as "
        "well, and any other turn (a heartbeat, a goal check-in, a worker "
        "report, a monitor wake, a cron job, a sub-agent) is refused and "
        "clears nothing. The transcript is not deleted — write down anything "
        "that must carry forward.",
    )


def chat_tag(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, CHAT_TAG_SCHEMA)
    # Stateless: the session-aware consumer (chat_runner) applies the tag change
    # to ITS OWN slot — no session identity resolved here. The payload carries
    # only the requested change; the consumer resolves ids against the live
    # vocabulary, enforces the per-tag agent policy, and writes the resulting
    # tag list on the dashboard's tool row. The model reads only this text, so
    # it names the [BOARD] line as the read path for the session's tags.
    payload: dict[str, Any] = {}
    if args.get("set_state"):
        payload["set_state"] = args["set_state"]
    if args.get("add"):
        payload["add"] = args["add"]
    if args.get("remove"):
        payload["remove"] = args["remove"]
    return _emit_directive(
        "chat_tag",
        payload,
        "Board tag change requested for this session; on a turn a person sent, "
        "if the tags are agent-writable it takes effect when this turn's result "
        "is processed. This result never lists the resulting tags: in a dashboard "
        "chat the person sees them on this call's row, and in any slot-backed "
        "session your next turn's [BOARD] line lists those with a permission "
        "record (no line means none has one, or the tags could not be read); a "
        "standalone channel session with no slot gets no [BOARD] line. A "
        f"human-only tag or an unknown tag is refused. {_REFUSED_TURNS}.",
    )


def chat_rename(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, CHAT_RENAME_SCHEMA)
    # Stateless: the session-aware consumer (chat_runner) renames ITS OWN slot,
    # and there is no target to pass. The title rules and the session refusals
    # are the consumer's, the same ones ``session_rename`` applies.
    # The model reads only this text: the outcome is applied after the tool
    # returns, so the refusals it may meet are named here for it to relay.
    return _emit_directive(
        "chat_rename",
        {"title": args["title"]},
        "Rename requested for this session only (it is not available in a "
        "conductor mode chat or a Bot's own chat); unless the person set its current "
        "title by hand, it takes effect when this turn's result is processed. "
        "A title the person set by "
        "hand is kept, and an invalid title, a session that cannot be renamed, "
        "a turn no person sent (a cron job, sub-agent, task run, monitor wake or "
        "a message an app sent), or a turn a channel opened or another session, "
        "an app or a channel steered a message into is refused, so tell the "
        "person the rename was requested rather than done.",
    )


def section_marker(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SECTION_MARKER_SCHEMA)
    # Stateless: the session-aware consumer (chat_runner) appends the row to ITS
    # OWN slot's transcript — no session identity resolved here.
    #
    # The confirmation HEDGES because the applier refuses on paths this tool cannot
    # see; both consumer paths then replace this text with the real outcome.
    return _emit_directive(
        "section_marker",
        {
            "label": args.get("label", "") or "",
        },
        "Section end requested. If this turn is user-facing, it is recorded at "
        "the end of this turn, after this turn's closing message — but this tool "
        "does not apply it, so do not assume it was recorded. The dashboard draws "
        "section ends only when the user turns on Show section markers. It "
        "changes only the transcript — no model context is dropped.",
    )


def suggest_followup(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SUGGEST_FOLLOWUP_SCHEMA)
    items = args.get("items") or []
    # Stateless: the session-aware consumer (chat_runner) broadcasts
    # the card to ITS OWN slot; no session identity resolved here. The card
    # is broadcast-only (dropped if no client attached), so the confirmation
    # stays cautious — restate the follow-ups in reply text if they matter.
    return _emit_directive(
        "suggest_followup",
        {"items": items},
        "Follow-up card requested for this session. It is shown only on a "
        "turn a person sent, and only to a connected dashboard client; if "
        f"none is attached the card is dropped. {_REFUSED_TURNS} (no card "
        "is shown). Restate the follow-ups in your reply text if they must "
        "not be lost. End your turn now.",
    )


def suggest_crew_mode(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, SUGGEST_CREW_MODE_SCHEMA)
    return _emit_directive(
        "suggest_crew_mode",
        {},
        "Conductor mode suggestion requested for this session. A chat is offered "
        "it at most once, only on a turn a person sent in a dashboard chat, and "
        "the dashboard shows the card only where this chat can switch now, so do "
        f"not assume the person saw it. {_REFUSED_TURNS} (no card is shown). "
        "Mention conductor mode in your reply text too if the switch matters. "
        "Only the person's press switches the chat; never switch it yourself.",
    )

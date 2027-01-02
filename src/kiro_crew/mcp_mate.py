"""MCP server ``kirocrew-mate`` — a crewmate changes its own record.

The tools are the crewmate's own settings, each named for what it does, in two
tiers that follow who owns the field:

* **Direct** -- ``update_self``: the presentation the crewmate owns (its display
  name, its description, its ghost face). The gateway writes the record at once
  and draws one row in the crewmate's chat with an **Undo** the user can press;
  nothing waits on a card. Only when the user has just asked for the change:
  the tool description says so, and the gateway admits only a turn the user
  sent (:mod:`kiro_crew.dashboard.handlers.member_self`). Its answer names each
  control character, joiner or bidi control taken out of the name or the
  description, as ``key_result_progress`` does for a reading (:func:`_cleaning_warnings`).
* **Catalog** -- ``find_capabilities`` reads what the crewmate's worker has and
  what it could be given (:mod:`kiro_crew.dashboard.handlers.member_capability_catalog`);
  a read, admitted on any turn in the crewmate's own thread.
* **Goals** -- ``goal_read``, ``key_result_progress`` and ``save_goal_report``
  read the goal, record key-result readings and file a weekly or monthly
  report at once, with no card: a reading is the crewmate's own measurement
  and a report its own account. Admitted on any turn in the crewmate's own
  dashboard thread, including the Daily Goal Reminder's hidden turn
  (:mod:`kiro_crew.dashboard.handlers.member_goals`).
* **Notes** -- ``save_notes`` replaces the crewmate's own briefing, the
  ``[CURRENT ASSIGNMENT]`` section it keeps for itself
  (:mod:`kiro_crew.member_notes`). Its chat runs on the conductor, which has no
  file tool, so this is how it keeps them. Admitted like the goal tools.
* **Memory** -- ``memory_list`` reads one page of the crewmate's own facts,
  experiences or lessons (:mod:`kiro_crew.dashboard.handlers.member_memory_self`), admitted
  like the goal tools; ``propose_memory_changes`` is card-backed, below.
* **Writing style** -- ``restyle_as_owner`` hands a draft the user will send under
  their own name to the gateway, which rewrites it in the style the user saved for
  this Bot and returns only the rewritten text
  (:mod:`kiro_crew.dashboard.handlers.member_restyle`). Admitted only on a turn the
  user sent in the crewmate's own dashboard chat.
* **Card-backed** -- ``set_model``, ``set_approval_mode``,
  ``request_capabilities``, ``set_goal`` (add or change one goal), ``set_key_results``
  (how the goals are measured, the whole set at once), ``propose_memory_changes``
  (delete or edit some of its own memories, each row ticked by the user): what the crewmate
  works toward, runs on and what it may do
  without asking. These are the user's to grant, so each becomes the
  existing change card (:mod:`kiro_crew.dashboard.change_cards`) for the caller's
  own member, and nothing changes until the user presses it. The crewmate names
  the ask; the gateway fixes the kind and the member. The outcome reaches the
  crewmate on its next turn, the way every card outcome does. They need a turn
  the user sent, except that the gateway's own Monthly review of this crewmate
  may raise ``set_goal`` and ``set_key_results``. Their answer names what the card's
  cleaning took out of a goal or a key result, as ``update_self``'s does.

Why its own server
------------------
The server is the unit of assignment, authorization and governance: an operator
or a policy withholds the whole set at once, and the set's grants
(``agent._MATE_AUTO_GRANTS``) are reviewed together. It is mounted on every
crewmate; the guide server (``kirocrew-guide``) stays what it is, the user's
help with the dashboard. Every tool here acts on the CALLING crewmate -- never
on another, never on a name passed in -- and refuses off the dashboard (a
channel, a schedule, a subagent, the CLI) with a one-line reason. The owner's own
Slack or Discord message may still raise a card (``guide_channel_origin``).

Stateless: every call is one round trip to the gateway, which owns the record,
the undo and the cards. Nothing here holds per-caller data between calls.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.mcp_core_parts.gateway import _post
from kiro_crew.mcp_core_parts.identity import _resolve_session_key, require_strict_session_key
from kiro_crew.mcp_mate_tool_list import (  # noqa: F401
    _CARD_NOTE,
    _ONLY_WHEN_ASKED,
    GHOST_TRAIT_VOCABULARY,
    SERVER,
    SERVER_NAME,
    SERVER_VERSION,
    _list_tools,
    _tool_definitions,
)
from kiro_crew.mcp_page_fit import fit_page_reply
from kiro_crew.mcp_shared import call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.validation_parts.field_engine import validate_tool_args
from kiro_crew.validation_parts.opt_in_server_schemas import MCP_MATE_SCHEMAS

logger = logging.getLogger(__name__)


def _strict_session_key() -> tuple[str, str]:
    return require_strict_session_key(
        "this session's identity could not be verified strictly, so it is not a "
        "Bot's own chat (a subagent has none; ask from the parent session)",
        SERVER_NAME,
    )


#: Gateway refusal codes that mean "this turn is not a crewmate's own dashboard
#: turn" (``handlers.guide._resolve_agent_caller`` and ``handlers.member_self``).
_OFF_DASHBOARD_CODES = frozenset(
    {
        "no_live_slot",
        "no_dashboard_turn",
        "channel_caller",
        "channel_teammate_use_dashboard",
        "subagent_caller",
        "unattended_caller",
        "app_caller",
        "app_scoped_caller",
        "missing_session_key",
        "not_user_turn",
        "unattested_caller",
        "not_a_crewmate",
    }
)


def _off_dashboard(name: str, reason: str) -> str:
    reason = reason.removeprefix("Error: ").strip().rstrip(".")
    return redact(
        f"Error: {name} needs your own chat in the dashboard: {reason}. Nothing changed; "
        "do not say it did."
    )


def _error(d: dict[str, Any]) -> str | None:
    if d.get("error"):
        code = d.get("code")
        text = f"Error: {d['error']}" + (f" ({code})" if code else "")
        # The place a refusal names for the fix (``AdditionError.fix``), on its own line.
        fix = d.get("remediation")
        if isinstance(fix, str) and fix:
            text += f"\n{fix}"
        return redact(text)
    return None


def _error_for(name: str, d: dict[str, Any]) -> str | None:
    if d.get("error") and d.get("code") in _OFF_DASHBOARD_CODES:
        return _off_dashboard(name, str(d["error"]))
    return _error(d)


def _write_refused(name: str, d: dict[str, Any], not_saved: str, check: str) -> str | None:
    """A write's refusal text; a lost reply says its outcome is unknown.

    ``transport_error`` marks a failure after the request may have reached the
    gateway, most often this client's read timeout while the route is still
    writing, and the route then still saves. "Not saved" would make the Bot save
    again: a second report and notification, a second reading. A refused
    connection never sets the flag, because nothing was sent.
    """
    if d.get("transport_error"):
        return redact(
            f"Error: {d.get('error')}. The outcome is unknown: the gateway may still "
            f"finish this after the call stopped waiting. {check} Do not say it failed."
        )
    refused = _error_for(name, d)
    return f"{refused}\n{not_saved}" if refused else None


def _render(result: dict[str, Any], *, indent: int | None = 2) -> str:
    return redact(json.dumps(result, ensure_ascii=False, indent=indent, default=str))


#: The text a crewmate's own save cleans, by tool and argument, as its answer names it.
_CLEANED_ARGS: dict[str, tuple[tuple[str, str], ...]] = {
    "update_self": (("display_name", "display name"), ("description", "description")),
    "key_result_progress": (("current", "reading"),),
    "set_goal": (("long_term", "goal"),),
}


def _cleaning_warnings(name: str, raw_args: dict[str, Any]) -> tuple[str, ...]:
    """Each control, joiner or bidi control taken out of the Bot's text, by code point.

    Read from the arguments as the Bot wrote them: the argument pass
    (:func:`_validate_args`) drops most of these before the gateway sees the text,
    and the save drops the rest, so neither alone could name them all. A
    ``set_key_results`` item reaches the card as written, since that pass cleans no
    text inside a list, so only the card's cleaning takes anything out of it.
    """
    # Lazy, as every first-call import of a chat helper is (the helper-memory budget).
    from kiro_crew.control_chars import _named_dropped

    found = [
        (f"the {label}", _named_dropped(raw_args[key], tool_args=True))
        for key, label in _CLEANED_ARGS.get(name, ())
        if isinstance(raw_args.get(key), str)
    ]
    items = raw_args.get("items") if name == "set_key_results" else None
    found += [
        (
            f"key result {place}",
            _named_dropped(
                " ".join(v for v in (i.get("text"), i.get("target")) if isinstance(v, str))
            ),
        )
        for place, i in enumerate(items if isinstance(items, list) else [], start=1)
        if isinstance(i, dict)
    ]
    return tuple(f"{what} was kept without {', '.join(named)}" for what, named in found if named)


def _with_warnings(d: dict[str, Any], warnings: tuple[str, ...]) -> dict[str, Any]:
    return {**d, "warnings": list(warnings)} if warnings else d


def _validate_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    schema = MCP_MATE_SCHEMAS.get(name)
    if schema is None:
        return args
    return validate_tool_args(args, schema)


_TOOL_NAMES = frozenset(MCP_MATE_SCHEMAS)
#: The decision card tools: their module is imported only for one of these names
#: (``test_decision_cards_bot_tools.py`` pins them equal to its ``NAMES``).
_DECISION_CARD_TOOLS = frozenset(
    {"decision_card", "decision_card_withdraw", "decision_card_list", "command_picture"}
)

#: Tool -> the gateway's request name for a card-backed ask.
_PROPOSALS = {
    "set_model": "model",
    "set_approval_mode": "approval_mode",
    "request_capabilities": "capabilities",
    "set_goal": "goal",
    "set_key_results": "key_results",
    "set_check_ins": "check_ins",
    "offer_dashboard_page": "dashboard_page",
    "propose_memory_changes": "memory",
}


def _goal_call(name: str, args: dict[str, Any], sk: str, warnings: tuple[str, ...] = ()) -> str:
    """``goal_read`` / ``key_result_progress`` / ``save_goal_report``: direct, no card."""
    if name == "goal_read":
        d = _post("/api/member/self/goals/read", {}, session_key=sk)
        refused = _error_for(name, d)
        # Unindented, as the record is stored: the record's size cap then keeps
        # this answer under the tool-result cut, which the indent alone can push
        # a full record's reading history past.
        # shortcut: the cap is measured before scrubbing, so readings the view's
        # scrubbers lengthen (credential-shaped URLs) eat the ~34,000-char
        # margin; bound the view itself if real readings ever approach that margin.
        return refused or _render(d, indent=None)
    if name == "key_result_progress":
        d = _post(
            "/api/member/self/goals/key-result",
            {"id": args.get("id", ""), "current": args.get("current", "")},
            session_key=sk,
        )
        refused = _write_refused(
            name,
            d,
            "The reading was not saved; do not say it was.",
            "Check its latest reading with goal_read before recording it again.",
        )
        if refused:
            return refused
        return _render(
            {**_with_warnings(d, warnings), "next": "Saved; it shows on your Goals tab."}
        )
    if name == "save_goal_report":
        d = _post(
            "/api/member/self/goals/report",
            {k: args.get(k, "") for k in ("kind", "title", "markdown", "html")},
            session_key=sk,
        )
        refused = _write_refused(
            name,
            d,
            "The report was not saved; do not say it was.",
            "Check the reports goal_read lists before saving it again.",
        )
        if refused:
            return refused
        return _render(
            {
                **d,
                "next": "Saved and the user was notified. Reply with one short line "
                f"pointing at it ([{d.get('title', 'report')}]({d.get('url', '')})); "
                "keep the report's text out of the chat.",
            }
        )
    return f"Error: unknown tool '{name}'"


def _call_tool_inner(name: str, args: dict[str, Any], *, warnings: tuple[str, ...] = ()) -> str:
    if name not in _TOOL_NAMES:
        return f"Error: unknown tool '{name}'"
    sk, err = _strict_session_key()
    if err:
        return _off_dashboard(name, err)

    if name in (
        "goal_read",
        "key_result_progress",
        "save_goal_report",
    ):
        return _goal_call(name, args, sk, warnings)

    if name in _DECISION_CARD_TOOLS:
        # Loaded only for a call: with the preview off the tools are not even listed.
        from kiro_crew import mcp_mate_decision_cards

        return redact(mcp_mate_decision_cards.call(name, args, sk, _post, _off_dashboard))

    if name == "save_notes":
        if not isinstance(args.get("text"), str):
            # The schema lets "" through, which clears the notes; a call that
            # leaves text out must not clear them.
            return "Error: text: required\nYour notes were not saved; do not say they were."
        d = _post("/api/member/self/notes", {"text": args["text"]}, session_key=sk)
        refused = _write_refused(
            name,
            d,
            "Your notes were not saved; do not say they were.",
            "Saving the same text again is safe: it replaces the notes.",
        )
        if refused:
            return refused
        return _render({**d, "next": "Saved; they open your next turn."})

    if name == "memory_list":
        wanted = ("kind", "query", "sort", "offset", "limit")
        d = _post(
            "/api/member/self/memory/list",
            {k: args[k] for k in wanted if k in args},
            session_key=sk,
        )
        refused = _error_for(name, d)
        if refused:
            return refused
        return fit_page_reply(d, args.get("offset", 0), _render)

    if name == "find_capabilities":
        d = _post("/api/member/self/capabilities", {"query": args.get("query", "")}, session_key=sk)
        refused = _error_for(name, d)
        return refused or _render(d)

    if name == "restyle_as_owner":
        from kiro_crew.member_writing_style import (
            RESTYLE_BUDGET_SECS,
            RESTYLE_RESPONSE_MARGIN_SECS,
        )

        # Longer than the gateway gives the rewrite, so a finished one is not dropped.
        d = _post(
            "/api/member/self/writing-style/restyle",
            {"text": args.get("text", ""), "kind": args.get("kind", "other")},
            timeout=RESTYLE_BUDGET_SECS + RESTYLE_RESPONSE_MARGIN_SECS,
            session_key=sk,
        )
        refused = _error_for(name, d)
        if refused:
            # A refusal can come after the provider answered (an answer withheld for an
            # echo or a chat that changed), so it says what came back, not what ran.
            return f"{refused}\nKeep your own draft; no rewritten text was returned."
        return _render(
            {
                "text": d.get("text", ""),
                "next": "This is the draft in the user's style. Show it to the user as "
                "the draft; it was not sent.",
            }
        )

    if name == "update_self":
        fields = {k: args[k] for k in ("display_name", "description", "avatar") if k in args}
        if not fields:
            return "Error: update_self needs at least one of display_name, description, avatar."
        d = _post("/api/member/self/update", {"fields": fields}, session_key=sk)
        refused = _write_refused(
            name,
            d,
            "Nothing about you changed; do not say it did.",
            "Calling it again with the same values is safe: an applied change answers that nothing changed.",
        )
        if refused:
            return refused
        changed = d.get("changed") or []
        if not changed:
            return _render(
                {
                    **_with_warnings(d, warnings),
                    "next": "Those were already your values; nothing changed.",
                }
            )
        short_name = str(d.get("member") or "").strip()
        shown = {
            "display_name": "Your name now shows as "
            + str((d.get("after") or {}).get("display_name") or "")
            + " everywhere in the dashboard; answer to it from now on. The new name is "
            "a label: other Bots still reach you by your short name"
            + (f", {short_name}" if short_name else "")
            + ", which does not change. Tell the user that in the same reply.",
            "description": "Your description is updated on the roster and in your prompt.",
            "avatar": "Your face is updated everywhere the dashboard shows you.",
        }
        return _render(
            {
                **_with_warnings(d, warnings),
                "next": " ".join(shown[k] for k in changed if k in shown)
                + " The user sees one line about it in this chat with an Undo; say what "
                "changed in one sentence and do not offer to undo it yourself.",
            }
        )

    params = {k: v for k, v in args.items() if k != "reason"}
    body: dict[str, Any] = {"request": _PROPOSALS[name], "params": params}
    if args.get("reason") is not None:
        body["reason"] = args["reason"]
    d = _post("/api/member/self/propose", body, session_key=sk)
    if d.get("self_applied") is True:
        # The owner lets this Bot make this change without a card
        # (``agents.<name>.self_apply``): it is made, with the card's Undo (checked first:
        # a card that could not be saved carries an ``error`` and the change is still made).
        return _render(
            {
                **_with_warnings(d, warnings),
                "next": str(d.get("next") or "This change is already made."),
            }
        )
    if d.get("transport_error"):
        # The gateway can have raised the card (or, for a goal change the owner lets
        # this Bot apply, made it) before the reply was lost. "No card was shown"
        # would make the Bot ask again and give the owner a second card.
        check = (
            "Read your goals with goal_read and look at this chat before you ask again."
            if name in ("set_goal", "set_key_results")
            else "Look at this chat for the card before you ask again; if it is there, "
            "do not propose it again."
        )
        return _write_refused(name, d, "", check) or "Error: the outcome is unknown."
    if d.get("code") == "card_not_returned":
        # The card was shown; only handing it back to the owner could not be saved.
        return redact(
            f"Error: {d.get('error')} Tell your owner in one short line that the card "
            "in this chat could not be handed back to them, and do not propose it again."
        )
    if d.get("id") and d.get("status") in ("failed", "partial"):
        # The owner pressed Apply while the gateway was applying it for this Bot, and
        # that Apply failed. The card was shown, so this is no proposal refusal.
        failure = d.get("error")
        why = failure.get("message") if isinstance(failure, dict) else failure
        return _render(
            {
                **_with_warnings(d, warnings),
                "next": "Your owner pressed Apply on this card and it did not go through"
                + (f": {why}" if isinstance(why, str) and why else "")
                + ". Say so in one short line, and do not propose it again.",
            }
        )
    if d.get("error"):
        from kiro_crew.change_card_asks import refusal_for

        if no_person := refusal_for(d):
            return no_person
    refused = _error_for(name, d)
    if refused:
        return f"{refused}\nNo card was shown; answer in words."
    if d.get("status") in ("cancelled", "applied", "undone"):
        # The owner answered the card while the gateway was applying it for this Bot.
        return _render(
            {
                **_with_warnings(d, warnings),
                "next": f"Your owner already answered this card: it is {d['status']}. "
                "Say so in one short line, and do not propose it again.",
            }
        )
    from kiro_crew.card_channel_words import card_place

    if name == "propose_memory_changes":
        return _render(
            {
                **d,
                "next": f"The card is {card_place(d)} above your reply. Say in one "
                "short line how many changes you put on it for the user to review, and "
                "end your turn.",
            }
        )
    return _render(
        {
            **_with_warnings(d, warnings),
            "next": f"The card is {card_place(d)} above your reply. Say in one short "
            "line what you proposed on it, and end your turn.",
        }
    )


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    """Guarded entry point — schema validation and SEL audit live in the wrapper."""
    warnings = _cleaning_warnings(name, raw_args)
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        lambda tool, args: _call_tool_inner(tool, args, warnings=warnings),
        session_key=_resolve_session_key() or SERVER_NAME,
        downstream_service=SERVER_NAME,
    )


#: Consumes the per-call caller block the gateway injects rather than reading
#: identity from its own process, and refuses a caller the gateway cannot name.
#: Kept in step with ``mcp_discovery._MANAGED_SERVERS_CALLER_AWARE``.
ADVERTISE_CALLER_IDENTITY = SERVER.advertise_caller_identity


def run_mcp_server() -> None:
    """Run the MCP stdio server — reads JSON-RPC from stdin, writes to stdout."""
    run_mcp_stdio_loop(
        SERVER_NAME, SERVER_VERSION, _list_tools, _call_tool, **SERVER.loop_options()
    )


if __name__ == "__main__":  # pragma: no cover - process entry
    logging.basicConfig(level=logging.INFO)
    run_mcp_server()

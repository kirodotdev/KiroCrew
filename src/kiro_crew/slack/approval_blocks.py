"""The transport Slack approval card's Block Kit: its text, then its buttons.

:mod:`kiro_crew.slack.approval_card` draws the text; this module adds the buttons
and the approval token each one carries, so a click is routed by nothing the text
says. :mod:`kiro_crew.slack.renderer` posts the card and re-exports these names,
which stay importable from there.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.slack.approval_card import (
    approval_detail_blocks,
    approval_header_text,
    approval_notice_blocks,
)
from kiro_crew.slack.approval_reason import TOOL_DENY_REASON_ACTION_PREFIX
from kiro_crew.slack.approval_tokens import _approval_registry_key, build_approval_token

#: Block Kit action_id prefixes for tool approve/deny buttons.
TOOL_APPROVE_ACTION_PREFIX = "mc_tool_approve_"
TOOL_DENY_ACTION_PREFIX = "mc_tool_deny_"
#: "Trust" auto-approves all subsequent tools for THIS session only (not
#: global). Mirrors the native path's per-session trust_tool button.
TOOL_TRUST_ACTION_PREFIX = "mc_tool_trust_"


def build_approval_blocks(
    title: str,
    request_id: str | int,
    session_key: str = "",
    nonce: str = "",
    *,
    purpose: str = "",
    tool_input: str = "",
    mcp_identity: tuple[str, str] = ("", ""),
    notice: str = "",
    takes_reason: bool = False,
) -> list[dict[str, Any]]:
    """Build Block Kit approve/deny buttons for a tool-permission request.

    Above them, the tool, the trusted *mcp_identity* server it runs on, its *purpose*
    and *tool_input*, then the host's *notice* (a held irreversible cloud command's
    high-risk line), drawn by :mod:`kiro_crew.slack.approval_card` for the approver.

    The ``action_id``s and ``value`` encode a session-namespaced approval token
    (``session_key:request_id``) so the interaction handler correlates a click
    back to the awaiting decider WITHOUT colliding across concurrent sessions
    (kiro-cli request ids restart at 1 per session).

    *nonce* is this prompt's own discriminator, minted by
    :meth:`SlackApprovalDecider.reserve`. Without it the token names only a
    session and a request id, both of which recur: a provider restart puts request
    id ``1`` back in play, and buttons from a timed-out prompt stay clickable
    because only a DECIDED click rewrites the message. A press on those would then
    carry a token the registry accepts and would approve -- or Trust -- a request
    nobody read. An empty *nonce* builds a token the decider refuses, so a caller
    that armed no window cannot post buttons that authorize anything.

    The nonce rides in each button's ``value`` and NOT in its ``action_id``: the
    interaction handler falls back to the ``action_id`` suffix when a payload
    carries no value, and that fallback splits on ``_``, which the nonce's own
    alphabet contains. A nonce in the ``action_id`` would come back cut in half.

    *takes_reason* (the request takes a reason, ``OutputEvent.takes_reason``) adds
    **Deny with reason** after Deny, with the same token: it opens the modal of
    :mod:`kiro_crew.slack.approval_reason`. Without it the buttons are Approve,
    Trust session and Deny alone, as they always were.
    """
    key = _approval_registry_key(session_key, request_id)
    token = build_approval_token(session_key, request_id, nonce)
    buttons: list[dict[str, Any]] = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Approve"},
            "style": "primary",
            "action_id": f"{TOOL_APPROVE_ACTION_PREFIX}{key}",
            "value": token,
        },
        {
            # Per-session trust: auto-approve all subsequent tools for
            # THIS session only (not global YOLO). Mirrors native.
            "type": "button",
            "text": {"type": "plain_text", "text": "Trust session"},
            "action_id": f"{TOOL_TRUST_ACTION_PREFIX}{key}",
            "value": token,
        },
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Deny"},
            "style": "danger",
            "action_id": f"{TOOL_DENY_ACTION_PREFIX}{key}",
            "value": token,
        },
    ]
    if takes_reason:
        buttons.append(
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Deny with reason"},
                "action_id": f"{TOOL_DENY_REASON_ACTION_PREFIX}{key}",
                "value": token,
            }
        )
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": approval_header_text(title)}},
        *approval_detail_blocks(purpose, tool_input, mcp_identity),
        *approval_notice_blocks(notice),
        {"type": "actions", "elements": buttons},
    ]

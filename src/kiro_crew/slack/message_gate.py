"""The edition's message gate, asked by other Slack entry points before they start a turn.

``SlackEnterpriseGate.intercept_message`` decides whether inbound Slack input may reach the
agent. ``events._route_message`` asks it for every message; :func:`turn_admitted` asks it for
five other entry points that hand new text to an agent turn: ``/kirocrew conductor <goal>``, an
``action::`` button (on a card or the Home tab), an OPTIONS answer, a review-mode revision and
the Forward to Agent shortcut; and for a code channel's ``/summarize``, ``/wrap-up`` and
``/create-pr`` commands (the context bar's Create PR button runs ``/create-pr``) and its
plan-canvas comments. Each asks after its own sender and channel checks and before its first
side effect, so a refused action leaves nothing behind and can simply be repeated (a refused
canvas comment is marked read). Control actions (Stop, a tool approval, resume, the other
slash subcommands) never ask. A Slack channel server's event asks it through
``channel_host.message_gate``.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.platform import current_context, safe_context_call
from kiro_crew.platform.interfaces import InterceptDecision
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def turn_admitted(
    orch: Any, *, channel: str, sender_id: str, thread_ts: str | None, entry: str
) -> bool:
    """Whether the edition's gate lets *sender_id* start a turn in *channel* from *entry*.

    *thread_ts* is the thread the turn runs in, ``None`` for a new one. No prompt and no
    message timestamp are passed: a gate must not replay a button answer or a slash command
    as a chat prompt. As for a message, a gate that raises fails closed (``DROPPED``), and a
    refusal is audited as a ``slack.message.intercept`` denial; the gate owns any reply. The
    public default answers ``PROCESS``.
    """
    decision = safe_context_call(
        lambda: current_context().slack_gate.intercept_message(
            orch,
            channel=channel,
            sender_id=sender_id,
            clean_text="",
            thread_ts=thread_ts,
            msg_ts="",
        ),
        fallback=InterceptDecision.DROPPED,
        log_message="slack_gate.intercept_message failed; failing closed (DROPPED)",
    )
    if decision is InterceptDecision.PROCESS:
        return True
    verdict = getattr(decision, "value", decision)
    sel().log_api_access(
        caller=sender_id,
        operation="slack.message.intercept",
        outcome="denied",
        source="slack",
        resources=channel,
        error=f"intercept={verdict} entry={entry}",
    )
    logger.info("%s from %s in %s intercepted (%s)", entry, sender_id, channel, verdict)
    return False

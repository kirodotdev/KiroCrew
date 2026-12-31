"""Deny with a reason, on the transport Slack approval card.

The card's Deny stays one click. Where the request takes a reason
(``AcpEvent.takes_rejection_reason``: KAS reads ``_meta.kiro.rejectionReason`` on
its one-time Deny), the card also offers **Deny with reason**
(:mod:`kiro_crew.slack.approval_blocks`), which opens :func:`deny_reason_modal`.
Submitting it denies the call as Deny does, with the reason on the
reject: the submit handler (``interactions_approvals``) settles the decider's wait
and, only when it settled it, keeps the reason against the decider that asked
(:func:`keep_person_reason`) before anything awaits, and the ``TurnDriver`` takes it
as it rejects
(``deny_notice.decider_reject_kwargs`` calls the ``take_person_reason`` the
decider binds from here).

The words here are English, like every other Slack card string. The reason is a
person's text: :func:`typed_reason` cleans it, and refuses it over the cap, with
``rejection_reason.rejection_reason_text``, the rule the dashboard routes use.
"""

from __future__ import annotations

import json
import weakref
from typing import Any

from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS, rejection_reason_text

#: Prefix of the Deny with reason button's ``action_id``. It does not start with
#: ``mc_tool_deny_``: the transport branch takes every id that does as a Deny.
TOOL_DENY_REASON_ACTION_PREFIX = "mc_tool_reason_"
#: The modal's ``callback_id``.
DENY_REASON_CALLBACK_ID = "mc_tool_deny_reason"
#: The modal input's block and element ids.
REASON_BLOCK_ID = "reason"
REASON_ACTION_ID = "reason_text"

#: The reasons kept for each decider, by request id, until its reject takes them.
#: Weak on the decider, which lives for one turn, so a reason never outlives it.
_KEPT: weakref.WeakKeyDictionary[Any, dict[str, str]] = weakref.WeakKeyDictionary()


def deny_reason_modal(
    token: str, *, channel: str, message_ts: str, thread_ts: str
) -> dict[str, Any]:
    """The modal Deny with reason opens: one box for the reason.

    *token* is the card's approval token; with the card's *channel*, *message_ts*
    and *thread_ts* it rides ``private_metadata``, which Slack hands back on submit
    and shows to nobody. The box is required, holds at most
    :data:`~kiro_crew.rejection_reason.REJECTION_REASON_MAX_CHARS`, and Cancel
    leaves the prompt waiting.
    """
    meta = {"token": token, "channel": channel, "ts": message_ts, "thread": thread_ts}
    return {
        "type": "modal",
        "callback_id": DENY_REASON_CALLBACK_ID,
        "private_metadata": json.dumps(meta),
        "title": {"type": "plain_text", "text": "Deny with a reason"},
        "submit": {"type": "plain_text", "text": "Deny"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": REASON_BLOCK_ID,
                "label": {"type": "plain_text", "text": "Why? The agent reads this"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": REASON_ACTION_ID,
                    "multiline": True,
                    "max_length": REJECTION_REASON_MAX_CHARS,
                },
            }
        ],
    }


def modal_card(view: dict[str, Any]) -> dict[str, str] | None:
    """The card a submitted modal answers: ``token``, ``channel``, ``ts`` and ``thread``.

    ``None`` when the metadata is not the shape :func:`deny_reason_modal` wrote.
    """
    try:
        meta = json.loads(view.get("private_metadata") or "")
    except (TypeError, ValueError):
        return None
    keys = ("token", "channel", "ts", "thread")
    if not isinstance(meta, dict) or not all(isinstance(meta.get(k), str) for k in keys):
        return None
    return {k: meta[k] for k in keys}


def typed_reason(view: dict[str, Any]) -> str | None:
    """The reason the submitted modal holds, cleaned; ``None`` when it cannot be sent.

    ``""`` is no reason. ``None`` is a value that is not text or is over the cap,
    which the caller refuses rather than cuts, as the dashboard routes do.
    """
    values = (view.get("state") or {}).get("values") or {}
    entry = (values.get(REASON_BLOCK_ID) or {}).get(REASON_ACTION_ID) or {}
    value = entry.get("value")
    return rejection_reason_text("" if value is None else value)


def keep_person_reason(decider: Any, request_id: str | int, reason: str) -> None:
    """Keep *reason* for *decider*'s reject of *request_id*, before its waiter resumes."""
    _KEPT.setdefault(decider, {})[str(request_id)] = reason


def take_person_reason(decider: Any, request_id: str | int) -> str:
    """The reason kept for *decider*'s reject of *request_id*, handed over once (``""``: none).

    A decider binds this as its own ``take_person_reason`` method, the one
    ``deny_notice.decider_reject_kwargs`` reads.
    """
    kept = _KEPT.get(decider)
    return kept.pop(str(request_id), "") if kept is not None else ""

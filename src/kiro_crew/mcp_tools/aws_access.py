"""The ``aws_access`` tool: ask for AWS access in the calling chat.

A thin call to the gateway. The handler resolves nothing and holds nothing: it
sends the two arguments, for the strictly verified calling session, to
``/api/aws-access``. The gateway answers only when its own permission gate
recorded an approval for this very call (``aws_vend.state``). For an account and
role no person confirmed, the gate takes a person's yes, or the chat's own Trust or
YOLO, which confirms them for that chat alone (``aws_vend.hold``). A call that never
reached the gate is refused there, so no spec, hook rule or pre-approved server can
turn this tool into the first yes.

The reply holds the account, the role or user, and a command prefix. It never
holds a credential. A reply that gives no access also says what can hide the owner's
AWS files, because a chat's ``[AWS ACCESS]`` note leaves that to this reply
(``context_assembly.aws_access.chat_note``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.aws_access import schemas  # noqa: F401

_TIMEOUT_S = 90.0

#: The gateway's refusals that ask for another call. Nothing follows them, so the
#: request stays the last thing the agent reads.
_CALL_AGAIN = frozenset({"bad_arguments", "identity_changed"})


def _no_access(answer: str) -> str:
    """*answer*, then which sandbox tier shows ``aws`` what, and what not to try next."""
    from kiro_crew import deny_guidance

    return f"{answer}\n\n{deny_guidance.AWS_TIER_LINE} {deny_guidance.AWS_HIDDEN_LINE}"


def aws_access(name: str, args: dict[str, Any]) -> str:
    profile = args.get("profile") or ""
    task = args.get("task") or ""
    if not isinstance(profile, str) or not isinstance(task, str):
        return "Error: profile and task must be text."
    sk, err = mcp_core.require_strict_session_key(
        "Refused: this session's identity could not be verified strictly, so it "
        "cannot be given AWS access. Sub-agents inherit no session identity of "
        "their own -- ask from the parent session instead."
    )
    if err:
        return _no_access(err)
    d = mcp_core._post(
        "/api/aws-access", {"profile": profile, "task": task}, session_key=sk, timeout=_TIMEOUT_S
    )
    if not isinstance(d, dict):
        return _no_access("Error: the gateway did not answer. No AWS access was given.")
    if d.get("transport_error"):
        # The reply was lost after the request may have reached the gateway, which
        # answers only after the permission gate's yes and then goes on to confirm
        # the identity. "No AWS access" would make the agent report a refusal or ask
        # again before the confirm lands, and a call that early is held for a card again.
        return (
            f"Error: {d.get('error')}. The outcome is unknown: this is not a refusal. "
            "The gateway may have confirmed this account and role, but its answer, "
            f"with the command prefix, was lost. Wait about a minute, then call {name} "
            "once more with the same profile and task."
        )
    if d.get("ok") is True and isinstance(d.get("text"), str):
        return d["text"]
    reason = d.get("reason") or d.get("error") or "the gateway refused the request"
    answer = f"No AWS access: {reason}"
    return answer if d.get("code") in _CALL_AGAIN else _no_access(answer)


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "aws_access": aws_access,
}

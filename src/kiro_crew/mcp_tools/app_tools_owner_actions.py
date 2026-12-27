"""The ``kirocrew-core`` half of an app tool's owner action request.

An app tool that needs the owner's yes answers with an envelope (``ctx.owner_actions.ask``,
``{"owner_action": {"kind", "args", "wait"?}}``). :func:`relay` sees it in the tool's answer,
posts it to ``POST /api/owner-actions/agent/request`` with the key this server's strict gate
verified for the calling chat (none when it verified none: core then treats the call as one
no owner can be asked in), and puts core's outcome where the envelope was. The model never
reads the envelope itself. The outcome comes before the tool's own output, so the tool's
result cap never cuts it.

The wait is the tool's own declared timeout less :data:`WAIT_MARGIN_SECS` and the time the
tool already took; core never waits longer than the owner's tool approval timeout.
"""

from __future__ import annotations

import json
import time
from typing import Any

from kiro_crew import mcp_core

REQUEST_PATH = "/api/owner-actions/agent/request"
ENVELOPE_KEY = "owner_action"
#: Seconds kept back from the tool's timeout for the answer to travel back.
WAIT_MARGIN_SECS = 15.0
#: Seconds the post may take beyond the wait it names.
_POST_SLACK_SECS = 10.0
#: What the tool hears when the post ended with no answer from Kiro Crew.
NO_ANSWER = (
    "Kiro Crew did not answer in time, so it is not known whether the owner was asked or "
    "whether it was done; check before asking again."
)


def envelope_of(resp: Any) -> dict[str, Any] | None:
    """The owner action envelope in an app tool's answer, or ``None``."""
    if not isinstance(resp, dict):
        return None
    body = resp.get(ENVELOPE_KEY)
    if isinstance(body, dict) and isinstance(body.get("kind"), str) and "state" not in body:
        return body
    return None


def _verified_key(strict_key: str | None) -> str:
    """The calling chat's key as this server's strict gate verifies it, or ``""``."""
    if strict_key:
        return strict_key
    key, _refusal = mcp_core.require_strict_session_key("")
    return key or ""


def relay(name: str, tool: Any, resp: Any, started: float, *, strict_key: str | None = None) -> Any:
    """*resp* with its owner action envelope replaced by core's outcome; else *resp* as is."""
    body = envelope_of(resp)
    if body is None:
        return resp
    elapsed = time.monotonic() - started
    wait = max(0.0, float(tool.decl.timeout_seconds) - elapsed - WAIT_MARGIN_SECS)
    answer = mcp_core._post(
        REQUEST_PATH,
        {"tool": name, "request": body, "wait_secs": wait},
        timeout=wait + _POST_SLACK_SECS,
        session_key=_verified_key(strict_key),
    )
    if not isinstance(answer, dict) or "state" not in answer:
        if isinstance(answer, dict) and answer.get("transport_error"):
            # The post reached no answer: the owner may have been asked, and the action done.
            lost = {"state": "owner_no_answer", "kind": body.get("kind"), "message": NO_ANSWER}
            return _with_outcome(tool, resp, lost)
        error = answer.get("error") if isinstance(answer, dict) else ""
        code = answer.get("code") if isinstance(answer, dict) else ""
        answer = {
            "state": "refused",
            "kind": body.get("kind"),
            "code": str(code or "owner_action_failed"),
            "error": str(error or "Kiro Crew could not ask the owner."),
        }
    return _with_outcome(tool, resp, answer)


def _with_outcome(tool: Any, resp: dict[str, Any], answer: dict[str, Any]) -> Any:
    """*resp* with *answer* where its envelope was."""
    # The outcome goes first, so the tool's result cap cuts the app's own text, never it.
    rest = {k: v for k, v in resp.items() if k != ENVELOPE_KEY}
    if tool.decl.result == "text":
        text = rest.get("text") if isinstance(rest.get("text"), str) else ""
        line = f"{ENVELOPE_KEY}: " + json.dumps(answer, ensure_ascii=False, default=str)
        return {"text": "\n".join(part for part in (line, text) if part)}
    return {ENVELOPE_KEY: answer, **rest}


__all__ = ["ENVELOPE_KEY", "REQUEST_PATH", "WAIT_MARGIN_SECS", "envelope_of", "relay"]

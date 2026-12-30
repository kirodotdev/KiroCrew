"""The one HTTP answer for an owner action a route ran: its ``(status, body)``, coded.

Five routes run an owner action and send back what the action answered: the perform
route of an ``owner.action`` card, the pod sign-in page, a launched host's sign-in code
and its forget, and the attach routes. The action decides the status, so no route can
spell a literal error body. :func:`action_response` is their one sink, and it keeps the
error-code contract by construction rather than by a literal: every answer at or above
400 carries a machine-readable ``code`` (``action_failed`` when the action gave none),
which ``test/test_owner_action_answer.py`` pins. The error-code scan reads only literal
``json_response`` bodies, so it cannot see this guarantee; the test is what holds it.
"""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

#: The code of an error answer whose action named none.
ACTION_FAILED = "action_failed"


def coded(status: int, body: Any) -> dict[str, Any]:
    """*body* as sent: a mapping, with a ``code`` whenever *status* is an error."""
    out = dict(body) if isinstance(body, dict) else {}
    if status >= 400 and not (isinstance(out.get("code"), str) and out["code"]):
        out["code"] = ACTION_FAILED
    return out


def action_response(status: int, body: Any) -> web.Response:
    """The JSON response for an owner action's ``(status, body)``."""
    return web.Response(
        text=json.dumps(coded(status, body)), status=status, content_type="application/json"
    )


__all__ = ["ACTION_FAILED", "action_response", "coded"]

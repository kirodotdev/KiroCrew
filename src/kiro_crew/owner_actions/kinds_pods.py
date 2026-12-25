"""The pod sign-in owner actions: set the mode, set the key, remove the key.

The pod sign-in routes (``dashboard/handlers/pod_sign_in.py``) decide each of these from
one request; their decision is :func:`~kiro_crew.dashboard.handlers.pod_sign_in.save_choice`
and :func:`~kiro_crew.dashboard.handlers.pod_sign_in.remove_key`, run here for whoever the
actor names: its ``caller`` on every row, and ``host_owner`` for the machine owner (their
page click, card press or channel answer, or a grant or a mode on their own turn); a granted
app's page (``app:<name>``) or a Shared Crew teammate's press is not the owner, so it may
change the mode as a tool may, and never sets the key or the consent to lend. Arguments:

* ``pod_sign_in.set_mode``: ``{mode, host_login_allowed?}``;
* ``pod_sign_in.set_key``: ``{mode, key, host_login_allowed?}``: a page only, as the key is
  typed there;
* ``pod_sign_in.remove_key``: ``{}``.

The rows the routes write gain the actor's ``via= session= app= tool=`` words.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.owner_actions.model import Actor

Answer = tuple[int, dict[str, Any]]


def _answer(response: Any) -> Answer:
    """The ``(status, body)`` of a route's JSON response."""
    try:
        body = json.loads(response.text or "{}")
    except (TypeError, ValueError):
        body = {"error": "Could not save the setting.", "code": "config_write_failed"}
    return int(response.status), body if isinstance(body, dict) else {}


async def set_mode(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Save the pod sign-in choice (``pod_sign_in.set_mode`` and ``pod_sign_in.set_key``)."""
    from kiro_crew.dashboard.handlers import pod_sign_in

    del state
    token = pod_sign_in._ACTOR_WORDS.set(actor.audit())
    try:
        return _answer(await pod_sign_in.save_choice(args, actor.caller, owner=actor.host_owner))
    finally:
        pod_sign_in._ACTOR_WORDS.reset(token)


async def remove_key(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Delete the key saved for pods (``pod_sign_in.remove_key``)."""
    from kiro_crew.dashboard.handlers import pod_sign_in

    del state, args
    token = pod_sign_in._ACTOR_WORDS.set(actor.audit())
    try:
        return _answer(await pod_sign_in.remove_key(actor.caller, owner=actor.host_owner))
    finally:
        pod_sign_in._ACTOR_WORDS.reset(token)


__all__ = ["remove_key", "set_mode"]

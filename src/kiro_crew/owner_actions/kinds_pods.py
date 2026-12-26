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

A change that leaves pods no key to send (a mode other than ``api_key``, or the key
removed) is never refused for the hosts: once it is saved, the pods' key is taken off every
attached host that may hold one (``host_pods_key.after_sign_in_change``), and the answer
names them in ``attached_hosts``: ``removed``, and ``pending`` for a host that could not be
reached now (its record keeps ``key_remove_pending`` and the removal runs on its next verb).
A new key (``pod_sign_in.set_key``) withdraws the one it replaces the same way: the hosts
are marked before the save and the key is taken off them once it is saved, so the next
``up`` delivers the new key and no pod boots with the old one. An actor that is not the
machine owner gets the counts of ``removed`` and ``pending``, never the ids, as those can
name other apps' hosts.

Turning key mode back on after a withdrawal first marks every attached host that may hold
the withdrawn key.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.owner_actions.model import Actor

logger = logging.getLogger(__name__)

Answer = tuple[int, dict[str, Any]]

# Only local writes and recovery marks are ordered; no host holds up another choice.
_CHANGE = LoopBoundLock()


def _for_actor(outcome: dict, actor: Actor) -> dict:
    """*outcome* as *actor* may see it: the ids for the owner, else only their counts."""
    if actor.host_owner:
        return outcome
    return {key: len(outcome[key]) for key in ("removed", "pending")}


async def _hosts_after(state: Any, answer: Answer, actor: Actor, *, withdraw: bool) -> Answer:
    """*answer*, with the attached hosts' key removal once the change was saved: always
    when the change must *withdraw* the key the hosts hold, else only when no key is left
    to send. A refused change removes nothing."""
    from kiro_crew.apps import host_pods_key as hpk

    status, body = answer
    if status != 200 or state is None:
        return answer
    try:
        if withdraw:
            outcome = await hpk.remove_everywhere(state)
        else:
            outcome = await hpk.after_sign_in_change(state)
    except Exception as exc:  # noqa: BLE001 - the saved change stands whatever the hosts do
        logger.warning("pods' key removal from attached hosts failed (%s)", type(exc).__name__)
        return answer
    if outcome["removed"] or outcome["pending"]:
        body = {**body, "attached_hosts": _for_actor(outcome, actor)}
    return status, body


def _answer(response: Any) -> Answer:
    """The ``(status, body)`` of a route's JSON response."""
    try:
        body = json.loads(response.text or "{}")
    except (TypeError, ValueError):
        body = {"error": "Could not save the setting.", "code": "config_write_failed"}
    return int(response.status), body if isinstance(body, dict) else {}


async def _change(state: Any, args: dict[str, Any] | None, actor: Actor) -> Answer:
    from kiro_crew.apps import host_pods_key as hpk
    from kiro_crew.cloud.pod_key_seam import POD_MODE_API_KEY
    from kiro_crew.dashboard.handlers import pod_sign_in

    replaced = state is not None and args is not None and bool(args.get("key"))
    withdraw = replaced
    async with _CHANGE:
        if state is not None and args is not None and args.get("mode") == POD_MODE_API_KEY:
            key_mode = await asyncio.to_thread(hpk.saved_key_mode)
            if key_mode is None:
                return 503, {"code": "config_unreadable", "error": hpk.MODE_UNREADABLE_NOTE}
            # A key withdrawn earlier, or the one being replaced, comes off every host that
            # may hold it, once the change is saved.
            withdraw = withdraw or not key_mode
        token = pod_sign_in._ACTOR_WORDS.set(actor.audit())
        try:
            if args is None:
                response = await pod_sign_in.remove_key(actor.caller, owner=actor.host_owner)
            else:
                response = await pod_sign_in.save_choice(args, actor.caller, owner=actor.host_owner)
        finally:
            pod_sign_in._ACTOR_WORDS.reset(token)
    return await _hosts_after(state, _answer(response), actor, withdraw=withdraw)


async def set_mode(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Save the pod sign-in choice (``pod_sign_in.set_mode`` and ``pod_sign_in.set_key``)."""
    return await _change(state, args, actor)


async def remove_key(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Delete the key saved for pods (``pod_sign_in.remove_key``)."""
    return await _change(state, None, actor)


__all__ = ["remove_key", "set_mode"]

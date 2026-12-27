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
removed) is never refused for the hosts: the hosts that may hold the key are marked once
it is saved, before another choice can be saved, and the key is taken off them
(``host_pods_key.remove_marked``). The answer names them in ``attached_hosts``:
``removed``, ``pending`` for a host that could not be reached now (its record keeps
``key_remove_pending`` and the removal runs on its next verb), and ``unreadable`` for a
launch record that could not be read, whose removal is decided at its next contact.
A new key (``pod_sign_in.set_key``) withdraws the one it replaces the same way, and so
does turning key mode back on after a withdrawal: the hosts are marked before the save
and the key is taken off them once it is saved, so the next ``up`` delivers the key again
and no pod boots with the old one. Such a change is refused, with nothing written, while a
launch record cannot be read (``launch_record_unreadable``), as no mark could reach a host
it holds; a refused save takes back the marks it made. An actor that is not the machine
owner gets the counts, never the ids, as those can name other apps' hosts.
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
#: Refused: a re-enable or a new key while a launch record cannot be read.
RECORD_UNREADABLE = "launch_record_unreadable"
RECORD_UNREADABLE_TEXT = (
    "A launch record cannot be read, so a machine that may hold the pods' key cannot be "
    "marked for its removal; fix or remove that file, then try again."
)


def _for_actor(outcome: dict, actor: Actor) -> dict:
    """*outcome* as *actor* may see it: the ids for the owner, else only their counts."""
    if actor.host_owner:
        return outcome
    return {key: len(ids) for key, ids in outcome.items()}


async def _hosts_after(state: Any, answer: Answer, actor: Actor, marked: Any) -> Answer:
    """*answer*, with the removal of the key from the hosts *marked* names (``None`` for a
    change that withdraws nothing, or was refused)."""
    from kiro_crew.apps import host_pods_key as hpk

    status, body = answer
    if marked is None:
        return answer
    try:
        outcome = await hpk.remove_marked(state, marked)
    except Exception as exc:  # noqa: BLE001 - the saved change stands whatever the hosts do
        logger.warning("pods' key removal from attached hosts failed (%s)", type(exc).__name__)
        return answer
    if any(outcome.values()):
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
    from kiro_crew.cloud import pod_key_seam
    from kiro_crew.dashboard.handlers import pod_sign_in

    withdraw = state is not None and args is not None and bool(args.get("key"))
    marked = None
    async with _CHANGE:
        if state is not None and args is not None:
            if args.get("mode") == pod_key_seam.POD_MODE_API_KEY:
                key_mode = await asyncio.to_thread(hpk.saved_key_mode)
                if key_mode is None:
                    return 503, {"code": "config_unreadable", "error": hpk.MODE_UNREADABLE_NOTE}
                # A key withdrawn earlier, or the one being replaced, comes off every host
                # that may hold it, marked before the save.
                withdraw = withdraw or not key_mode
        if withdraw:
            try:
                marked = await hpk.mark_for_removal(state, unless_unreadable=True)
            except Exception as exc:  # noqa: BLE001 - nothing is saved without its marks
                logger.warning("pods' key: could not mark the hosts (%s)", type(exc).__name__)
                return 500, {"code": "config_write_failed", "error": "Could not save the setting."}
            if marked.unreadable:
                return 503, {"code": RECORD_UNREADABLE, "error": RECORD_UNREADABLE_TEXT}
        token = pod_sign_in._ACTOR_WORDS.set(actor.audit())
        try:
            if args is None:
                response = await pod_sign_in.remove_key(actor.caller, owner=actor.host_owner)
            else:
                response = await pod_sign_in.save_choice(args, actor.caller, owner=actor.host_owner)
        finally:
            pod_sign_in._ACTOR_WORDS.reset(token)
        answer = _answer(response)
        if state is None:
            return answer
        if answer[0] != 200:
            if marked is not None:
                await hpk.unmark(state, marked.newly)
            return answer
        if marked is None and not await asyncio.to_thread(pod_key_seam.has_pod_key_to_send):
            # Marked before the lock goes, so a later choice and its deliveries see them.
            try:
                marked = await hpk.mark_for_removal(state)
            except Exception as exc:  # noqa: BLE001 - the saved change stands; the mode rules
                logger.warning("pods' key: could not mark the hosts (%s)", type(exc).__name__)
    return await _hosts_after(state, answer, actor, marked)


async def set_mode(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Save the pod sign-in choice (``pod_sign_in.set_mode`` and ``pod_sign_in.set_key``)."""
    return await _change(state, args, actor)


async def remove_key(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Delete the key saved for pods (``pod_sign_in.remove_key``)."""
    return await _change(state, None, actor)


__all__ = ["remove_key", "set_mode"]

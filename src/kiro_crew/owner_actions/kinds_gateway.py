"""The gateway owner actions: restart the gateway, and cut over to another checkout.

Both run the same code the owner's page reaches:

* ``gateway.restart``: ``{}``, the restart behind ``POST /api/restart``
  (``updates_apply._start_gateway_restart``), forced as the owner's click is: the asking
  turn is running work, and the restart ends it. The restart records the chats it cuts,
  and the next start resumes them;
* ``gateway.cutover``: ``{path, undo, target, cancels?, cancels_restore?}``, the live-target cutover behind
  ``POST /api/gateway/live-target/cutover`` (``gateway_cutover.run_cutover``), whose
  audit row gains the actor's words. *target* is the checkout the owner's line named,
  and *cancels* the staged checkout a cancel drops (asking to make the running checkout
  live while another is staged: :func:`plan_of` reads both plans the same way for the
  question and for the yes). A dry run that now names another refuses ``facts_changed``
  and changes nothing; the cutover then runs on *target*, the resolved checkout the
  owner saw and the dry run just named, never on *path* again, so a link in *path*
  swapped after the yes cannot pick another checkout. A cancel runs on *path*, bound to
  the stage it named (``expected_staged``), and restarts nothing. *cancels_restore*
  marks the take-back of a Restore installed build that waits on its restart: it runs
  on *target*, the running checkout, and restarts nothing either.

The line the asking chat reads about either (``notes.ENDS_TURN``) is kept before they run,
by the request flow.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.owner_actions.model import Actor

logger = logging.getLogger(__name__)

Answer = tuple[int, dict[str, Any]]

RESTART_OPERATION = "gateway.restart"
#: The request flow's own code for a fact that changed (``requests.FACTS_CHANGED``).
FACTS_CHANGED = "facts_changed"


def plan_of(plan: dict[str, Any], path: str) -> tuple[str, str, bool]:
    """``(target, cancels, cancels_restore)`` of a ``make_live`` dry run: the checkout it
    makes live (or keeps live), for the cancel of a staged cutover the staged checkout it
    drops (``""`` otherwise), and whether it takes back a Restore installed build that
    waits on its restart. *path* stands in for a plan that names no target."""
    steps = plan.get("plan") or {}
    if steps.get("action") == "cancel_staged_cutover":
        keeps = str(steps.get("keeps_live_target") or path)
        return keeps, str(steps.get("staged_target") or ""), False
    if steps.get("action") == "cancel_restore_installed":
        return str(steps.get("keeps_live_target") or path), "", True
    return str(steps.get("target") or path), "", False


def _answer(response: Any) -> Answer:
    try:
        body = json.loads(response.text or "{}")
    except (TypeError, ValueError):
        body = {}
    return int(response.status), body if isinstance(body, dict) else {}


async def restart(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Restart the gateway (``gateway.restart``)."""
    from kiro_crew.dashboard.handlers.updates_apply import _start_gateway_restart
    from kiro_crew.owner_actions.kinds_hosts import _audit

    del args
    status, body = _answer(
        await _start_gateway_restart(state, force=True, refusal_caller=actor.caller)
    )
    ok = 200 <= status < 300
    _audit(
        actor,
        RESTART_OPERATION,
        "success" if ok else "denied",
        "gateway",
        "" if ok else str(body.get("code") or body.get("error") or ""),
    )
    return status, body


async def cutover(state: Any, args: dict[str, Any], actor: Actor) -> Answer:
    """Make another checkout live and restart into it (``gateway.cutover``)."""
    from kiro_crew.dashboard.handlers.gateway_cutover import run_cutover
    from kiro_crew.gateway_cutover import cutover as live

    del state
    undo = bool(args.get("undo"))
    plan = await live.make_live(args["path"], True, undo=undo)
    now = plan_of(plan, args["path"]) if plan.get("ok") else ("", "", False)
    cancels = str(args.get("cancels") or "")
    if now != (args.get("target"), cancels, bool(args.get("cancels_restore"))):
        return 409, {
            "ok": False,
            "code": FACTS_CHANGED,
            "error": "the checkout this would make live is not the one the owner saw",
        }
    result = await run_cutover(
        args["path"] if cancels else str(args["target"]),
        dry_run=False,
        expected_staged=cancels or None,
        undo=undo,
        caller=actor.caller,
        actor_words=actor.audit(),
    )
    return (200 if result.get("ok") else 409), result


__all__ = ["RESTART_OPERATION", "cutover", "plan_of", "restart"]

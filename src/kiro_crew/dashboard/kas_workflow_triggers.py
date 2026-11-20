"""What the dashboard does for Kiro Workflows without a request.

- The router (:mod:`kiro_crew.kas_workflows.router`) moves its ``revision`` on
  every change a surface would render. The dashboard pushes that number to
  owner sockets over ``/api/ws`` as one coalesced ``kas_workflow_revision``
  frame, and a client re-reads ``GET /api/workflows/kas/state`` when it
  arrives. The frame carries only the integer: the routes stay the one place
  run data is served from, redacted.
- A chat's approval mode changing re-decides the step approvals held under its
  previous mode (:func:`recheck_step_approvals`), from the mode route and the
  approval card's Trust, Trust-reads and YOLO presses.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any, Callable

from kiro_crew.kas_workflows import chat as kas_chat

logger = logging.getLogger(__name__)

#: The ``/api/ws`` frame type (owner sockets only, ``ws_event_scope._OWNER_ONLY_EVENTS``).
KAS_REVISION_FRAME = "kas_workflow_revision"

#: The coalescing window: the first move after a quiet window is sent at once,
#: later moves inside it are folded into one trailing frame with the latest value.
REVISION_PUSH_WINDOW_SECS = 0.25

Scheduler = Callable[[float, Callable[[], None]], Any]


def revision_publisher(
    state: Any,
    *,
    window_secs: float = REVISION_PUSH_WINDOW_SECS,
    schedule: Scheduler | None = None,
) -> Callable[[int], None]:
    """The router's ``changed`` hook for *state*: push each revision, coalesced.

    Leading plus trailing edge, the shape ``push_slots_update`` uses: a move
    after a quiet window is broadcast at once and arms one window; moves inside
    the window only record the latest value, and the window's end sends it once
    and re-arms while moves keep coming. *schedule* is ``loop.call_later`` of the
    running loop unless a caller supplies one; with no running loop and no
    window armed, the frame is sent inline, uncoalesced. Returns at once, as the
    hook must: it runs inside the router's own state changes.
    """
    latest = 0
    armed = False
    owed = False

    def send() -> None:
        try:
            state.broadcast_ws_owners(KAS_REVISION_FRAME, {"revision": latest})
        except Exception:  # noqa: BLE001 -- a lost frame costs a redraw, never the run
            logger.debug("kas_workflow_revision push failed", exc_info=True)

    def arm(scheduler: Scheduler) -> None:
        nonlocal armed
        armed = True

        def flush() -> None:
            nonlocal armed, owed
            if not owed:
                armed = False
                return
            owed = False
            send()
            arm(scheduler)

        scheduler(window_secs, flush)

    def publish(revision: int) -> None:
        nonlocal latest, owed
        latest = revision
        if armed:
            owed = True
            return
        scheduler = schedule
        if scheduler is None:
            try:
                scheduler = asyncio.get_running_loop().call_later
            except RuntimeError:
                send()
                return
        send()
        arm(scheduler)

    return publish


async def recheck_step_approvals() -> int:
    """Re-decide held step approvals under their chats' current mode; how many were answered.

    Called after a chat's approval mode changes. The router skips every held
    approval whose chat's mode did not change, so one call covers every chat.
    Nothing is decided while ``agent.kas_workflows`` is off: a held step then
    waits for a person. A gateway holding no approval reads no config. Never
    raises, so a mode change never fails on it.
    """
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    try:
        if router is None or not router.approvals():
            return 0
        if not await asyncio.to_thread(kas_chat.chat_workflows_enabled):
            return 0
        return int(await router.recheck_pending())
    except Exception:  # noqa: BLE001 -- the mode change already took; a held step waits
        logger.debug("KAS step approval recheck failed", exc_info=True)
        return 0


def install_kas_workflow_triggers(state: Any) -> None:
    """Give the router *state*'s hooks: bell notes, marker rows and the revision push.

    Installing again replaces the earlier install.
    """
    from kiro_crew.kas_workflows.router import dashboard_hooks, install_dashboard_hooks

    hooks = dataclasses.replace(dashboard_hooks(state), changed=revision_publisher(state))
    install_dashboard_hooks(hooks)


def uninstall_kas_workflow_triggers() -> None:
    """Remove what :func:`install_kas_workflow_triggers` installed; a no-op when none is."""
    from kiro_crew.kas_workflows.router import install_dashboard_hooks

    install_dashboard_hooks(None)


__all__ = [
    "KAS_REVISION_FRAME",
    "REVISION_PUSH_WINDOW_SECS",
    "install_kas_workflow_triggers",
    "recheck_step_approvals",
    "revision_publisher",
    "uninstall_kas_workflow_triggers",
]

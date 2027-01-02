"""The one bell note that says apps' unattended tasks run on KAS, not the chosen harness.

A cold unattended task on a harness whose permission requests are not known is sent to
KAS (``agent_turn_unattended.unattended_backend_override``) while every chat stays on the
owner's harness. The owner is told once per data home, right before the first such claim.
The note names no account: KAS may sign in with a workload identity or a key instead of
the owner's. The marker is written only once the note is stored, so a failed or interrupted
delivery is tried again by the next such task. The note has no key: an agent publishes and
dismisses by key under the same source, so a keyed one could be replaced or taken down.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.config.paths import config_dir
from kiro_crew.crewmate_harness import harness_label
from kiro_crew.notifications.bus import _MAX_BODY_LEN, NotificationPayload

logger = logging.getLogger(__name__)

#: Written once per data home, after the note is stored.
MARKER_FILENAME = "announced-unattended-tasks-on-kas"

NOTE_CHANNEL = "system.agent"
NOTE_URL = "/settings/agent"
#: The id of the note's dashboard copy.
NOTE_ID = "unattended_tasks_on_kas"


def _body(label: str, kas: str) -> str:
    return (
        f"Unattended tasks from {label} and other apps use {kas}, not the agent "
        "picked in Settings → Agent Harness. Your chats keep that agent."
    )


async def deliver(state: Any, app: str) -> bool:
    """Post the note to *state*'s bell for *app*'s task, once per data home. ON the loop.

    Returns whether it was stored. Never raises: an informational note must not fail
    the task.
    """
    bus = getattr(state, "notification_bus", None)
    if bus is None:
        return False
    try:
        marker = await asyncio.to_thread(config_dir) / MARKER_FILENAME
        if await asyncio.to_thread(marker.exists):
            return False
        # Deferred: gateway boot imports this module's caller.
        from kiro_crew.apps.manager import _app_display_name
        from kiro_crew.dashboard.source_providers.adf import _md_inline_code

        # The bell renders Markdown and the app's author wrote the name: a code span keeps
        # it literal.
        label = _md_inline_code(await asyncio.to_thread(_app_display_name, app))
        kas = harness_label("kas")
        if len(_body(label, kas)) > _MAX_BODY_LEN:
            label = app  # The manifest does not bound the name; the bus refuses the note.
        bus.push(
            NotificationPayload(
                source="system",
                channel=NOTE_CHANNEL,
                title=f"Unattended app tasks now use {kas}",
                body=_body(label, kas),
                url=NOTE_URL,
                i18n={"id": NOTE_ID, "params": {"app": label}},
                # Said once per install, so Smart notification lists it until it is read.
                waits_on_person=True,
            )
        )
        # Answers whether the note was written to the bell's history.
        if not await state.last_notification_persist:
            logger.warning("the unattended tasks notice was not stored")
            return False
        await asyncio.to_thread(marker.touch, 0o600)
    except Exception:  # noqa: BLE001 - an informational note must never fail a task
        logger.warning("could not deliver the unattended tasks notice", exc_info=True)
        return False
    return True

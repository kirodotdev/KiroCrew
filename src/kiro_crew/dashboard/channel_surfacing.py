"""``dashboard.surface_channel_sessions`` applied to a running dashboard.

The channel reconciler (``channel_slots.channel_slot_reconciler``) is what puts
Slack, Discord and other channel conversations in the chat list. The boot restore
starts it when the setting is on; :func:`apply_channel_surfacing` starts it when the
setting is turned on later and stops it when the setting is turned off, leaving the
list as a boot with surfacing off leaves it: no channel holds, the rebuild finished
and the restore's progress ended. A row already in the list stays until it is
closed. A change saved before the boot restore reaches the reconciler's start is the
restore's to apply, since it reads the live value there.

Instance fields written: ``_channel_slot_reconciler``.

Instance fields read: ``_channel_slot_reconciler``, ``owed_slot_keys_known``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


def apply_channel_surfacing(state: Any, dashboard_cfg: Any) -> None:
    """Start or stop the channel reconciler to match *dashboard_cfg*."""
    known = getattr(state, "owed_slot_keys_known", None)
    if known is None or not known.is_set():
        return
    task: asyncio.Task[None] | None = getattr(state, "_channel_slot_reconciler", None)
    running = task is not None and not task.done()
    if bool(getattr(dashboard_cfg, "surface_channel_sessions", True)):
        if running:
            return
        from kiro_crew.dashboard import channel_slots

        window = int(getattr(dashboard_cfg, "restore_window_minutes", 30))
        state._channel_slot_reconciler = asyncio.create_task(
            channel_slots.channel_slot_reconciler(state, window)
        )
        logger.info("channel conversations surfaced in the chat list")
        return
    if task is None or not running:
        return
    task.cancel()
    state._channel_slot_reconciler = None
    state.replace_channel_slot_holds((), hold_channels=False)
    state.finish_slot_list_rebuild()
    state.end_restore_progress()
    logger.info("channel conversations no longer surfaced in the chat list")

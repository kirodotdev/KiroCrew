"""The gateway's applier for the ``channel_servers`` settings that take effect while it runs.

``servers`` goes to the running channel host (:func:`boot.apply_saved_servers`), on a
task of its own because a server start may take :data:`boot.APPLY_WAIT_SECS`;
``auto_event_subscriptions`` and ``auto_event_sessions`` go to the auto events
supervisor (:func:`auto_boot.apply_auto_events`); ``inboxes`` to the inbox pumps
(:func:`inbox_worker.apply_inboxes`). ``wakes``, ``webhook_inbox`` and
``webhook_wake_inbox`` are read at start.

Until the gateway's boot has started the channel servers a change is deferred: the
boot starts them from the config it loaded, and the watcher's retry then applies what
was saved since. Imported only once one of :data:`PATHS` changed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.config.live import ConfigChange

logger = logging.getLogger(__name__)

SERVERS = "channel_servers.servers"
AUTO_SUBSCRIPTIONS = "channel_servers.auto_event_subscriptions"
AUTO_SESSIONS = "channel_servers.auto_event_sessions"
INBOXES = "channel_servers.inboxes"
#: What the applier subscribes to.
PATHS = (SERVERS, AUTO_SUBSCRIPTIONS, AUTO_SESSIONS, INBOXES)


def servers_wait_for_a_restart(cfg: Any) -> bool:
    """Whether a saved ``servers`` change waits for a gateway restart under *cfg*.

    With Slack over the relay (``slack.transport: relay``) the running host applies
    nothing live (:func:`boot.apply_saved_servers`), so ``kirocrew config`` names the
    restart for it, as the Bots page does.
    """
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    return getattr(getattr(cfg, "slack", None), "transport", "") == SLACK_TRANSPORT_RELAY


async def _apply_servers(orch: Any, paths: frozenset[str], subscription: str) -> None:
    from kiro_crew.channel_host.boot import apply_saved_servers
    from kiro_crew.config import live

    try:
        await apply_saved_servers(orch)
    except Exception:  # noqa: BLE001 - what runs keeps running; the next tick retries
        logger.warning("channel host: the saved channel servers were not applied", exc_info=True)
        live.redeliver(subscription, paths)


async def apply_channel_servers(orch: Any, change: "ConfigChange", *, subscription: str) -> None:
    """Apply each of :data:`PATHS` that *change* touched to what *orch* runs.

    *subscription* is the name the applier is subscribed under: a ``servers`` apply
    that fails on its task has the watcher deliver its paths again under that name.
    """
    from kiro_crew.config.live import ConfigDeferred
    from kiro_crew.config.resolution import degraded_now

    deferred = [p for pre in PATHS for p in change.under(pre)]
    if not getattr(orch, "_channel_servers_started", False):
        raise ConfigDeferred(deferred)
    if "channel_servers" in degraded_now(change.new):
        # The host runs the table as the file holds it, so an entry that did not load
        # would read as removed and its server would stop: the change waits for the
        # read that loads every entry, and applies then.
        raise ConfigDeferred(deferred)
    section = change.new.channel_servers
    if change.touched(SERVERS):
        task = asyncio.create_task(
            _apply_servers(orch, change.under(SERVERS), subscription),
            name="channel-servers-apply",
        )
        orch._background_tasks.add(task)
        task.add_done_callback(orch._background_tasks.discard)
    if change.touched(AUTO_SUBSCRIPTIONS, AUTO_SESSIONS):
        from kiro_crew.channel_host.auto_boot import apply_auto_events

        if apply_auto_events(orch, section):
            logger.info("auto events: the saved subscriptions and sessions are in force")
    if change.touched(INBOXES) and (section.inboxes or getattr(orch, "_inbox_tasks", None)):
        from kiro_crew.channel_host.inbox_worker import apply_inboxes

        await apply_inboxes(orch, section.inboxes)
        logger.info("inboxes: serving %d saved inbox(es)", len(orch._inbox_tasks))

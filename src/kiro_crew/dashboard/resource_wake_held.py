"""Whether a resource wake may still run: its session holds its subscription, unpaused.

One question for both roads a resource wake takes into a chat: the chat's own queue
(``chat_turn.steer_queue._drop_stale_resource_wakes``) and the chat's wake-up inbox
(``channel_host.wake_batch``). The subscription service is read from ``sys.modules`` only,
so asking never imports it.
"""

from __future__ import annotations

import sys


def subscription_held(
    session_key: str, subscription_id: object, *, need_loaded: bool = True
) -> bool | None:
    """True while *session_key* holds *subscription_id* and it is not paused; False when it
    does not. None when nobody can tell: no subscription service runs or, with *need_loaded*,
    it has not loaded its store yet or the store it loaded was unreadable (an empty list is
    then no proof). The chat's queue asks without *need_loaded*: it drops any wake not known
    to be held."""
    module = sys.modules.get("kiro_crew.mcp_gateway.resource_subscriptions")
    try:
        service = module.active_service() if module is not None else None
    except Exception:  # noqa: BLE001 - unreadable is "cannot tell"
        return None
    if service is None:
        return None
    if need_loaded and (
        getattr(service, "started", True) is not True
        or getattr(service, "store_unreadable", False) is not False
    ):
        return None
    if not isinstance(subscription_id, str) or not subscription_id:
        return False
    try:
        found = service.find_subscription(session_key, subscription_id)
        if found is None:
            return False
        record, uri = found
        return not service.paused(session_key, record.server, uri)
    except Exception:  # noqa: BLE001 - unreadable is "cannot tell"
        return None

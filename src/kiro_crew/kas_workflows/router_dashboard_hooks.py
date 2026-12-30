"""The hooks a dashboard gives the KAS workflow router (``router.dashboard_hooks``)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from kiro_crew.kas_workflows.router_base import DashboardHooks


def dashboard_hooks(state: Any) -> DashboardHooks:
    """The hooks a dashboard *state* gives the router: bell notes and marker rows.

    - A held step ask becomes one ``system.approval`` note (critical, never
      muted) that opens its chat; once the ask is gone the note is marked read.
    - A run's outcome and its steps' notes become one ``notice`` row each in
      the run's chat, when that chat is open.
    - A note that wakes no turn, from a run that is not the chat's own, sets that
      chat's ``_others_wrote`` and its ``_wake_foreign_wrote``
      (``deny_override.mark_wake_foreign``), when that chat is open.
    """
    from urllib.parse import quote

    def notify(key: str, slot_key: str, title: str, body: str, meta: Mapping[str, Any]) -> None:
        state.notify(
            "approval",
            title,
            body,
            meta={**dict(meta), "slot": slot_key},
            kas_ask=key,
            url=f"/chat?slot={quote(slot_key, safe='')}",
            channel="system.approval",
            publisher_session=slot_key,
        )

    def retire(key: str) -> None:
        stamps = [
            note.get("ts")
            for note in list(getattr(state, "_notification_log", []) or [])
            if note.get("kas_ask") == key and not note.get("acked")
        ]
        for ts in stamps:
            if isinstance(ts, str) and ts:
                try:
                    asyncio.get_running_loop().create_task(state.ack_notification(ts))
                except RuntimeError:  # no loop: nothing is watching the bell either
                    return

    def append_marker(slot_key: str, content: str, meta: Mapping[str, Any]) -> bool:
        slot = state.get_slot(slot_key)
        if slot is None:
            return False
        from kiro_crew.dashboard.state import append_and_surface

        append_and_surface(state, slot, "notice", content, "msg msg-info", meta=dict(meta))
        return True

    def mark_others_wrote(slot_key: str) -> None:
        slot = state.get_slot(slot_key)
        if slot is not None:
            from kiro_crew.dashboard import deny_override

            # Both count only under the Shared Crew preview: a teammate may then steer the
            # chat (``others_may_steer``), and its job wakes take no Trust or YOLO
            # (``background_tasks.wake_withholds_grants``).
            deny_override.mark_others_wrote(slot)
            deny_override.mark_wake_foreign(slot)

    return DashboardHooks(
        notify=notify,
        retire=retire,
        append_marker=append_marker,
        mark_others_wrote=mark_others_wrote,
    )

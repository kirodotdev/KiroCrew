"""The rows ``ScriptContext.list_sessions()`` returns, projected from the slot list.

``GET /api/chat/slots`` is the sidebar's own frame and has no contract of its own.
This projection is the contract: a script reads these fields, and a rename in the
slot frame breaks ``test/test_cron_session_rows.py`` instead of a script.
"""

from __future__ import annotations

import logging
from collections.abc import Set
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("kiro_crew.cron_script")

#: The values of a row's ``status``, most urgent first. A row takes the first one
#: whose condition holds, so a running turn that asks for an approval reads as
#: ``awaiting_approval``, not ``working``.
SESSION_STATUSES = (
    "awaiting_approval",
    "awaiting_answer",
    "working",
    "awaiting_choice",
    "interrupted",
    "idle",
)

# The sidebar's bound on a ``created_by`` walk (``isSlotMutedByCreator``).
_CREATOR_DEPTH = 64


def muted_apps_from_config() -> frozenset[str] | None:
    """The apps whose sessions the person muted (``apps.<name>.mute_sessions``).

    Read from ``config.json`` through the loader, as other in-sandbox readers of a
    dashboard setting do: ``GET /api/config/kirocrew``, where the sidebar reads it,
    is cookie-only. ``None`` when the config cannot be read, which the badge rule
    treats as the sidebar treats a config it has not loaded yet.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        apps = KiroCrewConfig.load().apps
        return frozenset(name for name, app in apps.items() if app.mute_sessions)
    except Exception as exc:  # the rows still list; unread falls back to the strict rule
        logger.warning("list_sessions(): could not read the app mutes: %s", exc)
        return None


def session_state_rows(
    slots: list[Any], muted_apps: Set[str] | None = frozenset()
) -> list[dict[str, Any]]:
    """One row per dashboard chat a script may list, in the slot list's order.

    Incognito and temporary chats, and chats born in a channel thread, are left
    out: their owner chose not to keep them, or they live in the channel.
    *muted_apps* is the set ``muted_apps_from_config`` returns; ``None`` means it
    is unknown. A row's ``unread`` is ``None`` when its read state is unknown
    (no ``read_epoch``), as for every row an app or crew-member caller lists.
    """
    by_key = {
        str(slot["key"]): slot for slot in slots if isinstance(slot, dict) and slot.get("key")
    }
    rows = []
    for slot in slots:
        if not isinstance(slot, dict) or not _listed(slot):
            continue
        rows.append(
            {
                "slot": str(slot.get("key") or ""),
                "title": str(slot.get("title") or slot.get("label") or ""),
                "folder_id": str(slot.get("folder_id") or ""),
                "status": _status(slot),
                "unread": _unread(slot, by_key, muted_apps),
                "last_activity": _ts(slot.get("last_activity_ts")),
                "last_reply": _ts(slot.get("last_agent_ts")),
            }
        )
    return rows


def _listed(slot: dict[str, Any]) -> bool:
    if not slot.get("key"):
        return False
    if (slot.get("memory_mode") or "persistent") != "persistent":
        return False
    return not (slot.get("slack_origin_channel") or slot.get("slack_origin_thread_ts"))


def _status(slot: dict[str, Any]) -> str:
    if slot.get("pending_approval"):
        return "awaiting_approval"
    if slot.get("needs_input"):
        return "awaiting_answer"
    if slot.get("running"):
        return "working"
    if slot.get("has_options"):
        return "awaiting_choice"
    if slot.get("interrupted"):
        return "interrupted"
    return "idle"


def _unread(
    slot: dict[str, Any], by_key: dict[str, dict[str, Any]], muted_apps: Set[str] | None
) -> bool | None:
    """The sidebar's own-row badge rule (``badgeMissed`` in
    ``website/src/hooks/websocket/serverReads.ts``) with "badge only when done or
    waiting" off.

    ``None`` when the row has no read epoch: the read state is unknown, either
    because the gateway has not loaded the read times yet or because the caller
    is an app or crew member, whose list the gateway strips of the person's read
    times (``PIN_ORDER_FIELDS``). A muted chat badges nothing unless its last
    turn failed and the app mutes are known. With the app mutes unknown, every
    app counts as muting, as in the sidebar.
    """
    epoch = _parsed(slot.get("read_epoch"))
    if epoch is None:
        return None
    candidate = _parsed(slot.get("unread_ts"))
    if candidate is None:
        return False
    read = _parsed(slot.get("last_read_ts"))
    floor = max(epoch, read) if read is not None else epoch
    if candidate <= floor:
        return False
    apps = (
        muted_apps
        if muted_apps is not None
        else {str(s["app"]) for s in by_key.values() if s.get("app")}
    )
    if _muted(slot, by_key, apps):
        return muted_apps is not None and bool(slot.get("unread_failed"))
    return True


def _muted(slot: dict[str, Any], by_key: dict[str, dict[str, Any]], apps: Set[str]) -> bool:
    """``isSlotMuted`` (``website/src/hooks/sessionMute.ts``): the row's own mute,
    its app's mute, or ``mutes_opened`` or a muted app on a session up its
    ``created_by`` chain. A creator missing from the list, or a cycle, ends the walk."""
    if slot.get("muted") or (slot.get("app") and slot["app"] in apps):
        return True
    seen = {str(slot.get("key") or "")}
    cursor = str(slot.get("created_by") or "")
    for _ in range(_CREATOR_DEPTH):
        if not cursor or cursor in seen:
            return False
        seen.add(cursor)
        ancestor = by_key.get(cursor)
        if ancestor is None:
            return False
        if ancestor.get("mutes_opened") or (ancestor.get("app") and ancestor["app"] in apps):
            return True
        cursor = str(ancestor.get("created_by") or "")
    return False


def _ts(value: object) -> str:
    return value if isinstance(value, str) else ""


def _parsed(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # The gateway writes UTC; a naive value is read as UTC so the two compare.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed

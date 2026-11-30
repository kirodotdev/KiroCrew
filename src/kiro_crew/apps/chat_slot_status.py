"""The read-only status of an app's own chat slot, with no transcript (seam level 24).

An app that drives worker slots needs to know whether each one is busy, queued,
waiting on a person or interrupted, to paint its own board or decide whether to wake
it. The slot's public serializer (``to_dict``, the sidebar row) already answers that,
but it also carries the rows, the last message and the link previews, so handing the
row to an app would hand over the transcript. :func:`slot_status` keeps only the
answers about the slot's state and its configuration, and the role of each row with
none of its text.

``ChatSlotSDK.status`` is the one caller, after its own ownership check.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The fields of the slot's sidebar row (``slot_projection``) a status carries, each
#: about the slot's state rather than its content.
STATUS_ROW_FIELDS: tuple[str, ...] = (
    "running",
    "admission_queued",
    "queue_depth",
    "stopping",
    "compacting",
    "pending_approval",
    "needs_input",
    "waiting_for_input",
    "needs_full_chat",
    "interrupted",
    "created",
    "last_activity_ts",
)

#: The slot's own configuration a status carries.
STATUS_SLOT_FIELDS: tuple[str, ...] = ("agent", "workspace", "model")


def _row(slot: Any) -> dict[str, Any]:
    """The slot's sidebar row, or ``{}`` when it has none or it cannot be built."""
    to_dict = getattr(slot, "to_dict", None)
    if not callable(to_dict):
        return {}
    try:
        row = to_dict()
    except Exception:  # noqa: BLE001 - a status degrades to the attributes, never raises
        logger.debug("a slot row could not be built for its status", exc_info=True)
        return {}
    return row if isinstance(row, dict) else {}


def _loaded_rows(slot: Any) -> list[Any]:
    """The rows *slot* holds in memory, never loading a pending window.

    ``_ChatSlot.messages`` reads a restored row's transcript from disk on first use, so a
    status read on the event loop takes ``loaded_messages()``, the copy the save path
    reads; a slot without it answers its rows unless its window is pending.
    """
    loaded = getattr(slot, "loaded_messages", None)
    if callable(loaded):
        rows = loaded()
        return list(rows) if isinstance(rows, list) else []
    if getattr(slot, "window_pending", False) is True:
        return []
    return list(getattr(slot, "messages", None) or [])


def _role(message: Any) -> str:
    role = message.get("role") if isinstance(message, dict) else getattr(message, "role", "")
    return role if isinstance(role, str) else ""


def slot_status(slot: Any) -> dict[str, Any]:
    """*slot*'s state, configuration and row roles, with no row text.

    The state fields come from the slot's own sidebar row (:data:`STATUS_ROW_FIELDS`),
    so ``pending_approval`` and ``needs_input`` are the dashboard's answers, not a read
    of the slot's private futures. When the row cannot be built, ``running`` falls back
    to the slot's own property and every other state field is ``None``. ``roles`` is
    the role of each row the slot holds in memory, oldest first, read without loading
    anything; ``window_pending`` says a slot restored as a sidebar row has not had its
    rows read in yet, so ``roles`` is empty until ``ChatSlotSDK.open`` or ``restore``
    reads them, off the event loop.
    """
    row = _row(slot)
    status: dict[str, Any] = {"key": str(getattr(slot, "key", "") or "")}
    for field in STATUS_ROW_FIELDS:
        status[field] = row.get(field)
    if status["running"] is None:
        status["running"] = bool(getattr(slot, "running", False))
    for field in STATUS_SLOT_FIELDS:
        value = getattr(slot, field, "")
        status[field] = value if isinstance(value, str) else ""
    status["roles"] = [_role(message) for message in _loaded_rows(slot)]
    status["window_pending"] = getattr(slot, "window_pending", False) is True
    return status


__all__ = ["STATUS_ROW_FIELDS", "STATUS_SLOT_FIELDS", "slot_status"]

"""Tell the person a browser step waits for them, wherever they are looking.

A step waiting on a chat's live browser view (``browser_harness.step_approval``) is
seen only by someone looking at that chat. While it waits this sets two signals,
and clears both when it settles:

* the chat's waiting mark: a status-only blocking record on the slot, the one an
  agent question sets (``mark_question_pending``), so the Sessions row shows that
  the chat waits for the person;
* one bell note on ``system.approval`` linking to the chat. The bell's own delivery
  also sends it to a subscribed phone (Web Push).

The browser ``ask`` op's sheet could call the same two functions; it does not.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: The bell copy's id (``website/src/components/notifications/notifMeta.tsx``).
I18N_ID = "browser_step_waiting"
#: The note's kind: the bell shows it as a plain note with its Open link.
NOTE_KIND = "browser_step"
#: The longest chat title the note names.
_TITLE_MAX = 80
#: Notes in flight to the dismiss, held so the loop keeps them until done.
_DISMISSING: set["asyncio.Task[Any]"] = set()


def _key(wait_id: str) -> str:
    return f"browser-step:{wait_id}"


def step_waiting(state: Any, slot_key: str, wait_id: str, chat_title: str = "") -> None:
    """Mark *slot_key* as waiting on the person and ring the bell once. Never raises."""
    try:
        state.mark_question_pending(slot_key, blocking=True, card_id=wait_id)
    except Exception:  # noqa: BLE001 - the step still waits on its view
        logger.warning("browser step: the chat's waiting mark was not set", exc_info=True)
    try:
        from kiro_crew.notifications.bus import NotificationPayload

        title = " ".join(str(chat_title or "").split())[:_TITLE_MAX]
        state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel="system.approval",
                # Not ``approval``: the bell draws Approve / Reject for that kind,
                # and this note is answered on the browser view, not in the bell.
                kind=NOTE_KIND,
                title=f"A browser step waits for you in {title or slot_key}",
                body="Open the chat to allow or deny it.",
                url=f"/chat?sid={quote(slot_key, safe='')}",
                key=_key(wait_id),
                i18n={"id": I18N_ID, "params": {"chat": title or slot_key}},
            )
        )
    except Exception:  # noqa: BLE001 - a note never fails the step
        logger.warning("browser step: the waiting note was not sent", exc_info=True)


def step_settled(state: Any, slot_key: str, wait_id: str) -> None:
    """Clear what :func:`step_waiting` set. Never raises; the bell's dismiss runs as a task."""
    try:
        state.clear_question_pending(slot_key, blocking=True, card_id=wait_id)
    except Exception:  # noqa: BLE001
        logger.warning("browser step: the chat's waiting mark was not cleared", exc_info=True)
    dismiss = getattr(state, "dismiss_notification", None)
    if not callable(dismiss):
        return
    try:
        task = asyncio.get_running_loop().create_task(dismiss(source="system", key=_key(wait_id)))
    except RuntimeError:
        return  # No loop: nothing was pushed to dismiss.
    _DISMISSING.add(task)
    task.add_done_callback(_DISMISSING.discard)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


__all__ = ["I18N_ID", "step_settled", "step_waiting"]

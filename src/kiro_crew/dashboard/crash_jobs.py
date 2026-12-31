"""What a chat is told of its background jobs after Kiro Crew was killed.

A stop ends the running jobs and says so in their chats (``background_tasks.gateway_stopping``).
A kill or a crash runs no stop, so the same is kept while the jobs run, in the record of the
open approval cards (:mod:`kiro_crew.dashboard.approval_news`, "across a crash"), and the next
start writes the rows. No turn starts and no job runs again: after a crash no chat goes on by
itself. A chat's own agent needs no note, since KAS tells it how the job ended as its session
loads. The conductor of a worker does: nothing else tells it that the worker waits for a job
that is gone.

The record is a hint for a dead process, never the authority for a job's state: it is
written just after the change it follows. A kill in that moment names a job that had just
ended, so the texts ask to look at how it ended and never say that it was lost.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt

#: What the note to a conductor opens with. A stop keeps an unread one for the next start.
NOTE_PREFIX = "[Background jobs cut off]"

_NOTICE = (
    "⚠ Look at how the {count} background job(s) of this chat ended: Kiro Crew stopped without "
    "warning while they ran. Run again only what did not finish. This chat does not go on by "
    "itself; send a message to go on."
)


def keep(state: Any) -> None:
    """The jobs that run now changed, or Kiro Crew began to stop one: keep what their chats
    are told if Kiro Crew is killed."""
    from kiro_crew.dashboard import approval_news

    approval_news.note_open_cards(state)


def open_items(state: Any, lineage: Any = None) -> list[dict[str, Any]]:
    """What each chat with a running job, and its conductor, is told after a crash.

    *lineage* is ``approval_news._lineage``'s answer when the caller has read it.
    """
    from kiro_crew.agent_sdk.background_settle import provider_for_session
    from kiro_crew.dashboard import approval_news
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    items: list[dict[str, Any]] = []
    for slot_key, session_id in list(dash_bt._registry(state)["sid_by_slot"].items()):
        slot = state._slots.get(slot_key)
        # A cron or sub-agent run reads its jobs itself. An incognito chat never comes back.
        if slot is None or slot.memory_mode != "persistent" or provider_for_session(session_id):
            continue
        # A job Kiro Crew is stopping has its row already.
        count = sum(
            t.backend == bt.BACKEND_KAS and t.stop_reason not in bt.CREW_STOP_REASONS
            for t in bt.STORE.running(session_id)
        )
        if not count:
            continue
        items.append(
            {
                "slot": slot_key,
                "session": effective_session_key(slot),
                "row": _NOTICE.format(count=count),
                "kind": dash_bt._STOP_ROW["kind"],
            }
        )
        lineage = lineage or approval_news._lineage(state)
        conductor = approval_news.conductor_of(state, slot, lineage)
        if conductor is not None and conductor.memory_mode == "persistent":
            items.append(
                {
                    "slot": conductor.key,
                    "session": effective_session_key(conductor),
                    "text": _conductor_text(slot_key),
                    "row": _conductor_row(slot),
                    "kind": dash_bt._STOP_ROW["kind"],
                }
            )
    return items


def _conductor_text(worker: str) -> str:
    return (
        f"{NOTE_PREFIX}\nKiro Crew stopped without warning while your worker session {worker} "
        "had background jobs running. How they ended is not known, and that worker does not go on "
        "by itself. Read its last messages, look at what the jobs left, and send it a message "
        "to go on if its task still needs it."
    )


def _conductor_row(slot: Any) -> str:
    return (
        f'⚠ The chat "{slot.title or slot.key}" had background jobs running when Kiro Crew '
        "stopped without warning, and does not go on by itself. Send a message to go on."
    )


__all__ = ["NOTE_PREFIX", "keep", "open_items"]

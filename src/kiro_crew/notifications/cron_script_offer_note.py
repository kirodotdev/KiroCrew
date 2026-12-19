"""The one bell note that offers to turn a repeating agent job into a script job.

``cron_service.script_offer`` decides the offer is due and records it; this module
refuses a job the runtime resolves to an app, writes the note and reports whether it
was stored. It is a ``cron`` note on ``system.cron``, so the person's cron note
settings apply, with a ``group_key`` of its own so the job's result notes never stack
over it, and the same ``key``, so its write lands before the bell shows it. It names
no ``slot``: a cron note whose slot is the chat on screen is
marked read (``useAckCronNotesInView``), and the offer stays unread until the person
opens it.

``script_offer`` carries what the note's Convert button needs to open the chat that
owns the job with a prompt in its composer: that chat's slot, the transcript key to
resume it from when it is closed, the Bot's name when the chat is a Bot's thread,
and the job's name, run counts and which rule fired (``same_answer``) for the
prompt.
"""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.cron_service.script_offer import DASHBOARD_PREFIX

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob

#: A cron note, on the cron channel.
NOTE_KIND = "cron"
NOTE_CHANNEL = "system.cron"

#: The note's own stack: the job's result notes carry the same ``job_id``.
GROUP_KEY_PREFIX = "cron-script-offer:"

#: Characters of the job's name the title quotes; a job name may be 500.
_TITLE_NAME_LEN = 200


def _bot_name(session_key: str) -> str:
    """The Bot whose thread owns the job, or ``""`` for any other chat. BLOCKING: reads its binding."""
    from kiro_crew.members import member_identity_for_session

    identity = member_identity_for_session(session_key)
    return identity["name"] if identity else ""


def note_text(
    job_name: str, *, repeated: int, runs: int, same_answer: bool, bot: str
) -> tuple[str, str]:
    """The note's title and body: how many runs repeated, and what a script job saves.

    *same_answer* says which rule fired: every run gave the same answer, or at
    least the no-op share looked like it found nothing to do, which may be every
    run.
    """
    name = job_name if len(job_name) <= _TITLE_NAME_LEN else job_name[: _TITLE_NAME_LEN - 1] + "…"
    title = f'Make "{name}" a script job?'
    if same_answer:
        runs_line = f"Its last {runs} successful runs gave the same answer."
    else:
        runs_line = (
            f"{repeated} of its last {runs} successful runs look like they found nothing to do."
        )
    woken = bot or "its chat"
    chat = f"{bot}'s chat" if bot else "that chat"
    body = (
        f"{runs_line} A script job does the check with no model turn, so its runs cost no "
        f"credits, and it wakes {woken} only when something changes. Convert opens {chat} "
        "with a prompt to draft it. Nothing changes until you approve it there."
    )
    return title, body


def arm(
    cron_svc: Any,
    state: Any,
    gateway: Any,
    app_owner: Callable[[Any, CronJob, Any], str],
) -> None:
    """Point *cron_svc*'s script job offer at *state*'s bell (``set_script_offer_alert``).

    The dashboard boot calls it once the dashboard state exists: the cron service
    is created before that state, and an offer it records with no bell to show it
    would be spent unseen.
    """
    cron_svc.set_script_offer_alert(functools.partial(offer, state, gateway, app_owner))


async def offer(
    state: Any,
    gateway: Any,
    app_owner: Callable[[Any, CronJob, Any], str],
    job: CronJob,
    repeated: int,
    runs: int,
    same_answer: bool,
) -> bool:
    """Store *job*'s note, or settle without one when an app owns the job.

    True once the note is stored or an app owns the job; False when the note was not
    stored, so the caller can free the job's offer for a later run.
    """
    execution = None
    if job.execution_context is not None:
        from kiro_crew.execution_context import execution_from_record

        execution = execution_from_record({"execution_context": job.execution_context})
    if app_owner(gateway, job, execution):
        return True
    from kiro_crew.notifications.bus import NotificationPayload

    bot = await asyncio.to_thread(_bot_name, job.session_key)
    title, body = note_text(
        job.name, repeated=repeated, runs=runs, same_answer=same_answer, bot=bot
    )
    state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel=NOTE_CHANNEL,
            kind=NOTE_KIND,
            title=title,
            body=body,
            group_key=GROUP_KEY_PREFIX + job.id,
            key=GROUP_KEY_PREFIX + job.id,
            publisher_session=job.session_key,
            meta={
                "job_id": job.id,
                "script_offer": {
                    "slot": job.session_key[len(DASHBOARD_PREFIX) :],
                    "history_key": job.session_key,
                    "bot": bot,
                    "job_name": job.name,
                    "repeated": repeated,
                    "runs": runs,
                    "same_answer": same_answer,
                },
            },
        )
    )
    # Read before any await: a later note replaces the state-wide future.
    persisted = getattr(state, "last_notification_persist", None)
    if persisted is not None and not await persisted:
        return False
    return True

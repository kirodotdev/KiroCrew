"""A schedule's wake judged against policy when the Receiver takes it.

With ``channel_servers.wake_policy_at_claim`` on, a schedule's fire sends its wake with no
policy check, and the Receiver makes the check the fire made (``chat_wakes.governance_refusal``,
the same audit rows) when it takes the wake, before anything reaches the chat. The claim
decides by the wake, not by the switch: a wake the fire did not judge
(``ChatWakes.checked_at_fire``) is judged here whatever this gateway's switch says now, so
turning the switch off while wakes wait opens no gap. A refusal ends the wake with
``chat_wakes.denial``, which Scheduling takes as a fire-time denial.

Only a schedule's own signed wake (``wake_rights.WAKE_TYPE``) is judged, never a loop job's,
which keeps its own rules, nor an event of the Event service or a webhook.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from kiro_crew.channel_host import wake_rights
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

logger = logging.getLogger(__name__)

#: Why a wake waits while the chat's transcript cannot be read: today's words at a fire.
UNREADABLE = "the chat's transcript cannot be read now"
#: How many wakes the allowed answers and the unreadable notes are kept for, oldest out.
_KEPT_MAX = 1000


class ClaimPolicy:
    """The claim's check for one Receiver. A wake is judged at every take, with the policy
    and profiles of that moment. The check and its audit rows run again only when
    something it reads changed since this wake's last answer: the session it is judged on,
    the policy or a profile (``governance_answer_generation``, after a re-read of the
    profiles folder), or the job. So a wake that waits for a closed or paused chat leaves one
    set of audit rows, not one per look, and any change is judged and audited anew."""

    def __init__(self, wakes: ChatWakes) -> None:
        self._wakes = wakes
        #: Each wake's last answer and what it was given from, by event id, oldest first.
        self._answers: dict[str, tuple[tuple[Any, ...], str | None]] = {}
        #: Wakes whose unreadable transcript was logged, so a wait that lasts logs once.
        self._unreadable: dict[str, None] = {}

    async def applies(self, chat: Conversation, message: Message, signed: bool | None) -> bool:
        """Whether *message* is a schedule's wake that waits for this check."""
        event_id = str(message.event.get("id") or "")
        if signed is None or message.event.get("type") != wake_rights.WAKE_TYPE:
            return False
        if self._wakes.loops.job(chat_wakes._job_in(event_id)) is not None:
            return False  # A loop job keeps its own rules, with no policy check.
        return not await self._wakes.checked_at_fire(event_id)

    async def judge(self, chat: Conversation, message: Message) -> str | NotNow | None:
        """The refusal of the wake *message* of *chat*, None when it may run, or a
        ``NotNow`` while the chat's transcript cannot be read, so it waits and is judged at
        a later look. Blocking reads run off the loop."""
        event_id = str(message.event["id"])
        state = self._wakes._orch.dashboard_state
        key = await chat_wakes.session_key_of(state, chat)
        if key is None:
            if event_id not in self._unreadable:
                logger.warning("chat wakes: %s waits: %s", event_id, UNREADABLE)
                _keep(self._unreadable, event_id)
            return NotNow(UNREADABLE)
        self._unreadable.pop(event_id, None)
        job = self._job(event_id)
        inputs = await asyncio.to_thread(_inputs, key, job)
        kept = self._answers.get(event_id)
        if kept is not None and inputs is not None and kept[0] == inputs:
            return kept[1]  # Nothing it reads changed: the same answer, audited already.
        refused: str | None = await asyncio.to_thread(
            functools.partial(
                chat_wakes.governance_refusal,
                key,
                job,
                fire=True,
                job_id=chat_wakes._job_in(event_id) or "",
            )
        )
        if inputs is not None:
            _keep(self._answers, event_id, (inputs, refused or None))
        return refused or None

    def _job(self, event_id: str) -> Any:
        """The job *event_id* names, for the cron fire's own gate; None once it is gone."""
        cron = self._wakes.cron
        job_id = chat_wakes._job_in(event_id)
        return cron.get_job(job_id) if cron is not None and job_id else None


def _inputs(key: str, job: Any) -> tuple[Any, ...] | None:
    """What the check reads for a wake of *job* judged on *key*, as a value that changes
    whenever its answer may: None for a job whose gates read more than this covers (an
    app's, a command's or a script's), which is judged at every take. Blocking: it re-reads
    the profiles folder."""
    from kiro_crew.platform.governance_profiles import (
        governance_answer_generation,
        poll_profiles_fresh,
    )

    if job is not None and (
        str(getattr(job, "created_by", "") or "").startswith("app:") or job.command or job.script
    ):
        return None
    poll_profiles_fresh()
    stamp = None if job is None else (job.id, job.message, job.target_session_key)
    return (key, governance_answer_generation(), stamp)


def _keep(kept: dict[str, Any], event_id: str, value: Any = None) -> None:
    kept.pop(event_id, None)
    kept[event_id] = value
    while len(kept) > _KEPT_MAX:
        kept.pop(next(iter(kept)))

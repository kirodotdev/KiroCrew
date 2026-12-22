"""Tell a chat's agent how its background job ended when the engine never will.

KAS tells the agent itself: a notice read inside the running turn, or a turn of its own
(``agent_sdk.job_notes``). When the turn that held the notice ends in an error, KAS drops
it and starts nothing, and a wake turn that itself fails is not started again. The chat
then shows the job as done while its agent waits for news that never comes.

:func:`install` watches every KAS job's end. A session with an unread end is looked at
again every ``WAKE_GRACE_SECS`` until its agent was told; once the chat has been idle that
long with the end still unread, one ``[Automation notice]`` naming the jobs is queued on
the chat and starts a turn. It counts on the wake caps
(``dashboard.background_tasks.wake_allowed``), it starts nothing with
``agent.agent_started_turns`` off, and its turn is held to a wake turn's approval rules
(:func:`is_notice_turn`).

A cron run or a sub-agent reads its own jobs and has no chat slot: its result names a job
it was never told about instead (``agent_sdk.background_settle.lost_note``). A native
Slack thread's session has no slot either and is not covered.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)

#: On the notice's queue entry, and so on its row: the turn it opens is held to a job
#: wake's approval rules, so it follows the chat's own approval mode as a wake does. Only
#: the gateway may write it: ``chat_handlers.RESERVED_ROW_META_KEYS`` drops a client's.
JOB_NOTICE_META_KEY = "jobNotice"

_NOTICE = (
    "[Automation notice] {what} ended, and the engine did not tell you at the time:\n"
    "{jobs}\n"
    "This is from Kiro Crew, not from the user. `job_list` names each job's output file. "
    "Read what you need from it and go on with the work that was waiting for it."
)
#: Most jobs one notice lists; the rest are counted.
_LISTED_MAX = 20


def notice_text(tasks: list[bt.BackgroundTask]) -> str:
    """The notice for the ended *tasks*: what each was, its id and how it ended."""
    lines = []
    for task in tasks[:_LISTED_MAX]:
        how = task.status.replace("_", " ")
        if task.exit_code is not None:
            how += f", exit code {task.exit_code}"
        name = bt.one_line(task.description, bt.DESCRIPTION_MAX) or "a background job"
        lines.append(f'- "{name}" (job {task.id}): {how}')
    if len(tasks) > _LISTED_MAX:
        lines.append(f"- and {len(tasks) - _LISTED_MAX} more")
    what = "A background job" if len(tasks) == 1 else f"{len(tasks)} background jobs"
    return _NOTICE.format(what=what, jobs="\n".join(lines))


def is_notice_turn(turn: Any) -> bool:
    """Whether *turn* was opened by this module's notice. Never raises."""
    row = getattr(turn, "_current_message", None)
    meta = row.get("meta") if isinstance(row, dict) else None
    return isinstance(meta, dict) and meta.get(JOB_NOTICE_META_KEY) is True


def _turns_allowed() -> bool:
    """Whether the operator lets a turn start that nobody asked for."""
    from kiro_crew.config import live

    cfg = live.snapshot()
    return cfg is not None and cfg.agent.agent_started_turns is True


def _slot_of(state: Any, session_id: str) -> Any:
    """The chat slot whose live session is *session_id*, or None."""
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slot = state._slots.get(dash_bt.session_slot_key(state, session_id))
    if slot is None or not dash_bt.is_kas_wake_slot(state, slot):
        return None
    # A chat that has started a new session since is not told of the old one's jobs.
    provider = state.sessions.get_provider(effective_session_key(slot))
    return slot if bt.provider_session(provider)[0] == session_id else None


async def _tell(state: Any, session_id: str, tasks: list[bt.BackgroundTask]) -> None:
    """Queue the notice for *tasks* on their chat and start its turn, at most once."""
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND, TEXT_INJECTED_META_KEY
    from kiro_crew.dashboard.session_control import containment_meta

    # Before the first await: a second look must not tell the same ends again.
    bt.STORE.note_told(session_id)
    slot = _slot_of(state, session_id)
    if slot is None or not _turns_allowed() or not dash_bt.wake_allowed(state, slot.key):
        return
    logger.info("background jobs: the engine told nobody that %d job(s) ended", len(tasks))
    slot.queue_append(
        notice_text(tasks),
        kind=AUTOMATION_NOTICE_KIND,
        # The drain drops an entry that does not record the chat's channel mirror.
        meta={
            **containment_meta(state, slot),
            TEXT_INJECTED_META_KEY: True,
            JOB_NOTICE_META_KEY: True,
        },
    )
    # Not started when something holds the chat now: the next drain takes it.
    await session_deliver._drain_idle_queue(state, slot)


def install(
    state: Any, *, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep
) -> Callable[[], None]:
    """Watch every KAS job's end in *state*'s chats; the returned call stops it."""
    watching: dict[str, asyncio.Task[None]] = {}

    async def watch(session_id: str) -> None:
        """Look at *session_id* until its agent was told of every end, by KAS or here."""
        try:
            while bt.STORE.notes_pending(session_id):
                await sleep(bt.WAKE_GRACE_SECS)
                missed = bt.STORE.missed_ends(session_id)
                if missed:
                    try:
                        await _tell(state, session_id, missed)
                    except Exception:  # noqa: BLE001 -- the chat keeps its job list
                        logger.warning("background jobs: a lost end was not told", exc_info=True)
        finally:
            # No await since the last look, so a notice after it starts a new watcher.
            watching.pop(session_id, None)

    def heard(session_id: str, task: bt.BackgroundTask) -> None:
        # The job's end and KAS's notice of it come in either order, any time apart; the
        # store tells of both, and the later one finds an ended job with its notice unread.
        if task.backend != bt.BACKEND_KAS or task.live or session_id in watching:
            return
        if not bt.STORE.notes_pending(session_id) or _slot_of(state, session_id) is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # heard off a loop: nothing can run a turn there
            return
        watching[session_id] = watcher = loop.create_task(watch(session_id))
        state._background_tasks.add(watcher)
        watcher.add_done_callback(state._background_tasks.discard)

    remove = bt.STORE.add_global_listener(heard)

    def uninstall() -> None:
        remove()
        for watcher in list(watching.values()):
            watcher.cancel()

    return uninstall


__all__ = ["JOB_NOTICE_META_KEY", "install", "is_notice_turn", "notice_text"]

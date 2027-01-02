"""What Pause all stops on one session: its turn, and its background jobs.

A command that runs past about a minute becomes a background job of Kiro Agent and
outlives the turn that started it (``agent_sdk.background_tasks``). The worker list
shows such a session as Working, so Pause all stops the job too. One question,
:func:`pause_stops`, decides it for both the pause (``handlers/crew_pause.py``) and
the worker list, whose confirm dialog counts the answer.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_stop_notices as stop_notices

logger = logging.getLogger(__name__)


def turn_runs(row: Mapping[str, Any]) -> bool:
    """Whether the slot row *row* shows a turn in progress."""
    return bool(row.get("running") or row.get("linked_turn_running"))


def _waits_on_person(row: Mapping[str, Any]) -> bool:
    # The chat's own question, not a workflow run's wait: only the first blocks its turn.
    return bool(row.get("pending_approval") or row.get("own_needs_input"))


def _provider(state: Any, slot: Any) -> Any:
    """*slot*'s live session, or ``None``."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return state.sessions.get_provider(effective_session_key(slot))
    except Exception:  # noqa: BLE001 -- no live session: it has no job to stop
        return None


def _running_jobs(provider: Any) -> list[bt.BackgroundTask]:
    """The running jobs of *provider*'s session that its engine can stop."""
    session_id, backend = bt.provider_session(provider)
    if not session_id or not bt.BACKEND_ACTIONS.get(backend, bt.NO_ACTIONS).cancel:
        return []
    return bt.STORE.running(session_id)


def any_job_runs(state: Any, slot: Any) -> bool:
    """Whether *slot* has a running job, one of a Bot's job turn too."""
    return bool(_running_jobs(_provider(state, slot)))


def jobs_run(state: Any, slot: Any) -> bool:
    """Whether *slot* has a running job that Pause all stops.

    Not after a Bot's job turn: Resume all continues no such turn (nobody typed it, and
    going on would ask the owner), so its stopped job would never run again.
    """
    from kiro_crew.dashboard.background_tasks import slot_asks_nobody

    if slot is None or not any_job_runs(state, slot):
        return False
    return not slot_asks_nobody(slot)


def pause_stops(state: Any, row: Mapping[str, Any], slot: Any) -> bool:
    """Whether Pause all stops the session of *row*: its turn or a background job runs,
    and it does not wait on the person."""
    return not _waits_on_person(row) and (turn_runs(row) or jobs_run(state, slot))


async def stop_jobs(state: Any, slot: Any) -> tuple[bool, bool]:
    """Stop *slot*'s running jobs for a pause: whether the engine took the stop of one,
    and whether one still runs.

    The model is told first, so the turn that goes on after Resume all runs the command
    again. A job the engine did not stop is named to it as still running.
    """
    if not jobs_run(state, slot):
        return False, False
    provider = _provider(state, slot)
    tasks = _running_jobs(provider)
    results: dict[str, str] = {}
    try:
        await stop_notices.tell_model_paused(provider, tasks)
        await background_settle.stop_running(
            provider, "", reason=None, timeout=stop_notices.PERSON_STOP_SECS, results=results
        )
        failed = [i for i, end in results.items() if end in ("refused", "unanswered")]
        await stop_notices.tell_model_still_runs(provider, failed)
        unconfirmed = [i for i, end in results.items() if end == "unconfirmed"]
        await stop_notices.tell_model_still_runs(provider, unconfirmed, accepted=True)
    except Exception:
        logger.warning("crew pause: jobs of %s not stopped", slot.key, exc_info=True)
    taken = {i for i, end in results.items() if end in ("confirmed", "unconfirmed")}
    # Asked again: a job that ended on its own before the stop reached it runs no more, and
    # one whose end the engine could not confirm may still run.
    return bool(taken), any(results.get(task.id) != "confirmed" for task in _running_jobs(provider))


async def stop_every_job(state: Any, slot: Any) -> bool:
    """Stop every running job of *slot*, one of a Bot's job turn too, and say whether one
    still runs. For the end of a remote credential (``dashboard.remote_woken``), which leaves
    nothing at work."""
    provider = _provider(state, slot)
    if not _running_jobs(provider):
        return False
    await background_settle.stop_running(
        provider, "", reason=None, timeout=stop_notices.PERSON_STOP_SECS
    )
    return bool(_running_jobs(provider))

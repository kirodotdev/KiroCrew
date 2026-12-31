"""The tab row of a cron run that ended without a result.

Delivery writes a run's prompt and result rows into its ``cron-{id}`` tab
(:func:`~kiro_crew.dashboard.cron_inject.inject_cron_result_to_dashboard`). A run
its deadline ended, or whose turn raised, never reaches delivery; this module
writes the same pair for it, saying how the run ended.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.cron import cron_job_id_from_session_key
from kiro_crew.dashboard.cron_inject import (
    _MARKER_PREFIX,
    _PROMPT_ROW_PREFIX,
    _after_separator,
    ensure_cron_slot,
    inject_cron_result_to_dashboard,
    prefetch_cron_history,
    stored_cron_line,
)
from kiro_crew.dashboard.state import (
    AUTO_RESUME_RECOVERY_PREFIX,
    MANUAL_RESUME_RECOVERY_PREFIX,
    DashboardState,
)
from kiro_crew.history_schema import is_retracted_steer_row
from kiro_crew.session_summary import is_injected_text

if TYPE_CHECKING:
    from kiro_crew.cron import CronJob

logger = logging.getLogger(__name__)


#: Opening of the result row a run that ended without a result gets.
RUN_ENDED_WITHOUT_RESULT = "The run ended without a result:"


#: The run-ending writes in flight, held so a started task is not collected.
_RUN_ENDING_WRITES: set["asyncio.Task[None]"] = set()

#: The job-record writes of a run a Continue finished, held as the ending writes are.
_CONTINUED_RUN_WRITES: set["asyncio.Task[None]"] = set()


def inject_cron_run_ending_to_dashboard(state: DashboardState, job: "CronJob", reason: str) -> None:
    """Write a run that ended without a result into its tab, as delivery writes one that did.

    The gateway calls this where it learns of such an ending: the cron service's
    run-ending alert, which both deadline arms reach with a copy of the run's job
    taken when the deadline ended it (``CronService.set_run_ending_alert``), and
    the failure handler of a single-agent turn that raised (``_cron_single_failure``).
    Delivery never runs for those runs, so without this the tab and the
    ``cron:{id}`` transcript a follow-up turn replays show nothing for them.

    The run is written as delivery writes it: its prompt row, then a result row
    that opens with :data:`RUN_ENDED_WITHOUT_RESULT` and gives *reason*, through
    :func:`inject_cron_result_to_dashboard`, which redacts both rows and writes
    them as one grouped append. The pair is stamped with the time the ending is
    written, since ``last_result_ts`` still names an earlier run.

    Gated as delivery's tab write is (``persistent_session`` on, ``hide_in_chat``
    off), and only for a single-agent job: a script or command job, a multi-agent
    sequence and a ``new_chat_per_run`` job are left as they are. A run that
    recorded a result (``result_produced``) and then failed in its delivery is
    not one that ended without a result, so it gets nothing here.

    At most one pair per run. A reaped run can reach both callers, so the first
    one sets the job's runtime-only ``run_ending_written`` in the same step it
    checks it. The failure handler runs on the run's own job object, and only
    before the reaper cancels the run's task; the service's copy is taken after
    that, so it carries the mark and ``result_produced`` as the run left them,
    whatever a store reload or a later run of the job does to the shared object.

    The write runs as its own task and the call returns at once, as the
    service's timeout alert does: the reaper cancels the run's task when its
    kill is done, which must not cut the write short, and the caller's alert
    must not wait on a tab mint. Best-effort: a failure is logged.
    """
    from kiro_crew.cron_service.identity import agent_sequence_dispatches

    if not (job.persistent_session and not job.hide_in_chat):
        return
    if job.script or job.command or job.new_chat_per_run:
        return
    if agent_sequence_dispatches(job.agent_sequence) or job.result_produced:
        return
    if job.run_ending_written:
        return
    job.run_ending_written = True
    task = asyncio.get_running_loop().create_task(
        _write_run_ending(
            state, job, f"{RUN_ENDED_WITHOUT_RESULT} {reason or 'no reason reported'}", time.time()
        )
    )
    _RUN_ENDING_WRITES.add(task)
    task.add_done_callback(_RUN_ENDING_WRITES.discard)


async def _write_run_ending(
    state: DashboardState, job: "CronJob", text: str, ended_at: float
) -> None:
    """Bind the job's tab and write the ending pair, as delivery's tab write does."""
    try:
        try:
            await ensure_cron_slot(state, job)
        except Exception:
            # As delivery: the injection below binds the tab itself.
            logger.warning("Cron '%s': tab bind before the ending failed", job.id, exc_info=True)
        inject_cron_result_to_dashboard(
            state,
            job,
            text,
            history=await prefetch_cron_history(state, job.id, fresh=job.on_tab_close == "fresh"),
            stored_line=await stored_cron_line(state, job.id),
            run_ts=ended_at,
        )
    except Exception:
        logger.warning(
            "Cron '%s': the run's ending was not written to its tab", job.id, exc_info=True
        )


def record_continue_finished_run(
    state: DashboardState, session_key: str, messages: list[dict[str, Any]], answer: str
) -> None:
    """Record on the job a failed run that a Continue in its own tab finished.

    The landed ``end_turn`` turn calls this (``chat_turn/turn_stats.py``) with its
    whole reply, every segment it wrote, as *answer*. It acts only on a non-empty
    *answer* (a turn that wrote no reply text lands with none), for the job's own
    ``cron:<id>`` session, and only when *messages* (the tab's transcript) show,
    after the newest prompt row, that run's ending row, no row a person typed,
    and a Continue row (``continue_slot_turn``'s inject row); a recovery turn
    finishing that Continue's chain counts too. The cron service re-checks the
    job under its store lock, against the time on the ending row's marker
    (``CronService.record_continued_run_async``). The write runs as its own
    task; a failure is logged and never reaches the turn.
    """
    job_id = cron_job_id_from_session_key(session_key)
    if not answer.strip() or not job_id or session_key != f"cron:{job_id}":
        return
    ended_at = _continued_ending_at(messages)
    if ended_at is None:
        return
    task = asyncio.get_running_loop().create_task(
        _record_continued_run(state, job_id, answer, ended_at)
    )
    _CONTINUED_RUN_WRITES.add(task)
    task.add_done_callback(_CONTINUED_RUN_WRITES.discard)


def _content(row: dict[str, Any]) -> str:
    return str(row.get("content") or "").lstrip()


def _continued_ending_at(messages: list[dict[str, Any]]) -> float | None:
    """When the newest run's ending was written, if only automation and a Continue follow it."""
    prompt = next(
        (
            i
            for i in range(len(messages) - 1, -1, -1)
            if messages[i].get("role") == "user"
            and _content(messages[i]).startswith(_PROMPT_ROW_PREFIX)
        ),
        None,
    )
    if prompt is None:
        return None
    result = next(
        (i for i in range(prompt + 1, len(messages)) if messages[i].get("role") == "assistant"),
        None,
    )
    if result is None:
        return None
    ended_at = _ending_written_at(_content(messages[result]))
    later = messages[result + 1 :]
    if ended_at is None or any(
        m.get("role") == "user"
        and not is_injected_text(_content(m))
        and not is_retracted_steer_row(m)
        for m in later
    ):
        return None
    continued = any(
        m.get("role") == "inject"
        and _content(m).startswith((MANUAL_RESUME_RECOVERY_PREFIX, AUTO_RESUME_RECOVERY_PREFIX))
        for m in later
    )
    return ended_at if continued else None


def _ending_written_at(content: str) -> float | None:
    """The marker time of a row :func:`inject_cron_run_ending_to_dashboard` wrote, else ``None``."""
    header, _sep, body = content.partition("\n\n")
    if not header.startswith("# Cron Job Result:") or not body.startswith(_MARKER_PREFIX):
        return None
    marker, close, rest = body[len(_MARKER_PREFIX) :].partition(" -->")
    if not close or not _after_separator(rest).startswith(RUN_ENDED_WITHOUT_RESULT):
        return None
    try:
        return float(marker.rpartition(":")[2])
    except ValueError:
        return None


async def _record_continued_run(
    state: DashboardState, job_id: str, answer: str, ended_at: float
) -> None:
    try:
        if await state.crons.record_continued_run_async(job_id, answer, ended_at):
            from kiro_crew.dashboard.inbox_settle import settle_continued_job

            settle_continued_job(state, job_id)
    except Exception:
        logger.warning(
            "Cron '%s': the run a Continue finished was not recorded", job_id, exc_info=True
        )

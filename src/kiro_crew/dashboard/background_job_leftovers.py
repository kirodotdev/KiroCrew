"""Saying that a stopped background job may have left a process running.

A process a job's command detached in a session of its own outlives the job's stop
(``agent_sdk.job_leftovers``). Kiro Crew stops none of them and says so instead, on
each way a job ends:

* a person's **Stop** in the Background list, one job or all: the answer's row says
  ``confirmed: false`` and lists the processes (:func:`mark_cancel_rows`);
* any stop of a job, the agent's own, the run-time limit and the others Kiro Crew
  makes, and the person's Stop: a row in the job's chat, and a note to the model
  (:func:`install`);
* closing the chat: the close's answer lists them (``closed_chat_jobs``).

A check that cannot run on Linux says so the same way, and no answer then claims a
confirmed stop. Off Linux nothing changes.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_leftovers as jl

logger = logging.getLogger(__name__)

#: The ends that are a stop. A chat's close says what it left in its own answer, and
#: the gateway's shutdown ends with the gateway.
_STOPPED = frozenset({bt.STATUS_CANCELLED, bt.STATUS_TIMED_OUT})
_NOT_TOLD = frozenset({bt.STOP_SESSION_CLOSE, "shutdown"})

#: Most job ends remembered as told, so each is told once.
_TOLD_MAX = 1024

_LEFT_NOTICE = (
    '⚠ The background job "{description}" was stopped, but {count} process(es) it may '
    "have started in a session of its own still run: {named}. Kiro Crew did not stop "
    "them. If one is not meant to keep running, end it with `kill <pid>`."
)
_UNCHECKED_NOTICE = (
    '⚠ The background job "{description}" was stopped. Kiro Crew could not check '
    "whether a process it started in a session of its own still runs."
)


def notice_for(task: bt.BackgroundTask, check: jl.LeftCheck) -> str | None:
    """The chat's row for what *task*'s stop left, or None when nothing is left."""
    description = bt.one_line(task.description or task.id, bt.DESCRIPTION_MAX)
    if not check.checked:
        return _UNCHECKED_NOTICE.format(description=description)
    if not check.left:
        return None
    return _LEFT_NOTICE.format(
        description=description, count=len(check.left), named=jl.named(check.left)
    )


def mark_row(row: dict[str, Any], check: jl.LeftCheck | None) -> None:
    """Put what a stop left on an answer's *row*: never ``confirmed`` while one is left."""
    if check is None:
        return
    if not check.checked:
        row["confirmed"] = False
        row["left_unchecked"] = True
    elif check.left:
        row["confirmed"] = False
        row.update(jl.wire_fields(check.left))


async def mark_cancel_rows(provider: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* of a Stop's answer with what each stopped job left (:func:`mark_row`).

    Only a row of a job that was running is read. Off Linux *rows* as they are.
    """
    if not jl.checks_here():
        return rows
    session_id = bt.provider_session(provider)[0]
    asked = [r for r in rows if r.get("was_running") is True]
    tasks = [t for r in asked if (t := bt.STORE.get(session_id, r["job_id"])) is not None]
    checks: dict[str, jl.LeftCheck] | None = {}
    if tasks:
        checks = await asyncio.to_thread(jl.check_jobs, provider, session_id, tasks)
    for row in asked:
        # A job whose record is gone has no start to read: unknown, not confirmed.
        mark_row(row, (checks or {}).get(row["job_id"], jl.LeftCheck(False)))
    return rows


def install(state: Any) -> Callable[[], None]:
    """Tell each stopped KAS job's chat and model what it left; the uninstall."""
    if not jl.checks_here():
        return lambda: None
    told: OrderedDict[tuple[str, str], None] = OrderedDict()

    def heard(session_id: str, task: bt.BackgroundTask) -> None:
        if task.backend != bt.BACKEND_KAS or task.status not in _STOPPED:
            return
        if task.stop_reason in _NOT_TOLD:
            return
        key = (session_id, task.id)
        if key in told:
            return
        told[key] = None
        while len(told) > _TOLD_MAX:
            told.popitem(last=False)
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # off the loop: nothing to post the row on
            return
        from kiro_crew.dashboard.background_tasks import _spawn

        _spawn(state, _tell(state, session_id, task))

    return bt.STORE.add_global_listener(heard)


async def _tell(state: Any, session_id: str, task: bt.BackgroundTask) -> None:
    """Read what *task*'s stop left, and tell its chat and model. Never raises."""
    from kiro_crew.dashboard import background_stop_notices as stop_notices
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.background_tasks import _provider_for, chat_teller

    try:
        provider = _provider_for(state, session_id)
        checks = await asyncio.to_thread(jl.check_jobs, provider, session_id, [task])
        check = (checks or {}).get(task.id)
        notice = notice_for(task, check) if check is not None else None
        if check is None or notice is None:
            return
        tell, _placed = chat_teller(state, session_id)
        description = bt.one_line(task.description or task.id, bt.DESCRIPTION_MAX)
        processes = jl.named(check.left[: jl.MAX_NAMED])
        if len(check.left) > jl.MAX_NAMED:
            processes += f", +{len(check.left) - jl.MAX_NAMED}"
        meta = (
            gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_BACKGROUND_JOB_LEFT_RUNNING,
                description=description,
                processes=processes,
                count=len(check.left),
            )
            if check.checked
            else gn.gateway_notice_meta(
                gn.GATEWAY_NOTICE_BACKGROUND_JOB_LEFT_UNCHECKED, description=description
            )
        )
        tell(notice, meta)
        if provider is not None:
            await stop_notices.tell_model_left(provider, session_id, task, check)
    except Exception:  # noqa: BLE001 -- the job's end is already recorded
        logger.warning("background job %s: what its stop left was not told", task.id, exc_info=True)


__all__ = ["install", "mark_cancel_rows", "mark_row", "notice_for"]

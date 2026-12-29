"""What closing a chat does to the background jobs that run in it.

A job ends with its session, so a close stops each one
(``docs/request-for-change/rfc-crew-background-jobs.md``, decisions 5 and 9). The close's
answer says how many (:class:`JobsAtClose`), and each job is recorded as cancelled by the
close (:func:`end_jobs`), so a chat opened again does not list it as one whose end is not
known. Once the session is torn down the answer also lists a process a job left running
in a session of its own (:meth:`JobsAtClose.left_reply`, ``agent_sdk.job_leftovers``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_leftovers as jl


def end_jobs(session_key: str) -> None:
    """Record the running KAS jobs of *session_key* as cancelled by the chat's close.

    Called right before the session is torn down: the engine's exit, which ends every job
    still recorded as running as ``outcome_unknown``, then finds none of them. A job Kiro
    Crew was already stopping keeps the reason of that stop.
    """
    from kiro_crew.session_ledger_layout import ledger_key

    want = ledger_key(session_key)
    for session_id in bt.STORE.busy_session_ids():
        if want and ledger_key(bt.STORE.session_key_of(session_id)) == want:
            for job in bt.STORE.running(session_id):
                if job.backend == bt.BACKEND_KAS:
                    bt.STORE.end_running(
                        session_id,
                        bt.STATUS_CANCELLED,
                        stop_reason=job.stop_reason or bt.STOP_SESSION_CLOSE,
                        task_ids=[job.id],
                    )


class JobsAtClose:
    """A slot close's ``pre_pop_check`` that also counts the running KAS jobs it stops.

    The count is taken at the close's point of no return, after *inner* (the route's own
    check) passes. :meth:`add` counts a session that closes with it (a conductor's
    worker), and :meth:`reply` names the sum in the close's answer.
    """

    def __init__(self, slot: Any, inner: Callable[[], None] | None) -> None:
        self._slot = slot
        self._inner = inner
        self._running: dict[str, int] = {}
        #: Each counted slot's sessions and the jobs running in them at the count.
        self._jobs: dict[str, list[tuple[str, list[bt.BackgroundTask]]]] = {}

    def __call__(self) -> None:
        if self._inner is not None:
            self._inner()
        self.add(self._slot)

    def add(self, slot: Any) -> None:
        """Count *slot*'s jobs. A linked slot's session outlives its tab, and so do its jobs."""
        key = getattr(slot, "key", "")
        if key and not getattr(slot, "linked_session_key", ""):
            from kiro_crew.dashboard.chat_utils_slots import effective_session_key

            session_key = effective_session_key(slot)
            self._running[key] = bt.STORE.running_for_key(session_key)
            self._jobs[key] = _running_jobs(session_key)

    def reply(self, stayed_open: Collection[str] = ()) -> dict[str, int]:
        """``{"background_jobs_running": n}`` when any ran, else ``{}``; the jobs of a
        session in *stayed_open*, whose own close failed, still run and are left out."""
        running = sum(n for key, n in self._running.items() if key not in stayed_open)
        return {"background_jobs_running": running} if running else {}

    async def left_reply(self, stayed_open: Collection[str] = ()) -> dict[str, Any]:
        """What the closed sessions' jobs left running, read once they are torn down.

        ``{"background_jobs_left_running": [{pid, cmd}, ...]}`` when a job left a process,
        ``{"background_jobs_left_unchecked": True}`` when a check could not run, else
        ``{}`` (and off Linux). Read with no engine: the session's own is gone.
        """
        if not jl.checks_here():
            return {}
        left: list[jl.Leftover] = []
        unchecked = False
        for key, sessions in self._jobs.items():
            if key in stayed_open:
                continue
            for session_id, jobs in sessions:
                checks = await asyncio.to_thread(jl.check_jobs, None, session_id, jobs)
                for check in (checks or {}).values():
                    unchecked = unchecked or not check.checked
                    left.extend(p for p in check.left if p not in left)
        out: dict[str, Any] = {}
        if left:
            out["background_jobs_left_running"] = jl.to_wire(left)
            out["background_jobs_left_total"] = len(left)
        if unchecked:
            out["background_jobs_left_unchecked"] = True
        return out


def _running_jobs(session_key: str) -> list[tuple[str, list[bt.BackgroundTask]]]:
    """The running KAS jobs of *session_key*, by ACP session."""
    from kiro_crew.session_ledger_layout import ledger_key

    want = ledger_key(session_key)
    found: list[tuple[str, list[bt.BackgroundTask]]] = []
    for session_id in bt.STORE.busy_session_ids():
        if want and ledger_key(bt.STORE.session_key_of(session_id)) == want:
            jobs = [j for j in bt.STORE.running(session_id) if j.backend == bt.BACKEND_KAS]
            if jobs:
                found.append((session_id, jobs))
    return found

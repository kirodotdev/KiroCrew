"""What closing a chat does to the background jobs that run in it.

A job ends with its session, so a close stops each one
(``docs/request-for-change/rfc-crew-background-jobs.md``, decisions 5 and 9). The close's
answer says how many (:class:`JobsAtClose`), and each job is recorded as cancelled by the
close (:func:`end_jobs`), so a chat opened again does not list it as one whose end is not
known.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt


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

    def __call__(self) -> None:
        if self._inner is not None:
            self._inner()
        self.add(self._slot)

    def add(self, slot: Any) -> None:
        """Count *slot*'s jobs. A linked slot's session outlives its tab, and so do its jobs."""
        key = getattr(slot, "key", "")
        if key and not getattr(slot, "linked_session_key", ""):
            from kiro_crew.dashboard.chat_utils_slots import effective_session_key

            self._running[key] = bt.STORE.running_for_key(effective_session_key(slot))

    def reply(self, stayed_open: Collection[str] = ()) -> dict[str, int]:
        """``{"background_jobs_running": n}`` when any ran, else ``{}``; the jobs of a
        session in *stayed_open*, whose own close failed, still run and are left out."""
        running = sum(n for key, n in self._running.items() if key not in stayed_open)
        return {"background_jobs_running": running} if running else {}

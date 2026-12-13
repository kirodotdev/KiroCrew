"""Durable Run lease heartbeat. The existing session owns the sole lease; stale workers cannot poison a successor."""
from __future__ import annotations

import threading
from typing import Any

RUN_LEASE_HEARTBEAT_SECONDS = 20.0


class RunLeaseMixin:
    def _start_run_lease_heartbeat(self, session: Any, run_id: str, owner_token: str) -> None:
        """Keep a live turn leased even during long provider waits.

        Losing the lease never grants a new worker permission to replay a tool;
        a critical checkpoint will reject the stale owner before tool dispatch.
        """
        stopped = threading.Event()
        session.active_run_lease_stop = stopped
        session.active_run_lease_lost = False

        def beat() -> None:
            while not stopped.wait(RUN_LEASE_HEARTBEAT_SECONDS):
                try:
                    renewed = self._durable_run_store().renew_lease(
                        run_id, owner_token=owner_token, lease_ttl=120.0,
                    )
                    # A missing ledger returns None instead of raising. This
                    # must fail closed just like an expired or stolen lease.
                    if renewed is None:
                        raise ValueError("durable run lease no longer exists")
                except (OSError, ValueError, TimeoutError):
                    # stop() has a bounded join: an old renewal may finish
                    # after a *new* turn installs its heartbeat. Never let
                    # that stale worker poison the new run's lease flag.
                    if (not stopped.is_set()
                            and getattr(session, "active_run_lease_stop", None) is stopped):
                        session.active_run_lease_lost = True
                        self.trace("durable run lease lost; subsequent tool admission is denied")
                    return

        worker = threading.Thread(target=beat, name="kiro-byo-run-lease", daemon=True)
        session.active_run_lease_thread = worker
        worker.start()

    def _stop_run_lease_heartbeat(self, session: Any) -> None:
        stopped = getattr(session, "active_run_lease_stop", None)
        if stopped is not None:
            stopped.set()
        worker = getattr(session, "active_run_lease_thread", None)
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=0.2)
        session.active_run_lease_stop = None
        session.active_run_lease_thread = None

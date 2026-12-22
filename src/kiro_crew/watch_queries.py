"""The watch side's answers to the runtime's questions (``LoopDrivesQuery``).

The runtime asks "does a loop already drive this session?" through this port
instead of importing the AutoNudge or watch modules. The service is handed in
as a provider at boot, so this module reaches no singleton itself.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class AutoNudgeLoopDrives:
    """``drives(key)``: an active loop on *key* that will fire a turn by itself.

    The work ledger's own judgement (``ledger_wake.worker_loop_will_fire``): an
    unreadable service reads as no loop, so the caller runs as it would without.

    Per-watch aware: with the service's restart-bound ``watches`` mode ``on``,
    the service's watch controller answers for every watch on each spelling of *key*
    (``autonudge_watches.WatchController.drives``), so a held patrol does not hide a
    PR watch or a prompt loop beside it. Any other mode keeps today's one-loop reading.
    """

    def __init__(
        self, service: Callable[[], Any], *, mode: Callable[[], str] = lambda: "off"
    ) -> None:
        self._service = service
        self._mode = mode

    def drives(self, session_key: str) -> bool:
        from kiro_crew import autonudge_watches, ledger_wake

        try:
            svc = self._service()
            controller = autonudge_watches.controller_of(svc)
            if controller is not None and autonudge_watches.watches_on(svc):
                return any(controller.drives(key) for key in ledger_wake._loop_keys(session_key))
            return bool(ledger_wake.worker_loop_will_fire(svc, session_key))
        except Exception:
            return False

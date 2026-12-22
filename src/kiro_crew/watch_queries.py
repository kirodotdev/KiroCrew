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
    """

    def __init__(self, service: Callable[[], Any]) -> None:
        self._service = service

    def drives(self, session_key: str) -> bool:
        from kiro_crew import ledger_wake

        try:
            return bool(ledger_wake.worker_loop_will_fire(self._service(), session_key))
        except Exception:
            return False

"""The runtime fabric's part of the per-turn ``[RESOURCES]`` rail.

Loaded only with the runtime fabric on, by ``context_assembly.turn.rail_parts``: the
agent budget's waiting line, its clause on a tight or critical line, and one resource
reading kept for :data:`_PROBE_REUSE_SECS` for every message built on this host. It
sits beside ``context`` rather than inside ``context_assembly``, whose owners are a
fixed, composed set.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

#: Seconds one resource reading serves every message built on this host. The line it
#: words only warns (tight or critical memory, a full task slice), so a threshold
#: crossing shows one message late at most; each probe is ~117 file reads.
_PROBE_REUSE_SECS = 2.0
_probe_clock = time.monotonic
_PROBE_HELD: list[tuple[float, object, Any]] = []
_PROBE_LOCK = threading.Lock()


def _turn_probe() -> Any:
    """``resource_status.probe()`` for a message build, one reading kept for :data:`_PROBE_REUSE_SECS`.

    Only this call site reuses it; every other caller of ``probe`` reads fresh. A
    reading taken by another ``probe`` function (a test's) is not served.
    """
    from kiro_crew import resource_status

    probe, now = resource_status.probe, _probe_clock()
    with _PROBE_LOCK:
        if _PROBE_HELD:
            at, held_probe, status = _PROBE_HELD[0]
            if held_probe is probe and 0.0 <= now - at < _PROBE_REUSE_SECS:
                return status
    status = probe()
    with _PROBE_LOCK:
        _PROBE_HELD[:] = [(now, probe, status)]
    return status


def _budget_report() -> dict[str, Any] | None:
    """The agent budget's report for the ``[RESOURCES]`` rail, or ``None`` if it cannot be built."""
    try:
        from kiro_crew.agent_budget import AGENT_BUDGET

        return AGENT_BUDGET.report()
    except Exception:
        logger.debug("agent budget report unavailable", exc_info=True)
        return None


class Rail:
    """One build's agent-budget reading and the lines it words.

    *producer_is_user_facing* (a person sent this turn) leaves out the waiting line:
    it tells an agent not to add a wave, and a person's own ask is not a wave to hold
    back.
    """

    def __init__(self, producer_is_user_facing: bool) -> None:
        from kiro_crew import budget_report

        # The agent budget's one reading (``AgentBudget.report``: no host read, on any
        # thread). While starts wait in it, every build but a person's own says so in
        # one line, a minimal one too; otherwise it adds nothing.
        self._budget = _budget_report()
        self.queued_line = (
            "" if producer_is_user_facing else budget_report.queued_line(self._budget)
        )

    @staticmethod
    def probe() -> Any:
        """The build's resource reading (:func:`_turn_probe`)."""
        return _turn_probe()

    def with_posture(self, line: str, posture: str) -> str:
        """*line* with the budget's clause on a tight or critical line, when no
        waiting line already said it."""
        from kiro_crew import budget_report

        if line and not self.queued_line and posture in ("tight", "critical"):
            return line + budget_report.posture_clause(self._budget)
        return line

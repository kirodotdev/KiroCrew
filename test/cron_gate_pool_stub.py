"""A stand-in for the cron fire-time gate's pool, for tests that drive the cron callback.

The fire-time gate awaits ``run_in_cron_gate_pool``, which queues the check on a
process-wide pool of four workers and waits at most a quarter of the job's gate
budget for one. A test that stubs only ``vet_job_at_fire_time`` still waits in that
queue, so a pool kept busy by other gates on the same worker reports the run as
starved and the run never dispatches. Running the check inline keeps whatever
verdict the test chose, stubbed or real, and takes the pool's timing out of it.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar
from unittest.mock import patch

_T = TypeVar("_T")

GATE_POOL_TARGET = "kiro_crew.slack.gateway.run_in_cron_gate_pool"


async def run_gate_inline(func: Callable[..., _T], /, *args: Any, timeout: float) -> _T:
    """Run the gate's check on the calling thread, as ``run_in_cron_gate_pool`` would."""
    return func(*args)


def inline_cron_gate_pool() -> Any:
    """Patch the gateway's gate pool so the fire-time check runs inline."""
    return patch(GATE_POOL_TARGET, run_gate_inline)

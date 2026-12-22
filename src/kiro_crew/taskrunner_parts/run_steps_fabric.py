"""How many steps of one task run at once, by where that task runs (switch on only).

``run_inputs._clamp_parallel_steps`` sizes the runner once for the gateway: with chats on
shared engines the memory-sized cap is lifted, because the agent budget admits each step. A
Bot pinned to another harness runs its tasks there, a process a step, on the same gateway.
Its run keeps main's cap.
"""

from __future__ import annotations

import asyncio

from kiro_crew import limits_off
from kiro_crew.config import live
from kiro_crew.task_models import SESSION_PREFIX, Project
from kiro_crew.taskrunner_parts.run_inputs import _host_safe_parallel_cap
from kiro_crew.worker_mcp_selection import arriving_as


async def steps_cap(run: Project, cap: int) -> int:
    """*cap*, the runner's, for *run*: also main's host-safe cap where the harness its steps
    run on does not take the gateway's lift. Every session of the run is bound to the run's
    own execution before its first step, so the run's key answers for each."""
    with arriving_as(f"{SESSION_PREFIX}:{run.task_id}:runtime"):
        if limits_off.lifted(limits_off.TASK_STEPS):
            return cap
        return min(cap, await asyncio.to_thread(_host_safe_parallel_cap, live.snapshot()))

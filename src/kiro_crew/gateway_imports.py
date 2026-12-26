"""Import what a staged start still needs, between the answers it already gives.

The gateway's imports take the event loop for one to two seconds. A staged start answers its
page and its sessions meanwhile (``dashboard/first_stage.py``), so it imports one module at a
time, in the order the last start finished them (``boot_image.modules_until_ready``), and
lets the loop run in between.

**On the loop thread, and no other thread imports beside it.** Two threads that import parts
of one import cycle can each be handed a module whose body has not finished. What a worker
thread needs while this runs is loaded before it starts, and so is numpy, which needs a
setting of its own (:mod:`kiro_crew.numpy_blas_pool`). An import that fails ends the start,
as it does in one that imports everything first.

What reading a saved chat takes comes first (:data:`CHATS_MODULE`): every start
imports it ahead of the rest (:mod:`kiro_crew.gateway_entry`), so the order says so too, and
the staged start stops there to open the chats.

An answer that is being made gets the interpreter for itself, but not for ever: a start that
always stepped aside would never be over.
"""

from __future__ import annotations

import asyncio
import importlib
import time
from collections.abc import Awaitable, Callable
from typing import Final

from kiro_crew import boot_image

#: What reading a saved chat takes, as one module.
CHATS_MODULE: Final = "kiro_crew.dashboard.first_stage_chat"

#: How long the imports hold the loop at once. One module can take longer: its body and an
#: import cycle it is part of run in one go.
STEP_SECS: Final = 0.004
#: How long they wait for the answers being made, each time and over the whole start.
GIVE_WAY_SECS: Final = 0.05
GIVE_WAY_TOTAL_SECS: Final = 0.5


async def import_the_rest(
    give_way: Callable[[float], Awaitable[float]],
    stopped: Callable[[], bool],
    *,
    until: str = "",
    left: float = GIVE_WAY_TOTAL_SECS,
) -> float:
    """Import every module of the order, or those up to *until*. Early once *stopped* says so.

    *give_way* waits for the answers being made, for the seconds it is given at most, and
    says how long it waited. *left* is what such waits may still take; returns what is left
    of it then.
    """
    began = time.perf_counter()
    for name in boot_image.modules_until_ready():
        importlib.import_module(name)
        if name == until:
            break
        if time.perf_counter() - began < STEP_SECS:
            continue
        await asyncio.sleep(0)
        if stopped():
            break
        if left > 0:
            left -= await give_way(min(GIVE_WAY_SECS, left))
        began = time.perf_counter()
    return left

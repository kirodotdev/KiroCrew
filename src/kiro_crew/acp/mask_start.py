"""The Windows harness mask's start stage: wait until the launcher has started the harness.

On native Windows a harness the mask covers is started through
``sandbox_windows_launcher``, which labels every entry below every hidden path before
it starts the harness. On a data home in daily use that walk takes minutes, and no
harness exists until it ends, so the time belongs to the launcher, not to the
harness's ``initialize`` answer. The launcher writes
:data:`~kiro_crew.sandbox_windows_launcher.STARTED_LINE` on stderr once the harness
runs. The spawn's stderr reader sets the spawn's event on that line
(:func:`is_started_line`), and both drivers wait for it (:func:`wait_for_harness`)
under :data:`PREPARE_TIMEOUT_S` before ``initialize`` gets its whole budget:
``runtime_spawn_launch._admit_scope`` for ``AcpRuntime`` and ``client_start._admit_scope``
for ``AcpClient``.

The line moves that clock and nothing else. The launcher never reads the harness's
stdin and starts the harness only once every path is labelled, so a request sent
early reaches no unmasked process, and a line the harness writes comes after its start.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from kiro_crew.constants import WINDOWS_MASK_PREPARE_TIMEOUT_SECS
from kiro_crew.sandbox_windows_launcher import STARTED_LINE

#: The runtime's logger, so the stage's record sits beside the other
#: ``acp_startup_stage`` lines.
logger = logging.getLogger("kiro_crew.acp.runtime")

#: How long the launcher may label before the start is given up.
PREPARE_TIMEOUT_S = WINDOWS_MASK_PREPARE_TIMEOUT_SECS

#: Interval between two looks at the event and the process.
POLL_INTERVAL_S = 0.25

STARTED = "started"
EXITED = "exited"
TIMEOUT = "timeout"


def is_started_line(text: str) -> bool:
    """Whether a stripped stderr line is the launcher's own "the harness started"."""
    return text == STARTED_LINE


async def wait_for_harness(
    started: asyncio.Event,
    *,
    exited: Callable[[], bool],
    bound_s: float = PREPARE_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    poll_s: float = POLL_INTERVAL_S,
) -> tuple[str, float]:
    """Wait until *started* is set, for at most *bound_s* seconds: ``(outcome, waited_s)``.

    ``started`` once the line was read, ``exited`` when *exited* says the process
    ended first (the launcher refused, and its refusal is on stderr for the
    ``initialize`` death to name), ``timeout`` when the bound passes first.
    """
    begun = clock()
    while True:
        if started.is_set():
            return STARTED, clock() - begun
        if exited():
            return EXITED, clock() - begun
        if clock() - begun >= bound_s:
            return TIMEOUT, clock() - begun
        await sleep(poll_s)


def timeout_message(pid: int, bound_s: float = PREPARE_TIMEOUT_S) -> str:
    """The error text when the launcher did not start the harness within its bound."""
    return (
        f"the Windows harness mask (PID {pid}) did not finish labelling the folders it "
        f"hides within {bound_s:g}s, so the harness was not started. The launcher labels "
        "every file in those folders before every start; folders that hold a very large "
        "number of files make that slow."
    )


def log_stage(outcome: str, waited_s: float, *, pid: int, log: logging.Logger = logger) -> None:
    """One ``acp_startup_stage`` record for this stage; a timeout logs at WARNING."""
    level = logging.WARNING if outcome == TIMEOUT else logging.INFO
    log.log(
        level,
        "acp_startup_stage stage=mask_prepare outcome=%s duration_ms=%.1f budget_s=%g pid=%s",
        outcome,
        waited_s * 1000.0,
        PREPARE_TIMEOUT_S,
        pid,
    )

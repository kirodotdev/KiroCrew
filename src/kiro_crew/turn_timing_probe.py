"""Turn timing's loop-lag sampler and coroutine-stack captures, under ``KIROCREW_TURN_TIMING``.

Both exist only while :data:`kiro_crew.turn_timing.ENABLED` is true. With the
variable unset nothing here is called (every entry point in ``turn_timing``
returns first), so no task, thread or timer is created.

The sampler is one task on the gateway's event loop, started by the first turn
record. Every :data:`SAMPLE_EVERY_S` it schedules a ``call_soon`` callback and
records how long the loop took to run it: the time a ready callback waits
behind the work already on the loop. A turn's line carries the samples taken
while the turn ran (``loop_lag_*``) and while it claimed (``claim_lag_max_ms``).

A stack capture is taken inside a person's session preparation (a turn on an
attended slot, ``turn_timing.note_attended``): at most :data:`STACK_AT_MS` after it opens, while it
is still open, one capture window in the process at a time. Each capture logs
one ``turn_timing stage=prep_stacks`` line: the turn's own await chain, innermost
frame first, and the innermost frame of each other task's chain, counted. They
are ``call_later`` handles, cancelled when the preparation ends; a preparation that
raised frees the window at the last capture's time.

A capture blocks the loop while it walks every task: 2.3-3.8 ms at 1000 tasks nine
deep, 10-33 ms at 2000 tasks of which 1000 are 64 deep (measured, Python 3.12), so at
most three per preparation. A chain is followed at most 64 coroutines deep; past that
the frame shown as innermost is the 64th from the top, not the real innermost.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from typing import Any

logger = logging.getLogger("kiro_crew.turn_timing")

#: Seconds between two loop-lag samples.
SAMPLE_EVERY_S = 0.1
#: Samples kept, newest last: ten minutes at :data:`SAMPLE_EVERY_S`.
_KEEP = 6000
#: When, in ms after a person's session preparation opens, its stacks are taken.
STACK_AT_MS = (300, 800, 1500)
#: Innermost frames of other tasks named per capture, most common first.
_TOP_FRAMES = 15
#: Frames of the turn's own task named per capture, innermost first.
_OWN_FRAMES = 8

#: ``(monotonic s, lag ms)`` per sample, and the sampler task once started.
_samples: "collections.deque[tuple[float, float]]" = collections.deque(maxlen=_KEEP)
_state: dict[str, Any] = {"task": None, "window": None}


async def _sample() -> None:
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(SAMPLE_EVERY_S)
        ran = loop.create_future()
        sent = time.monotonic()
        loop.call_soon(ran.set_result, None)
        await ran
        now = time.monotonic()
        _samples.append((now, (now - sent) * 1000.0))


def ensure_sampler() -> None:
    """Start the sampler on the running loop, once; outside a loop, nothing."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = _state["task"]
    if task is not None and not task.done() and task.get_loop() is loop:
        return
    _state["task"] = loop.create_task(_sample(), name="turn-timing-loop-lag")


def lag_fields(t0: float, claim: "tuple[float, float] | None", now: float) -> list[str]:
    """The ``loop_lag_*`` fields for samples in ``[t0, now]``, and the claim's maximum."""
    turn = sorted(lag for at, lag in _samples if t0 <= at <= now)
    if not turn:
        fields = ["loop_lag_n=0", "loop_lag_p50_ms=-", "loop_lag_max_ms=-"]
    else:
        fields = [
            f"loop_lag_n={len(turn)}",
            f"loop_lag_p50_ms={turn[len(turn) // 2]:.1f}",
            f"loop_lag_max_ms={turn[-1]:.1f}",
        ]
    in_claim = [] if claim is None else [lag for at, lag in _samples if claim[0] <= at <= claim[1]]
    fields.append(f"claim_lag_max_ms={max(in_claim):.1f}" if in_claim else "claim_lag_max_ms=-")
    return fields


def _frame(frame: Any) -> str:
    """``name(file:line)``: the path inside the package, else only the file's base name,
    so no home directory or user name reaches the log."""
    code = frame.f_code
    path = code.co_filename.replace("\\", "/")
    where = path.rsplit("kiro_crew/", 1)[1] if "kiro_crew/" in path else path.rsplit("/", 1)[-1]
    return f"{code.co_name}({where}:{frame.f_lineno})"


#: Most coroutines one await chain is followed through.
_CHAIN_DEPTH = 64


def _await_chain(task: "asyncio.Task[Any]") -> list[Any]:
    """The frames of *task*'s coroutine and every coroutine it awaits, innermost first.

    ``Task.get_stack`` gives only the outermost coroutine's frame; the chain below it
    is reached through each coroutine's ``cr_await`` (or a generator's ``gi_yieldfrom``).
    """
    frames: list[Any] = []
    coro: Any = task.get_coro()
    for _ in range(_CHAIN_DEPTH):
        frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
        if frame is None:
            break
        frames.append(frame)
        coro = getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None)
        if coro is None:
            break
    frames.reverse()
    return frames


def _capture(slot_key: str, own: "asyncio.Task[Any] | None", opened: float) -> None:
    others: collections.Counter[str] = collections.Counter()
    tasks = asyncio.all_tasks()
    for task in tasks:
        if task is own:
            continue
        chain = _await_chain(task)
        others[_frame(chain[0]) if chain else "-"] += 1
    own_stack = _await_chain(own)[:_OWN_FRAMES] if own is not None else []
    logger.info(
        "turn_timing stage=prep_stacks slot=%s at_ms=%.1f tasks=%d own=%s others=%s",
        slot_key,
        (time.monotonic() - opened) * 1000.0,
        len(tasks),
        ">".join(_frame(f) for f in own_stack) or "-",
        ",".join(f"{name}*{n}" for name, n in others.most_common(_TOP_FRAMES)),
    )


def prep_window_open(slot_key: str, origin: str, own: "asyncio.Task[Any] | None") -> object:
    """Arm the stack captures for one person's session preparation, or return None.

    The caller (``turn_timing.prep_window_open``) asks only for a turn on an attended
    slot; *origin* is kept for the caller's signature. Only one window is armed.
    """
    del origin
    if _state["window"] is not None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    opened = time.monotonic()
    handles = [loop.call_later(ms / 1000.0, _capture, slot_key, own, opened) for ms in STACK_AT_MS]
    # A preparation that raised never closes its window: the last handle frees it.
    handles.append(loop.call_later(STACK_AT_MS[-1] / 1000.0, _expire, handles))
    _state["window"] = handles
    return handles


def _expire(window: object) -> None:
    if _state["window"] is window:
        _state["window"] = None


def prep_window_close(window: object) -> None:
    """Cancel the captures *window* has not taken yet; None is a no-op."""
    if window is None:
        return
    for handle in window:  # type: ignore[attr-defined]
        handle.cancel()
    if _state["window"] is window:
        _state["window"] = None

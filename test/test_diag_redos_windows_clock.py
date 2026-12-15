"""Diagnostic only, never merged: thread_time readings of the push gate on each OS."""

import sys
import time
import warnings

from kiro_crew.security import is_denied


def test_diag_push_gate_thread_time_readings():
    def pump(flags: int) -> str:
        return "git " + ("\t-! " * flags) + "x"

    is_denied(pump(10))
    lines = [f"platform={sys.platform} info={time.get_clock_info('thread_time')}"]
    for flags in (10, 100, 1000):
        text = pump(flags)
        single = []
        wall = []
        for _ in range(5):
            w = time.perf_counter()
            s = time.thread_time()
            is_denied(text)
            single.append(time.thread_time() - s)
            wall.append(time.perf_counter() - w)
        calls = 0
        s = time.thread_time()
        while time.thread_time() - s < 0.0625 and calls < 64:
            is_denied(text)
            calls += 1
        batched = (time.thread_time() - s) / calls
        lines.append(
            f"flags={flags} single={[round(x, 4) for x in single]} "
            f"wall={[round(x, 4) for x in wall]} batched={batched:.4f} calls={calls}"
        )
    warnings.warn("REDOS-DIAG " + " || ".join(lines), stacklevel=1)

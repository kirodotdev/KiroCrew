"""Run gates side by side without filling the developer's machine.

Stdlib only, and loaded by path (the scripts directory is not a package).

``pre_push_gate.py`` has more than 50 gates. One after the other they take most of an hour;
all at once they need more memory than a laptop has (the TypeScript check, the duplicate
scan and mypy take 3.5 to 4.5 GB each). So a gate says what it needs in ``gate_map.json``,
and this module starts a gate only when the sum fits:

* ``mem_mb``   memory at its peak; :data:`DEFAULT_MEM_MB` when the map does not say;
* ``threads``  processors it keeps busy; 1 when the map does not say;
* ``needs``    the id of a gate that must pass first. When it does not pass, the gate
  is ``blocked``: its own result would only repeat that failure;
* ``alone``    it starts after every other gate ended. It has its own workers, so
  nothing may run beside it but a ``background`` gate, and that with plenty of memory;
* ``background``  long, one processor, and it writes only its own cache (mypy).

Half of the processors stay free for the developer's other work.
"""

import concurrent.futures
import os
import re
import time
from typing import NamedTuple

DEFAULT_MEM_MB = 400
MAX_SLOTS = 8
# Share of the free memory the gates may plan with. A measured peak is one machine's.
MEMORY_SHARE = 0.8
# When the free memory cannot be read: one large gate at a time, small ones beside it.
UNKNOWN_FREE_MB = 6000
# What the tests lose workers without: xdist_budget.py starts one for each 5 GiB free, so
# with less than two workers' room beside mypy they would take longer than waiting for it.
ALONE_ROOM_MB = 10_000

CGROUP_ROOT = "/sys/fs/cgroup"


class Done(NamedTuple):
    """How one gate ended: pass, fail, cannot, blocked or low-memory."""

    status: str
    tail: str
    seconds: float


def cpu_slots():
    """Processors the gates may keep busy: half of this process's, 2 to MAX_SLOTS."""
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 2
    return min(max(cpus // 2, 2), MAX_SLOTS)


def _first_line(path):
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def _cgroup_free_mb():
    """Room left under the tightest cgroup v2 limit above this process, or None.

    A container's limit is not in ``/proc/meminfo``, which shows the host's memory.
    """
    group = next(
        (part[3:] for part in _lines("/proc/self/cgroup") if part.startswith("0::")), ""
    ).strip("/")
    rooms = []
    while True:
        folder = os.path.join(CGROUP_ROOT, group)
        limit, used = (
            _first_line(os.path.join(folder, n)) for n in ("memory.max", "memory.current")
        )
        if limit.isdigit() and used.isdigit():
            # File cache is counted as used, and the kernel drops it under pressure.
            cache = next(
                (
                    int(line.split()[1])
                    for line in _lines(os.path.join(folder, "memory.stat"))
                    if line.startswith("inactive_file ")
                ),
                0,
            )
            rooms.append((int(limit) - int(used) + cache) // 2**20)
        if not group:
            return max(min(rooms), 0) if rooms else None
        group = os.path.dirname(group)


def _lines(path):
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            return handle.read().splitlines()
    except OSError:
        return []


def free_mb():
    """Memory this process and its children can still take in MiB, or None when unknown."""
    found = [
        int(line.split()[1]) // 1024
        for line in _lines("/proc/meminfo")
        if line.startswith("MemAvailable:")
    ]
    limited = _cgroup_free_mb() if found else None
    return min(found + ([limited] if limited is not None else [])) if found else None


def seconds_of(gate):
    """The measured seconds in a gate's ``slow`` note, 0 without one."""
    match = re.match(r"\d+(?:\.\d+)?", gate.get("slow", ""))
    return float(match.group()) if match else 0.0


def _start_order(gates):
    """Gates that run alone last. Before them the widest first, since it never fits beside
    three others, and then the longest, which ends soonest."""
    return sorted(gates, key=lambda g: (bool(g.get("alone")), -g.get("threads", 1), -seconds_of(g)))


def run_all(gates, run_one, report, slots=None, room_mb=None, free=None, stop=lambda: None):
    """Run every gate and return ``{id: Done}``.

    ``run_one(gate, threads)`` returns ``(status, tail)`` and must not raise.
    ``report(gate, done)`` is called from this thread as each gate ends. ``free()`` is the
    free memory in MiB, and ``stop()`` ends the running gates when this call is interrupted.
    """
    slots = slots or cpu_slots()
    free = free or free_mb
    if room_mb is None:
        known = free()
        room_mb = (UNKNOWN_FREE_MB if known is None else known) * MEMORY_SHARE
    ids = {gate["id"] for gate in gates}
    waiting = _start_order(gates)
    running: dict = {}
    done: dict = {}

    def finish(gate, result):
        done[gate["id"]] = result
        report(gate, result)

    def threads_of(gate):
        return min(gate.get("threads", 1), slots)

    def timed(gate, threads):
        started = time.monotonic()
        status, tail = run_one(gate, threads)
        return Done(status, tail, time.monotonic() - started)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=slots)
    try:
        while waiting or running:
            for gate in list(waiting):
                first = gate.get("needs")
                if first in ids and first not in done:
                    continue
                if first in done and done[first].status != "pass":
                    waiting.remove(gate)
                    finish(gate, Done("blocked", "{} did not pass".format(first), 0.0))
                    continue
                need = gate.get("mem_mb", DEFAULT_MEM_MB)
                busy = sum(threads_of(g) for g in running.values())
                held = sum(g.get("mem_mb", DEFAULT_MEM_MB) for g in running.values())
                if gate.get("alone") and (running or waiting[0] is not gate):
                    beside = all(g.get("background") for g in running.values())
                    if waiting[0] is not gate or not beside or held + ALONE_ROOM_MB > room_mb:
                        continue
                if running and (busy + threads_of(gate) > slots or held + need > room_mb):
                    continue
                if need > room_mb and not running:
                    known = free()
                    if known is not None and need > known:
                        waiting.remove(gate)
                        note = "needs about {} MB, {} MB are free".format(need, known)
                        finish(gate, Done("low-memory", note, 0.0))
                        continue
                waiting.remove(gate)
                threads = threads_of(gate)
                running[pool.submit(timed, gate, threads)] = gate
            if running:
                ended, _ = concurrent.futures.wait(
                    running, return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in ended:
                    finish(running.pop(future), future.result())
    except BaseException:
        # A Ctrl-C: leaving the pool would first wait for every running gate.
        pool.shutdown(wait=False, cancel_futures=True)
        stop()
        raise
    pool.shutdown()
    return done

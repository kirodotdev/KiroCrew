"""The optional 2000-session ramp (``--only ramp2000``): where does the event loop stall?

Shape of the EC2 ``ramp.sh`` / ``ramp.py`` run: chats opened in tiers, at most
``inflight`` turns at once, each sending one message, every chat kept open. While
it runs, a probe times ``GET /api/health`` every 100 ms; once an answer has been
outstanding ``DUMP_AFTER_SECS`` the bench takes a ``py-spy dump`` of the gateway
(the loop thread's stack at that moment) and again every ``DUMP_EVERY_SECS`` the
stall lasts. Gateway RSS is read every 5 s. The gateway's own stall exit is raised
to its maximum (``dashboard.loop_stall_exit_after_secs`` = 300) so the run finishes
and the stall is measured instead of ending the process; its own stall
enrichment lines in ``gateway.log`` are copied into the result too.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import phases
from client import Client
from scenarios import _one_chat, pct

#: The watchdog's stall exit is raised to this (the config maximum) for the ramp.
STALL_EXIT_SECS = 300
DUMP_AFTER_SECS = 2.0
DUMP_EVERY_SECS = 5.0
#: Stalls shorter than this are counted but not listed one by one.
LIST_STALL_SECS = 1.0


def rss_mb(pid: int) -> float:
    with open(f"/proc/{pid}/status", encoding="ascii") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


class StallWatch:
    """Health-probe stalls, with a py-spy dump of the gateway during each long one."""

    def __init__(self, port: int, pid: int, out_dir: Path, ready: list[int]) -> None:
        self._url = f"http://127.0.0.1:{port}/api/health"
        self._pid = pid
        self._out = out_dir
        self._ready = ready
        self._stop = threading.Event()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._sent: float | None = None
        self.stalls: list[dict[str, Any]] = []
        self.dumps: list[dict[str, Any]] = []
        self.rss: list[tuple[float, int, float]] = []
        self._t0 = time.monotonic()
        self._spy = phases.find_py_spy()

    def _probe(self) -> None:
        while not self._stop.is_set():
            self._sent = time.monotonic()
            at_ready = self._ready[0]
            try:
                with self._opener.open(self._url, timeout=STALL_EXIT_SECS) as resp:
                    resp.read()
            except (OSError, urllib.error.URLError):
                pass
            took = time.monotonic() - self._sent
            self._sent = None
            if took >= 0.5:
                self.stalls.append(
                    {
                        "secs": round(took, 2),
                        "ready": at_ready,
                        "t": round(time.monotonic() - self._t0, 1),
                    }
                )
            self._stop.wait(0.1)

    def _dump(self, age: float) -> None:
        if not self._spy:
            return
        path = self._out / f"stall-dump-{len(self.dumps):03d}.txt"
        try:
            text = subprocess.run(
                [self._spy, "dump", "--pid", str(self._pid), "--nonblocking"],
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
                errors="replace",
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            text = f"py-spy dump failed: {exc}"
        path.write_text(text, encoding="utf-8")
        self.dumps.append(
            {
                "file": path.name,
                "age_s": round(age, 1),
                "ready": self._ready[0],
                "loop": loop_frames(text),
                "gil": gil_frames(text),
            }
        )

    def _watch(self) -> None:
        dumped_at: float | None = None
        while not self._stop.is_set():
            sent = self._sent
            now = time.monotonic()
            age = now - sent if sent is not None else 0.0
            if age >= DUMP_AFTER_SECS and (dumped_at is None or now - dumped_at >= DUMP_EVERY_SECS):
                self._dump(age)
                dumped_at = time.monotonic()
            elif age < DUMP_AFTER_SECS:
                dumped_at = None
            if not self.rss or now - self._t0 - self.rss[-1][0] >= 5:
                try:
                    self.rss.append(
                        (round(now - self._t0, 1), self._ready[0], round(rss_mb(self._pid)))
                    )
                except OSError:
                    pass
            self._stop.wait(0.2)

    def __enter__(self) -> "StallWatch":
        self._threads = [
            threading.Thread(target=f, daemon=True) for f in (self._probe, self._watch)
        ]
        for t in self._threads:
            t.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=STALL_EXIT_SECS + 10)


def _frames(dump: str, header: str, depth: int) -> list[str]:
    blocks = re.split(r"\n(?=Thread )", dump)
    block = next((b for b in blocks if header in b.split("\n", 1)[0]), "")
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    return lines[: depth + 1]


def loop_frames(dump: str, depth: int = 14) -> list[str]:
    """The gateway's main (event-loop) thread in a ``py-spy dump``, header first."""
    return _frames(dump, '"MainThread"', depth)


def gil_frames(dump: str, depth: int = 14) -> list[str]:
    """The thread holding the GIL in a ``py-spy dump`` (``active+gil``), header first.

    The loop thread shows idle in ``select`` while another thread holds the GIL:
    it cannot run its ready callbacks until that thread lets go.
    """
    return _frames(dump, "+gil)", depth)


def _watchdog_lines(home: Path) -> list[str]:
    out: list[str] = []
    for log in sorted(home.glob("gateway.log*")):
        try:
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                if "event loop silent" in line or "heartbeat lag" in line:
                    out.append(line[:300])
        except OSError:
            continue
    return out


def ramp(
    c: Client,
    pid: int,
    home: Path,
    project: Path,
    total: int,
    step: int,
    inflight: int,
    out_dir: Path,
) -> dict[str, Any]:
    """Open ``total`` chats in tiers of ``step``, ``inflight`` turns at once, all kept open."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ready = [0]
    recs: list[dict[str, Any]] = [{} for _ in range(total)]
    tiers: list[dict[str, Any]] = []
    lock = threading.Lock()
    t0 = time.monotonic()
    with StallWatch(c.port, pid, out_dir, ready) as watch:
        for start in range(0, total, step):
            tier_end = min(total, start + step)
            gate = threading.Semaphore(inflight)
            threads = []
            tt = time.monotonic()

            def run(i: int) -> None:
                try:
                    _one_chat(c, str(project), "ramp", i, recs[i])
                    if "t_first_text" in recs[i] and not recs[i].get("errors"):
                        with lock:
                            ready[0] += 1
                finally:
                    gate.release()

            for i in range(start, tier_end):
                gate.acquire()
                th = threading.Thread(target=run, args=(i,), daemon=True)
                th.start()
                threads.append(th)
            for th in threads:
                th.join(timeout=1800)
            mine = recs[start:tier_end]
            ttft = [r["t_first_text"] - r["t_send"] for r in mine if "t_first_text" in r]
            tiers.append(
                {
                    "tier": tier_end,
                    "ready": ready[0],
                    "wall_s": round(time.monotonic() - tt, 1),
                    "ttft_p50_s": pct(ttft, 50),
                    "ttft_p95_s": pct(ttft, 95),
                    "errors": sum(1 for r in mine if r.get("errors")),
                    "rss_mb": round(rss_mb(pid)),
                }
            )
            print(f"ramp tier {tiers[-1]}", flush=True)
    longest = sorted(watch.stalls, key=lambda s: -s["secs"])
    errors: dict[str, int] = {}
    for r in recs:
        for e in r.get("errors", []):
            errors[e[:100]] = errors.get(e[:100], 0) + 1
    return {
        "units": total,
        "watchdog_stall_exit_s": STALL_EXIT_SECS,
        "note": f"the gateway's stall exit was raised to {STALL_EXIT_SECS} s (dashboard.loop_stall_exit_after_secs) so the run finishes; the EC2 ramps exited after about 20 s of silence",
        "ready": ready[0],
        "wall_s": round(time.monotonic() - t0, 1),
        "loop_max_stall_s": longest[0]["secs"] if longest else 0.0,
        "longest_stalls": longest[:10],
        "stalls_over_1s": sum(1 for s in watch.stalls if s["secs"] >= LIST_STALL_SECS),
        "stall_dumps": watch.dumps[:40],
        "rss_mb_max": max((r[2] for r in watch.rss), default=0),
        "rss_mb_by_ready": watch.rss[:: max(1, len(watch.rss) // 40)],
        "tiers": tiers,
        "errors": sum(errors.values()),
        "error_kinds": dict(sorted(errors.items(), key=lambda kv: -kv[1])[:8]),
        "watchdog_log": _watchdog_lines(home)[:40],
    }

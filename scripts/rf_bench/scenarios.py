"""The bench scenarios. Each drives the real dashboard API of one running gateway.

Every scenario returns a plain dict: the gateway's own CPU-seconds while it ran
(``/proc/<pid>/stat``, all threads, no children), per unit (a session start with
its first turn, or a workflow step), the slowest ``/api/health`` answer (the
longest the event loop kept a request waiting), wall p50 / p95 per unit, and
errors. ``run.py`` adds the profile split.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from client import Client, LoopProbe, proc_cpu, tree_cpu

#: The EC2 burst prompt shape (``PLAIN=1`` in ``i1.py``); the fake answers any text.
PROMPT = "Reply with one short sentence that contains the word {word}. Use no tool."
SETTLE_IDLE_CORES = 0.05
SETTLE_MAX_SECS = 10.0


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 3)


def settle(pid: int, max_secs: float = SETTLE_MAX_SECS) -> float:
    """Wait until the gateway idles (under ``SETTLE_IDLE_CORES`` for 1 s); seconds waited."""
    t0 = time.monotonic()
    last = proc_cpu(pid)
    while time.monotonic() - t0 < max_secs:
        time.sleep(1.0)
        now = proc_cpu(pid)
        if now - last < SETTLE_IDLE_CORES:
            break
        last = now
    return round(time.monotonic() - t0, 1)


def _parallel(fn: Callable[[int], None], n: int) -> None:
    threads = [threading.Thread(target=fn, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


class Meter:
    """Gateway CPU, child CPU and loop stall across one measured window."""

    def __init__(self, c: Client, pid: int) -> None:
        self.pid = pid
        self.probe = LoopProbe(c.port)

    def __enter__(self) -> "Meter":
        self.cpu0 = proc_cpu(self.pid)
        self.kids0 = tree_cpu(self.pid)
        self.t0 = time.monotonic()
        self.probe.__enter__()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.probe.__exit__()
        self.wall = time.monotonic() - self.t0
        self.cpu = proc_cpu(self.pid) - self.cpu0
        self.kids = max(0.0, tree_cpu(self.pid) - self.kids0)

    def result(self, units: int) -> dict[str, Any]:
        return {
            "units": units,
            "gateway_cpu_s": round(self.cpu, 3),
            "cpu_per_unit_s": round(self.cpu / max(units, 1), 4),
            "children_cpu_s": round(self.kids, 3),
            "wall_s": round(self.wall, 2),
            "loop_max_stall_s": round(self.probe.max_stall, 3),
        }


def _chat_stats(recs: list[dict[str, Any]]) -> dict[str, Any]:
    walls = [r["t_done"] - r["t_create"] for r in recs if "t_done" in r and "t_create" in r]
    ttft = [r["t_first_text"] - r["t_send"] for r in recs if "t_first_text" in r]
    errors = [e for r in recs for e in r.get("errors", [])]
    return {
        "unit_wall_p50_s": pct(walls, 50),
        "unit_wall_p95_s": pct(walls, 95),
        "ttft_p50_s": pct(ttft, 50),
        "ttft_p95_s": pct(ttft, 95),
        "errors": len(errors),
        "error_sample": errors[:3],
    }


def _one_chat(c: Client, project: str, tag: str, i: int, rec: dict[str, Any]) -> None:
    rec["t_create"] = time.monotonic()
    try:
        rec["slot"] = c.open_slot(f"bench {tag} #{i}", project)
        c.send(rec["slot"], PROMPT.format(word=f"{tag}-{i}"), rec)
    except Exception as exc:  # noqa: BLE001 - one failed chat is a counted error
        rec.setdefault("errors", []).append(f"{type(exc).__name__}: {str(exc)[:300]}")
        rec["t_done"] = time.monotonic()


def _close(c: Client, recs: list[dict[str, Any]]) -> None:
    def one(i: int) -> None:
        if recs[i].get("slot"):
            try:
                c.close_slot(recs[i]["slot"])
            except Exception:  # noqa: BLE001 - a slot that will not close is left to teardown
                pass

    _parallel(one, len(recs))


def chats(
    c: Client,
    pid: int,
    project: Path,
    n: int,
    tag: str,
    hold: float = 0.0,
    tail: float | None = None,
) -> dict[str, Any]:
    """N chats opened at once, each with one turn; then all closed and the gateway settled.

    *hold* keeps the chats open that long before the close, and a *tail* replaces
    the settle with a fixed wait: the EC2 ``burstgil.sh`` window (31 s, 60 s).
    """
    recs: list[dict[str, Any]] = [{} for _ in range(n)]
    with Meter(c, pid) as m:
        _parallel(lambda i: _one_chat(c, str(project), tag, i, recs[i]), n)
    out = m.result(n) | _chat_stats(recs)
    cpu1 = proc_cpu(pid)
    time.sleep(hold)
    _close(c, recs)
    if tail is None:
        out["settle_s"] = settle(pid)
    else:
        time.sleep(tail)
        out["settle_s"] = tail
    out["close_settle_cpu_s"] = round(proc_cpu(pid) - cpu1, 3)
    out["cpu_per_unit_with_close_s"] = round(
        (out["gateway_cpu_s"] + out["close_settle_cpu_s"]) / n, 4
    )
    return out


def single(c: Client, pid: int, project: Path, tag: str) -> dict[str, Any]:
    """One chat; its slot stays open so the next one can join its process."""
    rec: dict[str, Any] = {}
    with Meter(c, pid) as m:
        _one_chat(c, str(project), tag, 0, rec)
    return m.result(1) | _chat_stats([rec]) | {"slot": rec.get("slot")}


def person_under_load(
    c: Client, pid: int, project: Path, n: int, spawned: Callable[[str], list[dict[str, Any]]]
) -> dict[str, Any]:
    """N agent-started sessions (``/api/spawn`` under one parent chat) start at once;
    0.5 s in, a person opens a chat and sends one turn."""
    parent = c.open_slot("bench spawn parent", str(project))
    person: dict[str, Any] = {}
    errors: list[str] = []
    with Meter(c, pid) as m:

        def spawn(i: int) -> None:
            try:
                c.call(
                    "POST",
                    "/api/spawn",
                    {
                        "task": PROMPT.format(word=f"sub-{i}"),
                        "parent_session": f"dashboard:{parent}",
                        "label": f"bench-sub-{i}",
                    },
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc)[:300])

        loader = threading.Thread(target=_parallel, args=(spawn, n))
        loader.start()
        time.sleep(0.5)
        _one_chat(c, str(project), "person", 0, person)
        loader.join()
        deadline = time.monotonic() + 240
        done: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            mine = spawned(parent)
            done = [a for a in mine if a.get("done")]
            if len(mine) >= n - len(errors) and len(done) == len(mine):
                break
            time.sleep(0.25)
    out = m.result(n) | {
        "person_ttft_s": (
            round(person["t_first_text"] - person["t_send"], 3)
            if "t_first_text" in person
            else None
        ),
        "person_wall_s": round(person["t_done"] - person["t_create"], 3),
        "spawn_errors": len(errors),
        "spawn_error_sample": errors[:3],
        "spawned_done": len(done),
        "person_errors": person.get("errors", []),
    }
    for key in (parent, person.get("slot")):
        if key:
            try:
                c.close_slot(key)
            except Exception:  # noqa: BLE001
                pass
    out["settle_s"] = settle(pid)
    return out


WORKFLOW = """
META = {{"name": "rf-bench-{n}", "description": "rf-bench {n} leaf steps", "phases": [{{"title": "Leaves"}}]}}

async def workflow(ctx):
    outs = await ctx.parallel([
        (lambda i=i: ctx.agent("Reply with the word leaf-" + str(i) + ".", label="leaf-" + str(i), phase="Leaves"))
        for i in range({n})
    ])
    return {{"ok": sum(1 for o in outs if o), "n": {n}}}
"""


def workflow(c: Client, pid: int, n: int) -> dict[str, Any]:
    """One workflow of N parallel ``ctx.agent`` steps, run to its end."""
    status = "?"
    detail: Any = None
    with Meter(c, pid) as m:
        r = c.call(
            "POST", "/api/workflows/run", {"source": WORKFLOW.format(n=n), "name": f"rf-bench-{n}"}
        )
        run_id = r.get("run_id") if isinstance(r, dict) else None
        deadline = time.monotonic() + 300
        while run_id and time.monotonic() < deadline:
            st = c.call("GET", f"/api/workflows/runs/{run_id}") or {}
            status = str(st.get("status") or (st.get("run") or {}).get("status") or "?")
            if status not in (
                "running",
                "pending",
                "queued",
                "admitted",
                "starting",
                "created",
                "waiting",
                "?",
            ):
                detail = st.get("result") or (st.get("run") or {}).get("result")
                break
            time.sleep(0.25)
        if not run_id:
            detail = r
    out = m.result(n) | {"status": status, "result": str(detail)[:200]}
    out["settle_s"] = settle(pid)
    return out

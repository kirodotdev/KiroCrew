#!/usr/bin/env python3
"""rf-bench harm: what holding background work for a person costs that person's own work.

No workers. A person sends turns on one chat for the whole scenario, back to back or
``--person-gap`` seconds apart, while the work under test runs:
``spawnN`` (N sub-agents under the person's other chat, ``/api/spawn``) and
``workflowN`` (one workflow of N parallel ``ctx.agent`` steps). Reports each
scenario's wall time to its end and how many person turns ran meanwhile. Compare two
source trees with ``--src``.

    ../../.venv/bin/python scripts/rf_bench/harm.py --out harm.json --src <tree>/src
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402
import scenarios  # noqa: E402
from client import Client  # noqa: E402
from run import spawned_under  # noqa: E402


class PersonLoop:
    """Turns on one person chat, back to back, until stopped."""

    def __init__(self, c: Client, proj: str, gap: float = 0.0, slow: bool = False) -> None:
        self.c = c
        self.gap = gap
        self.prompt = "[[SLOW]]\nReply with the word ok." if slow else "Reply with the word ok."

        self.slot = c.open_slot("harm person", proj)
        self.turns = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stop.is_set():
            self.c.send(self.slot, self.prompt, {}, timeout=120)
            self.turns += 1
            self.stop.wait(self.gap)

    def __enter__(self) -> "PersonLoop":
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop.set()
        self.thread.join(180)


def spawn(c: Client, proj: str, n: int) -> dict[str, Any]:
    parent = c.open_slot("harm parent", proj)
    t0 = time.monotonic()
    for i in range(n):
        c.call(
            "POST",
            "/api/spawn",
            {
                "task": f"Reply with the word sub-{i}.",
                "parent_session": f"dashboard:{parent}",
                "label": f"harm-sub-{i}",
            },
        )
    read = spawned_under(c)
    done: list[dict[str, Any]] = []
    deadline = t0 + 600
    while time.monotonic() < deadline:
        mine = read(parent)
        done = [a for a in mine if a.get("done")]
        if len(mine) >= n and len(done) == len(mine):
            break
        time.sleep(0.25)
    return {"wall_s": round(time.monotonic() - t0, 2), "done": len(done), "n": n}


def workflow(c: Client, n: int) -> dict[str, Any]:
    t0 = time.monotonic()
    r = c.call(
        "POST",
        "/api/workflows/run",
        {"source": scenarios.WORKFLOW.format(n=n), "name": f"harm-{n}"},
    )
    run_id = r.get("run_id") if isinstance(r, dict) else None
    status = "?"
    while run_id and time.monotonic() - t0 < 600:
        st = c.call("GET", f"/api/workflows/runs/{run_id}") or {}
        status = str(st.get("status") or (st.get("run") or {}).get("status") or "?")
        if status in ("finished", "failed", "cancelled"):
            break
        time.sleep(0.25)
    return {"wall_s": round(time.monotonic() - t0, 2), "status": status, "n": n}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--person-gap", type=float, default=0.0, help="seconds between person turns")
    ap.add_argument("--only", default="", help="comma-separated scenario names")
    ap.add_argument(
        "--person-secs", type=float, default=0.0, help="engine time of each person turn"
    )
    args = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="rf-harm-"))
    doc: dict[str, Any] = {"src": args.src, "rows": []}
    try:
        frames = {"RF_BENCH_SLOW_CHUNKS": round(args.person_secs / 0.5)} if args.person_secs else {}
        with gateway.boot(Path(args.src), work, {}, {"KIROCREW_TURN_TIMING": "1"}, frames) as h:
            c = Client(h.port, h.token)
            proj = h.home / "harm-proj"
            proj.mkdir()
            c.send(c.open_slot("warm", str(proj)), "Reply with the word ok.", {})
            for rep in range(args.repeat):
                for name, fn in (
                    ("spawn16", lambda: spawn(c, str(proj), 16)),
                    ("spawn64", lambda: spawn(c, str(proj), 64)),
                    ("workflow64", lambda: workflow(c, 64)),
                ):
                    if args.only and name not in args.only.split(","):
                        continue
                    with PersonLoop(
                        c, str(proj), args.person_gap, bool(args.person_secs)
                    ) as person:
                        t0 = time.monotonic()
                        row = fn()
                        row["scenario_wall_s"] = round(time.monotonic() - t0, 2)
                    row.update(name=name, rep=rep, person_turns=person.turns)
                    doc["rows"].append(row)
                    print(name, rep, json.dumps(row)[:300], flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    Path(args.out).write_text(json.dumps(doc, indent=2))


if __name__ == "__main__":
    main()

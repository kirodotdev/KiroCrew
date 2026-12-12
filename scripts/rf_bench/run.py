#!/usr/bin/env python3
"""rf-bench: the gateway's own CPU per session start and per workflow step, no model.

Boots one real ``kirocrew gateway --test-mode`` from a source tree on an
OS-assigned loopback port, with its own data home, against the packaged fake ACP
agent (an instant canned reply), and drives the dashboard API the way the EC2
burst scripts do. Reports, per scenario, the gateway process's CPU-seconds (not
wall) per unit, the longest event-loop stall seen by a health probe, wall p50 /
p95, and a py-spy split of the GIL-holding samples into named phases.

    python scripts/rf_bench/run.py                       # this tree, all scenarios
    python scripts/rf_bench/run.py --out new.json --compare old.json
    python scripts/rf_bench/run.py --src /path/to/other/worktree/src --only chats20

Run it with the repo's venv interpreter. Linux only (``/proc``). Needs py-spy for
the phase split (``RF_BENCH_PY_SPY``, ``PATH``, or
``~/.local/share/rf-bench-tools/bin/py-spy``); without it the phases are empty.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gateway  # noqa: E402
import phases  # noqa: E402
import ramp  # noqa: E402
import report  # noqa: E402
import scenarios  # noqa: E402
import seed  # noqa: E402
from client import Client, proc_cpu  # noqa: E402

#: Free memory the bench refuses to start under, and aborts below while running.
MIN_FREE_GIB = 16
#: Readiness frames per session the stub agent sends (calibrated, quick-bench.md).
DEFAULT_STATUS_REPEATS = 3
DEFAULT_CATALOG_TOOLS = 30
#: Past sessions in the test host's bench home when the real numbers were taken.
EC2_SEEDED_SESSIONS = 20000
#: The default: lived-in, yet cheap to clone (about 10 s, plus a 10 s restart).
QUICK_SEEDED_SESSIONS = 5000


def mem_available_gib() -> float:
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1048576
    return 0.0


def git_head(src: Path) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(src), "rev-parse", "--short=11", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "?"


def spawned_under(c: Client):
    def read(parent: str) -> list[dict[str, Any]]:
        rows = (c.call("GET", "/api/spawn") or {}).get("agents") or []
        return [
            a
            for a in rows
            if isinstance(a, dict) and a.get("parent") in (f"dashboard:{parent}", parent)
        ]

    return read


RAMP = "ramp2000"


def plan(args: argparse.Namespace, c: Client, pid: int, proj: Path) -> list[tuple[str, Any]]:
    small, large = args.n_small, args.n_large
    steps = [
        ("cold1", lambda: scenarios.single(c, pid, proj, "cold")),
        ("warm1", lambda: scenarios.single(c, pid, proj, "warm")),
        (f"chats{small}", lambda: scenarios.chats(c, pid, proj, small, f"b{small}")),
        (
            f"chats{large}",
            lambda: scenarios.chats(c, pid, proj, large, f"b{large}", args.hold, args.tail),
        ),
        (f"workflow{args.steps}", lambda: scenarios.workflow(c, pid, args.steps)),
        (
            f"person_under{large}",
            lambda: scenarios.person_under_load(c, pid, proj, large, spawned_under(c)),
        ),
    ]
    if args.only:
        wanted = set(args.only.split(","))
        steps = [s for s in steps if s[0] in wanted]
        if RAMP in wanted:
            # Optional only: about 20-40 minutes, never in the default run.
            out = Path(args.out).with_suffix(".raw")
            steps.append(
                (
                    RAMP,
                    lambda: ramp.ramp(
                        c,
                        pid,
                        proj.parent,
                        proj,
                        args.ramp_total,
                        args.ramp_step,
                        args.ramp_inflight,
                        out,
                    ),
                )
            )
    return steps


def run(args: argparse.Namespace) -> dict[str, Any]:
    src = Path(args.src).resolve()
    free = mem_available_gib()
    if free < MIN_FREE_GIB + 4:
        raise SystemExit(f"rf-bench: {free:.0f} GiB available; needs {MIN_FREE_GIB + 4} GiB")
    work = Path(tempfile.mkdtemp(prefix="rf-bench-"))
    embed = Path(args.embed_model) if args.embed_model else None
    if embed is not None and not embed.is_file():
        raise SystemExit(f"rf-bench: no embedding model at {embed}; drop --embed-model or --ec2")
    boot_config: dict[str, Any] = {}
    if args.only and RAMP in args.only.split(","):
        # Raised to its maximum so a long stall is measured instead of ending the gateway.
        boot_config["dashboard.loop_stall_exit_after_secs"] = ramp.STALL_EXIT_SECS
    frames = {
        "RF_BENCH_STATUS_REPEATS": args.status_repeats,
        "RF_BENCH_CATALOG_TOOLS": args.catalog_tools,
    }
    raw_dir = Path(args.out).with_suffix(".raw")
    raw_dir.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {
        "meta": {
            "sha": git_head(src),
            "src": str(src),
            "host": platform.node(),
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "py_spy": bool(phases.find_py_spy()),
            "options": {
                k: getattr(args, k)
                for k in (
                    "embed_model",
                    "seed_sessions",
                    "status_repeats",
                    "catalog_tools",
                    "hold",
                    "tail",
                    "ec2",
                )
            },
        },
        "scenarios": {},
    }
    t0 = time.monotonic()
    try:
        with gateway.boot(src, work, boot_config, {}, frames, embed) as handle:
            proj = handle.home / "bench-proj"
            proj.mkdir()
            if args.seed_sessions:
                c = Client(handle.port, handle.token)
                rec: dict[str, Any] = {}
                scenarios._one_chat(c, str(proj), "template", 0, rec)
                c.close_slot(rec["slot"])
                scenarios.settle(handle.proc.pid)
                doc["meta"] |= seed.clone(handle.home, rec["slot"], args.seed_sessions)
                t1 = time.monotonic()
                handle = handle.restart()
                doc["meta"]["restart_s"] = round(time.monotonic() - t1, 1)
            pid = handle.proc.pid
            doc["meta"]["boot_s"] = round(time.monotonic() - t0, 1)
            doc["meta"]["boot_cpu_s"] = round(proc_cpu(pid), 2)
            c = Client(handle.port, handle.token)
            warm_slot: list[str] = []
            for name, fn in plan(args, c, pid, proj):
                if mem_available_gib() < MIN_FREE_GIB:
                    doc["scenarios"][name] = {"skipped": "free memory under the floor"}
                    continue
                raw = raw_dir / f"{name}.txt"
                cpu0 = proc_cpu(pid)
                with phases.Sampler(pid, raw):
                    res = fn()
                res["scenario_cpu_s"] = round(proc_cpu(pid) - cpu0, 3)
                res.setdefault(
                    "cpu_per_unit_s",
                    round(res["scenario_cpu_s"] / max(res.get("units") or 1, 1), 4),
                )
                if res.get("slot"):
                    warm_slot.append(res.pop("slot"))
                res |= report.phase_split(raw, res)
                doc["scenarios"][name] = res
                print(report.progress_line(name, res), flush=True)
            for key in warm_slot:
                try:
                    c.close_slot(key)
                except Exception:  # noqa: BLE001 - teardown removes the home anyway
                    pass
            if args.keep_home:
                try:
                    shutil.copytree(handle.home, args.keep_home, symlinks=True, dirs_exist_ok=True)
                except shutil.Error:
                    pass  # sockets and lock files that vanished mid-copy
    finally:
        shutil.rmtree(work, ignore_errors=True)
    doc["meta"]["total_s"] = round(time.monotonic() - t0, 1)
    return doc


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--src",
        default=str(HERE.parent.parent / "src"),
        help="source tree to boot (default: this one)",
    )
    ap.add_argument(
        "--out", default="rf-bench.json", help="result JSON (raw profiles go to <out>.raw/)"
    )
    ap.add_argument(
        "--compare", help="an older result JSON: print the delta per scenario and phase"
    )
    ap.add_argument("--only", help="comma-separated scenario names")
    ap.add_argument("--n-small", type=int, default=20)
    ap.add_argument("--n-large", type=int, default=100)
    ap.add_argument("--steps", type=int, default=64)
    ap.add_argument("--keep-home", help="copy the bench data home here before teardown")
    ap.add_argument(
        "--seed-sessions",
        type=int,
        default=QUICK_SEEDED_SESSIONS,
        help="clone one closed chat this many times into the home first (the EC2 home held ~20000)",
    )
    ap.add_argument(
        "--status-repeats",
        type=int,
        default=DEFAULT_STATUS_REPEATS,
        help="full MCP status snapshots the stub sends per readiness report",
    )
    ap.add_argument(
        "--catalog-tools",
        type=int,
        default=DEFAULT_CATALOG_TOOLS,
        help="tools per MCP server in those snapshots (0: the plain fake)",
    )
    ap.add_argument(
        "--embed-model",
        default="",
        help="embedding model to link into the home, so memory embeds each turn (on with --ec2)",
    )
    ap.add_argument(
        "--hold",
        type=float,
        default=0.0,
        help="seconds the large burst stays open before its close",
    )
    ap.add_argument(
        "--tail", type=float, default=None, help="fixed seconds after the close instead of settling"
    )
    ap.add_argument("--ramp-total", type=int, default=2000, help="ramp2000: chats opened in all")
    ap.add_argument(
        "--ramp-step", type=int, default=1000, help="ramp2000: chats per tier (EC2 ramp: 1000)"
    )
    ap.add_argument(
        "--ramp-inflight", type=int, default=64, help="ramp2000: turns in flight (EC2 ramp: 64)"
    )
    ap.add_argument(
        "--ec2",
        action="store_true",
        help="the EC2 burstgil.sh window for calibration: chats100 only, 20000 seeded sessions, hold 31 s, tail 60 s",
    )
    args = ap.parse_args()
    if args.ec2:
        args.embed_model = args.embed_model or str(gateway.DEFAULT_EMBED_MODEL)
        args.only, args.seed_sessions, args.hold, args.tail = (
            f"chats{args.n_large}",
            EC2_SEEDED_SESSIONS,
            31.0,
            60.0,
        )
    doc = run(args)
    Path(args.out).write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(report.table(doc))
    if args.compare:
        print(report.compare(json.loads(Path(args.compare).read_text(encoding="utf-8")), doc))


if __name__ == "__main__":
    main()

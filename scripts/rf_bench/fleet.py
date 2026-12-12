#!/usr/bin/env python3
"""rf-bench fleet: one conductor batch-dispatches N workers; a person's turns beside them.

Model-free (the fake ACP agent), on the real gateway from ``--src``. The conductor
records a goal and calls ``POST /api/work-ledger/dispatch`` exactly as its
``work_dispatch`` MCP call does (``X-Internal-Secret`` + ``X-Session-Key``), so the
workers are dispatched workers: background class, bound items, real seeds. Each
seed streams for ``SLOW_CHUNKS x SLOW_CHUNK_DELAY_SECS`` (15 s) with a tool call, so
the workers are both starting and running while the person probes.

Probes: a person's new chat (time to first text), a person's turn on an open chat,
and a turn on the conductor's own chat; alone first, then every ``--gap`` seconds
while the batch runs. ``py-spy record --gil`` of the gateway covers the whole loaded
window; the holders are summed by the deepest ``kiro_crew`` frame of each sample.

    ../../.venv/bin/python scripts/rf_bench/fleet.py --workers 300 --out fleet.json
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402
import phases  # noqa: E402
from client import Client, LoopProbe, proc_cpu  # noqa: E402

SEED = "[[SLOW]]\n[[TOOL]]\nWork item {{n}}: reply when done."


def _secret(home: Path, port: int) -> str:
    for pattern in (f"run/gateway-{port}.secret", ".local_secret", "run/*.secret"):
        for path in sorted(glob.glob(str(home / pattern))):
            text = Path(path).read_text(encoding="utf-8").strip()
            if text:
                return text
    raise SystemExit("rf-bench fleet: no internal secret in the bench home")


def _internal(port: int, secret: str, session_key: str, path: str, body: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method="POST",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": secret,
            "X-Session-Key": session_key,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=600) as resp:
        return json.loads(resp.read() or b"{}")


def _ttft(rec: dict[str, Any]) -> float | None:
    if "t_first_text" in rec:
        return round(rec["t_first_text"] - rec["t_send"], 3)
    return None


def worker_turns(home: Path) -> dict[str, int]:
    """Worker sessions on disk: how many there are and how many hold a reply."""
    seen = done = 0
    for path in home.glob("sessions/dashboard_chat-*.jsonl"):
        try:
            lines = path.read_text(errors="replace").splitlines()
            meta = json.loads(lines[0]) if lines else {}
        except (OSError, ValueError):
            continue
        if meta.get("agent") != "kirocrew-worker":
            continue
        seen += 1
        done += any('"role": "assistant"' in line for line in lines[1:])
    return {"sessions": seen, "replied": done}


def probe_round(c: Client, proj: str, label: str, person_slot: str, conductor: str) -> dict:
    row: dict[str, Any] = {"label": label, "t": round(time.time(), 1)}
    new: dict[str, Any] = {}
    t0 = time.monotonic()
    slot = c.open_slot(f"person probe {label}", proj)
    row["slot"] = slot
    c.send(slot, "Reply with the word ok.", new)
    row["new_chat"] = round(new["t_first_text"] - t0, 3) if "t_first_text" in new else None
    turn: dict[str, Any] = {}
    c.send(person_slot, "Reply with the word again.", turn)
    row["person_turn"] = _ttft(turn)
    cond: dict[str, Any] = {}
    c.send(conductor, "A person asks: reply with the word ok.", cond)
    row["conductor_turn"] = _ttft(cond)
    row["errors"] = [*new.get("errors", []), *turn.get("errors", []), *cond.get("errors", [])][:3]
    try:
        c.close_slot(slot)
    except Exception:  # noqa: BLE001
        pass
    return row


def holders(raw: Path, top: int = 25) -> dict[str, Any]:
    """GIL samples by the deepest kiro_crew frame (py-spy raw: ``stack count`` lines)."""
    deep: collections.Counter[str] = collections.Counter()
    inclusive: collections.Counter[str] = collections.Counter()
    loop_leaf: collections.Counter[str] = collections.Counter()
    total = 0
    if not raw.is_file():
        return {"samples": 0}
    for line in raw.read_text(errors="replace").splitlines():
        stack, _, n = line.rpartition(" ")
        if not n.isdigit():
            continue
        count = int(n)
        total += count
        parts = stack.split(";")
        frames = [f for f in parts if "kiro_crew" in f]
        leaf = frames[-1] if frames else "(no kiro_crew frame)"
        deep[leaf] += count
        if "cli.py" in leaf or not frames:
            loop_leaf[parts[-1][:160]] += count
        for name in {
            f.split(" (")[0] + " (" + f.split(" (")[-1].split(":")[0] + ")" for f in frames
        }:
            inclusive[name] += count

    def rows(counter: collections.Counter[str]) -> list[dict[str, Any]]:
        return [
            {"frame": f[:200], "share": round(n / max(total, 1), 4)}
            for f, n in counter.most_common(top)
        ]

    return {
        "samples": total,
        "top": rows(deep),
        "inclusive": rows(inclusive),
        "loop_leaf": rows(loop_leaf),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--src", default=str(Path(__file__).resolve().parents[2] / "src"))
    ap.add_argument("--workers", type=int, default=300)
    ap.add_argument("--gap", type=float, default=10.0)
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--alone", type=int, default=3)
    ap.add_argument("--seed-sessions", type=int, default=0)
    ap.add_argument("--config", action="append", default=[], help="dotted=json, repeatable")
    ap.add_argument("--out", required=True)
    ap.add_argument(
        "--audit", action="store_true", help="sum CPU by gate class while a person waits"
    )
    ap.add_argument(
        "--embed",
        action="store_true",
        help="link the embedding model in, so every turn's memory build takes the admission",
    )
    ap.add_argument("--window-spy", type=float, default=0.0, help="py-spy each probe round for N s")
    args = ap.parse_args()
    config = {}
    for item in args.config:
        key, _, value = item.partition("=")
        config[key] = json.loads(value)
    work = Path(tempfile.mkdtemp(prefix="rf-fleet-"))
    out = Path(args.out)
    raw = out.with_suffix(".gil.txt")
    doc: dict[str, Any] = {"workers": args.workers, "config": config, "src": args.src}
    try:
        frames = {"RF_BENCH_STATUS_REPEATS": 3, "RF_BENCH_CATALOG_TOOLS": 30}
        env_extra = {"KIROCREW_TURN_TIMING": "1"}
        if args.audit:
            audit = out.with_suffix(".audit.jsonl")
            audit.unlink(missing_ok=True)
            env_extra["RF_GATE_AUDIT"] = str(audit.resolve())
            env_extra["PYTHONPATH"] = str(Path(__file__).resolve().parent / "audit")
        embed = gateway.DEFAULT_EMBED_MODEL if args.embed else None
        with gateway.boot(
            Path(args.src), work, config, env_extra, frames, embed_model=embed
        ) as handle:
            pid = handle.proc.pid
            c = Client(handle.port, handle.token)
            proj = handle.home / "fleet-proj"
            proj.mkdir()
            secret = _secret(handle.home, handle.port)
            made = c.call(
                "POST",
                "/api/chat/slots",
                {
                    "title": "fleet conductor",
                    "no_session_folder": True,
                    "agent": "kirocrew-conductor",
                },
            )
            conductor = str(made["key"])
            c.call("POST", f"/api/chat/slots/{conductor}/project", {"project": str(proj)})
            c.call("POST", "/api/chat/mode", {"slot": conductor, "mode": "trust"})
            first: dict[str, Any] = {}
            c.send(conductor, "Reply with the word ready.", first)
            _internal(
                handle.port,
                secret,
                f"dashboard:{conductor}",
                "/api/work-ledger/record",
                {"action": "goal", "goal": "rf-bench fleet", "round": 1},
            )
            person = c.open_slot("person chat", str(proj))
            c.send(person, "Reply with the word hello.", {})
            doc["alone"] = [
                probe_round(c, str(proj), f"alone{i}", person, conductor) for i in range(args.alone)
            ]
            cpu0 = proc_cpu(pid)
            t0 = time.monotonic()
            loaded: list[dict[str, Any]] = []
            with phases.Sampler(pid, raw), LoopProbe(handle.port) as probe:
                resp = _internal(
                    handle.port,
                    secret,
                    f"dashboard:{conductor}",
                    "/api/work-ledger/dispatch",
                    {
                        "title": "fleet w{{n}}",
                        "acceptance": {"kind": "file", "path": str(proj / "{{n}}.txt")},
                        "agent": "kirocrew-worker",
                        "seed": SEED,
                        "items": [{"n": f"{i:04d}"} for i in range(args.workers)],
                    },
                )
                doc["dispatch"] = {k: v for k, v in resp.items() if k != "items"}
                for i in range(args.rounds):
                    time.sleep(args.gap)
                    spy = None
                    if args.window_spy and phases.find_py_spy():
                        # An argv list, never a shell: py-spy on a pid this script started.
                        spy = subprocess.Popen(
                            [  # noqa: E501  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                                phases.find_py_spy(),
                                "record",
                                "--pid",
                                str(pid),
                                "--gil",
                                "--nonblocking",
                                "--threads",
                                "--rate",
                                "200",
                                "--duration",
                                str(int(args.window_spy)),
                                "--format",
                                "raw",
                                "--output",
                                str(out.with_suffix(f".run{i}.gil.txt")),
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    loaded.append(probe_round(c, str(proj), f"run{i}", person, conductor))
                    if spy is not None:
                        spy.wait(timeout=60)
                doc["loop_max_stall_s"] = round(probe.max_stall, 3)
            doc["loaded"] = loaded
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                doc["workers_done"] = worker_turns(handle.home)
                if doc["workers_done"]["replied"] >= args.workers:
                    break
                time.sleep(5)
            doc["all_done_s"] = round(time.monotonic() - t0, 1)
            doc["loaded_wall_s"] = round(time.monotonic() - t0, 1)
            doc["loaded_cpu_s"] = round(proc_cpu(pid) - cpu0, 2)
            doc["holders"] = holders(raw)
            logs = sorted(handle.home.glob("gateway.log*"))
            with out.with_suffix(".gwlog").open("w") as dst:
                for log in reversed(logs):
                    dst.write(log.read_text(errors="replace"))
            timing = {}
            for line in out.with_suffix(".gwlog").read_text(errors="replace").splitlines():
                m = re.search(
                    r"turn_timing outcome=\S+ slot=(\S+) .*?claim_ms=(\S+) build_prompt_ms=(\S+)",
                    line,
                )
                if m:
                    timing.setdefault(m.group(1), (m.group(2), m.group(3)))
            for row in doc.get("alone", []) + loaded:
                row["claim_ms"], row["build_prompt_ms"] = timing.get(
                    row.get("slot", ""), (None, None)
                )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out.write_text(json.dumps(doc, indent=2))
    for row in doc.get("alone", []) + doc.get("loaded", []):
        print(
            row["label"],
            row.get("new_chat"),
            row.get("person_turn"),
            row.get("conductor_turn"),
            "claim",
            row.get("claim_ms"),
            "build",
            row.get("build_prompt_ms"),
            row.get("errors"),
        )
    print("dispatch", doc.get("dispatch"))
    print("workers", doc.get("workers_done"), "all done at", doc.get("all_done_s"))
    print(
        "loaded cpu",
        doc.get("loaded_cpu_s"),
        "wall",
        doc.get("loaded_wall_s"),
        "stall",
        doc.get("loop_max_stall_s"),
    )
    for view in ("top", "inclusive", "loop_leaf"):
        print("--", view)
        for h in doc.get("holders", {}).get(view, [])[:20]:
            print(f"{h['share']:.3f}  {h['frame']}")


if __name__ == "__main__":
    main()

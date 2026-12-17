#!/usr/bin/env python3
"""Turn one signed-in run's probe results into the RFC's §9 answers, as Markdown.

Reads the newest result file per label under a results folder (the labels the
README's steps use: ``n1000``, ``optout``, ``first-call``, ``n100``,
``write-sync-off``, ``write-sync-on``) and prints one line per §9 item the kit
answers. An item whose run is missing prints ``not run``. It reads the files
only; it starts nothing and sends nothing. Stdlib only.

Usage: python3 fill_section9.py results/ [--kiro-cli-version "<what kiro-cli --version printed>"]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

LABELS = ("n1000", "optout", "first-call", "n100", "write-sync-off", "write-sync-on")


def newest(folder: Path) -> dict[str, dict[str, Any]]:
    """The newest result per label, read from ``<label>-<time>.json``."""
    found: dict[str, dict[str, Any]] = {}
    for label in LABELS:
        files = sorted(folder.glob(f"{label}-*.json"))
        if files:
            found[label] = json.loads(files[-1].read_text(encoding="utf-8")).get("probe") or {}
    return found


def dig(value: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def p50(run: dict[str, Any], key: str) -> str:
    v = dig(run, "timings_ms", key, "p50")
    p95 = dig(run, "timings_ms", key, "p95")
    return "not measured" if v is None else f"p50 {v} ms, p95 {p95} ms"


def answers(runs: dict[str, dict[str, Any]], cli_version: str) -> list[str]:
    def run(label: str) -> dict[str, Any] | None:
        return runs.get(label)

    out: list[str] = []
    n1000 = run("n1000")
    if n1000:
        first = n1000.get("list_first") or {}
        out.append(
            f"1. (kiro-cli v3) session-less `list` under Crew's `initialize`: "
            f"{first.get('outcome')}, total {first.get('total')}. Crew's own process: Phase 1 route run."
        )
        out.append(f"2. Entry shape: `{json.dumps(first.get('entry_shape'))}`.")
        out.append(f"4. `getSyncStatus`: `{json.dumps(dig(n1000, 'sync_status_first', 'value'))}`.")
    else:
        out += ["1. not run (`n1000`).", "2. not run (`n1000`).", "4. not run (`n1000`)."]
    optout = run("optout")
    if optout:
        out.append(f"   Control (`optout`): list answered `{json.dumps({k: v for k, v in (optout.get('list_first') or {}).items() if k in ('outcome', 'code', 'message')})}`.")
    fc = run("first-call")
    out.append(f"5. First call with sync on: {dig(fc, 'list_first', 'ms')} ms." if fc else "5. not run (`first-call`).")
    methods = (n1000 or {}).get("engine_memory_methods")
    out.append(f"7. Engine: `{cli_version or 'kiro-cli --version not given'}`; memory methods `{methods}`.")
    off, on = run("write-sync-off"), run("write-sync-on")
    if off:
        trips = dig(off, "write_pass", "round_trips") or []
        failed = [t for t in trips if "create" in t]
        out.append(f"9. (kiro-cli v3) session-less writes: {len(trips) - len(failed)} of {len(trips)} create/update/delete round trips answered; writes sent `{off.get('write_methods_sent')}`.")
        refusals = dig(off, "write_pass", "refusals") or {}
        out.append("10. Write refusals:")
        for name, ans in sorted(refusals.items()):
            out.append(f"    - `{name}`: {ans.get('outcome')} {ans.get('code', '')} {json.dumps(ans.get('message', ''))}".rstrip())
    else:
        out += ["9. not run (`write-sync-off`).", "10. not run (`write-sync-off`)."]
    if off and on:
        out.append(
            "11. Write timings, sync off vs on: create "
            f"{dig(off, 'write_pass', 'timings_ms', 'create_ms', 'p50')} vs {dig(on, 'write_pass', 'timings_ms', 'create_ms', 'p50')} ms (p50)."
        )
    else:
        out.append("11. not run (`write-sync-off` and `write-sync-on`).")
    for label in ("n100", "n1000"):
        r = run(label)
        if r:
            out.append(f"§7 list ({label}): first page {p50(r, 'list_100')}; all pages {p50(r, 'list_all_pages')}; get {p50(r, 'get')}.")
    out.append("3, 6, 8, 12 and items 1 and 9 on Crew's own process: see the README's 'Not in this kit'.")
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results", type=Path)
    ap.add_argument("--kiro-cli-version", default="")
    ns = ap.parse_args(argv)
    if not ns.results.is_dir():
        print(f"no such folder: {ns.results}", file=sys.stderr)
        return 2
    print("\n".join(answers(newest(ns.results), ns.kiro_cli_version)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

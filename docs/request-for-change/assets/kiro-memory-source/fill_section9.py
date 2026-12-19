#!/usr/bin/env python3
"""Turn one signed-in run's probe results into draft §9 answers, as Markdown.

Reads the newest result file per label under a results folder (the labels
``run_section9.sh`` uses) and prints, per §9 item the kit covers, what the run
observed: outcomes, counts and evidence fields, never a claim the files do not
hold. A missing run prints ``not run``; a failed call prints its outcome, not a
timing. Read the lines before pasting them. It reads the files only. Stdlib only.

Usage: python3 fill_section9.py results/ [--kiro-cli-version "<what kiro-cli --version printed>"]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

LABELS = ("n1000", "optout", "store-full", "n100", "write-sync-off", "first-call", "write-sync-on")
STEPS = ("create", "update", "delete")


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


def js(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def call(entry: Any) -> str:
    """One recorded call: its timing when it answered, else its outcome and error."""
    if not isinstance(entry, dict):
        return "not recorded"
    if entry.get("outcome") == "ok":
        return f"ok in {entry['ms']} ms" if entry.get("ms") is not None else "ok"
    return f"{entry.get('outcome')} {js({k: entry.get(k) for k in ('code', 'message') if k in entry})}"


def timing(run: dict[str, Any], key: str) -> str:
    t = dig(run, "timings_ms", key)
    return "not measured" if not t else f"p50 {t.get('p50')} ms, p95 {t.get('p95')} ms (n={t.get('n', '?')})"


def pages_failed(run: dict[str, Any]) -> str:
    """Page walks left out of the all-pages timing because a page failed or timed out."""
    n = run.get("list_all_pages_failed")
    return f", {n} walk(s) with a failed or timed-out page not timed" if n else ""


def ok_count(run: dict[str, Any], step: str) -> str:
    """How many round trips answered *step* ok, out of all of them."""
    trips = dig(run, "write_pass", "round_trips") or []
    if step == "create":
        ok = sum(1 for t in trips if "create" not in t)
    else:
        ok = sum(1 for t in trips if dig(t, step, "outcome") == "ok")
    return f"{ok}/{len(trips)}"


def step_counts(run: dict[str, Any]) -> str:
    if not isinstance(run.get("write_pass"), dict):
        return "write pass not recorded"
    return "; ".join(f"{step} ok {ok_count(run, step)}" for step in STEPS)


def run_error(run: dict[str, Any]) -> str:
    """The run's own failure: an exception, or an ``initialize`` that did not answer ok."""
    parts = []
    if run.get("error"):
        parts.append(f"run error: {run['error']}")
    init = run.get("initialize")
    if isinstance(init, dict) and init.get("outcome") != "ok":
        parts.append(f"initialize: {call(init)}")
    return f" ({'; '.join(parts)})" if parts else ""


def total(run: dict[str, Any] | None) -> str:
    """The store's size as the run's first list saw it."""
    t = dig(run, "list_first", "total")
    return "unknown" if t is None else str(t)


def answers(runs: dict[str, dict[str, Any]], cli_version: str) -> list[str]:
    out: list[str] = []
    n1000, optout, full = runs.get("n1000"), runs.get("optout"), runs.get("store-full")
    n100, off, first, on = runs.get("n100"), runs.get("write-sync-off"), runs.get("first-call"), runs.get("write-sync-on")

    if n1000:
        first_list = n1000.get("list_first") or {}
        out.append(
            f"1. (kiro-cli v3, Crew's `initialize`) session-less `list`: {call(n1000.get('list_first'))}, "
            f"total {total(n1000)}{run_error(n1000)}."
        )
        out.append(f"   Control (`optout`): {call((optout or {}).get('list_first')) if optout else 'not run'}.")
        out.append("   Crew's own process, switch off and on: pending; no procedure yet.")
        made = first_list.get("made_up_entries") or []
        out.append(f"2. A made-up entry as returned: {js(made[0]) if made else 'none returned'}.")
        out.append(f"   Entry shape: {js(first_list.get('entry_shape'))}.")
    else:
        out += ["1. not run (`n1000`).", "2. not run (`n1000`)."]
    out.append("3. not in this kit (Kiro CLI export).")

    synced = on or first
    if synced:
        out.append(f"4. `getSyncStatus` with sync on: {js(dig(synced, 'sync_status_first', 'value'))} ({call(synced.get('sync_status_first'))}).")
    else:
        out.append("4. not run (`write-sync-on` or `first-call`).")
    if first:
        out.append(
            f"5. First calls with sync on: initialize {call(first.get('initialize'))}; getSyncStatus "
            f"{call(first.get('sync_status_first'))}; first list {call(first.get('list_first'))}{run_error(first)}."
        )
    else:
        out.append("5. not run (`first-call`).")
    out.append("6. not in this kit (needs Crew's reader).")
    engine = (n1000 or {}).get("engine_info")
    methods = (n1000 or {}).get("engine_memory_methods")
    out.append(
        f"7. kiro-cli: `{cli_version or 'version not given'}`; engine it ran: {js(engine) if engine else 'not stated'}; "
        f"memory methods: {js(methods)}."
    )
    out.append("8. not in this kit (needs Crew's bundle launch).")

    if off:
        out.append(
            f"9. (kiro-cli v3) session-less writes, sync off: {step_counts(off)}; store held {total(off)}; "
            f"sync status {js(dig(off, 'sync_status_first', 'value'))}{run_error(off)}."
        )
        out.append(f"   Write methods this run sent: {js(off.get('write_methods_sent'))}.")
        out.append(f"10. Write refusals (sync off, store held {total(off)}):")
        for name, ans in sorted((dig(off, "write_pass", "refusals") or {}).items()):
            out.append(f"    - `{name}`: {call(ans) if ans.get('outcome') != 'ok' else 'accepted (not refused)'}")
    else:
        out += ["9. not run (`write-sync-off`).", "10. not run (`write-sync-off`)."]
    if full:
        trips = dig(full, "write_pass", "round_trips") or []
        create = trips[0].get("create") if trips else None
        answer = call(create) if create else ("create was accepted" if trips else "no create sent")
        out.append(f"10. `storeFull`: store held {total(full)}; {answer}{run_error(full)}.")
    else:
        out.append("10. `storeFull`: not run (`store-full`).")

    if off and on:
        for step in STEPS:
            out.append(
                f"11. `{step}` sync off: {timing(off.get('write_pass') or {}, step + '_ms')} [ok {ok_count(off, step)}]; "
                f"sync on: {timing(on.get('write_pass') or {}, step + '_ms')} [ok {ok_count(on, step)}]. Timings include refused calls."
            )
        out.append(
            f"    Store held {total(off)} (off) and {total(on)} (on); sync status during the on pass: "
            f"{js(dig(on, 'sync_status_first', 'value'))}. Timings also include timeouts. "
            "`cloudUnavailable`: not measured by this kit."
        )
    else:
        out.append("11. not run (`write-sync-off` and `write-sync-on`).")
    out.append("12. not in this kit (needs a second device).")

    for label, run in (("n100", n100), ("n1000", n1000)):
        if run:
            out.append(f"§7 {label}: first page {timing(run, 'list_100')}; all pages {timing(run, 'list_all_pages')}{pages_failed(run)}; get {timing(run, 'get')}.")
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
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

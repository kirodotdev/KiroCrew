"""Refresh the Linux backend shard pin file from recent pull-request runs.

``scripts/ci_file_shard_pins.py --every-file`` plans the pin file from artifacts a
person downloaded. This script makes the same plan for
``.github/workflows/shard-pin-refresh.yml``, which runs it every week, and adds
the three rules a refresh nobody watches needs:

Input
    The newest ``RUNS`` green first-attempt ``CI`` runs of same-repository pull
    requests in which all eight Linux backend shards ran the full suite on a
    fleet runner. Only the full suite reads the pin file, and its ``Prewarm
    assertion rewrites`` step runs in no other scope, so that step is the test:
    a frontend-only or leaf-scope run measures a few hundred files, and one
    such run among five moved a plan (5,450 worker-seconds against about
    41,000). Pull-request runs are the runs a person waits for. They measure
    under the sysmon coverage core unless the repository variable
    ``CI_COVERAGE_SYSMON`` is ``off``, and a file's weight depends on the core,
    so the report names it.
Hold-out
    The newest ``HELD_OUT`` runs are held out. The new pins are planned from the
    others, every file with a weight, as ``--every-file`` plans them. Then the
    checked-in pins and the new ones are replayed on each held-out run: the
    run's own per-file seconds summed on the shard a pin names, an unpinned file
    on its hash shard, and the heaviest shard divided by the mean of the eight.
Bar
    The pin file is rewritten only when the median of that figure is over
    ``BAR`` under the checked-in pins and ``BAR`` or under with the new ones. A
    real run sits about 0.1 above its replay, from runner variation the replay
    does not see, so the bar is judged on the replay. New pins that miss the
    bar are not written, and the script exits 1 so a person looks.

Every call goes through ``gh api`` with the caller's token, and a run makes at
most ``1 + 2 * 100 + 8 * RUNS``: the run list (one page of 100 runs), one job
list for each candidate, an artifact list for each full-suite candidate and
eight downloads for each run read. An artifact download answers a server error
now and then, so a failed call is tried twice more, 20 seconds apart. Each
artifact is read in memory; one run's eight unpack to about 450 MB.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import statistics
import subprocess
import sys
import time
import zipfile
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.ci.coverage_core import SWITCH_VARIABLE, switches  # noqa: E402
from scripts.ci_file_shard_pins import add_seconds, pin_lines, place, weights  # noqa: E402
from scripts.ci_file_shards import hash_shard, read_pins  # noqa: E402

PINS = ROOT / "scripts" / "ci_file_shard_pins.txt"
SHARDS = 8
RUNS = 20
HELD_OUT = 5
BAR = 1.10
RUN_STEP = "Run tests (shard "
FULL_SUITE_STEP = "Prewarm assertion rewrites (shard "

Fetch = Callable[[str], bytes]


def gh_api(
    path: str,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    for attempt in range(3):
        if attempt:
            sleep(20)
        result = run(["gh", "api", path], stdout=subprocess.PIPE)
        if result.returncode == 0:
            return result.stdout
    raise SystemExit(f"gh api {path} failed three times")


def full_suite_on_fleet(jobs: list[dict[str, Any]]) -> bool:
    """True when each of the eight Linux shard jobs ran the full suite on a fleet runner."""
    shards = [job for job in jobs if any(s["name"].startswith(RUN_STEP) for s in job["steps"])]
    return len(shards) == SHARDS and all(
        any(label.startswith("codebuild-") for label in job["labels"])
        and any(
            s["name"].startswith(FULL_SUITE_STEP) and s["conclusion"] == "success"
            for s in job["steps"]
        )
        for job in shards
    )


def run_seconds(fetch: Fetch, repo: str, run_id: int) -> dict[str, float] | None:
    """One run's per-file test seconds from its eight progress artifacts, or None."""
    listing = json.loads(fetch(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"))
    ids = {item["name"]: item["id"] for item in listing["artifacts"] if not item["expired"]}
    names = [f"linux-pytest-progress-{shard}" for shard in range(1, SHARDS + 1)]
    if any(name not in ids for name in names):
        return None
    seconds: defaultdict[str, float] = defaultdict(float)
    for name in names:
        data = fetch(f"repos/{repo}/actions/artifacts/{ids[name]}/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                add_seconds(archive.read(member).decode("utf-8").splitlines(), seconds)
    return seconds


def select(fetch: Fetch, repo: str) -> list[tuple[int, dict[str, float]]]:
    """The newest ``RUNS`` qualifying runs, newest first, with their per-file seconds."""
    path = f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&status=success"
    chosen: list[tuple[int, dict[str, float]]] = []
    for run in json.loads(fetch(path + "&per_page=100"))["workflow_runs"]:
        if len(chosen) == RUNS:
            break
        # A deleted fork's run has no head repository.
        same_repo = (run["head_repository"] or {}).get("full_name") == repo
        if not same_repo or run["run_attempt"] != 1:
            continue
        jobs = fetch(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
        if not full_suite_on_fleet(json.loads(jobs)["jobs"]):
            continue
        seconds = run_seconds(fetch, repo, run["id"])
        if seconds is not None:
            chosen.append((run["id"], seconds))
    return chosen


def heaviest_over_mean(seconds: dict[str, float], owners: dict[str, int]) -> float:
    load = [0.0] * SHARDS
    for name, value in seconds.items():
        load[owners.get(name, hash_shard(name, SHARDS)) - 1] += value
    return max(load) / statistics.mean(load)


def main(argv: list[str] | None = None, fetch: Fetch = gh_api) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--report", type=Path, required=True, help="markdown report to write")
    parser.add_argument("--pins", type=Path, default=PINS)
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout the pins are for")
    args = parser.parse_args(argv)
    calls = 0

    def counted(path: str) -> bytes:
        nonlocal calls
        calls += 1
        return fetch(path)

    runs = select(counted, args.repo)
    core = "sysmon" if switches("pull_request", os.environ.get(SWITCH_VARIABLE, "")) else "C tracer"
    lines = [
        "### Linux backend shard pins",
        "",
        f"Input: {len(runs)} green, full-suite, same-repository pull-request runs on the fleet "
        f"runners, newest first (coverage core: {core}, as {SWITCH_VARIABLE} sets it now).",
    ]
    status = 0
    if len(runs) < RUNS:
        lines.append(f"{RUNS} are needed; the pin file is left as it is.")
        status = 1
    else:
        held, fit = runs[:HELD_OUT], runs[HELD_OUT:]
        planned = weights([seconds for _, seconds in fit]).items()
        weight = {name: value for name, value in planned if (args.root / name).is_file()}
        owners = place(weight, SHARDS, sum(value > 0 for value in weight.values()))
        checked_in = read_pins(args.pins, SHARDS)
        rows = [
            (run_id, heaviest_over_mean(s, checked_in), heaviest_over_mean(s, owners))
            for run_id, s in held
        ]
        before = statistics.median(row[1] for row in rows)
        after = statistics.median(row[2] for row in rows)
        lines += [
            f"New pins are planned from the {len(fit)} older runs ("
            + ", ".join(str(run_id) for run_id, _ in fit)
            + f") and replayed, as the checked-in pins are, on the {len(held)} newest. Each"
            " figure is the heaviest shard's test seconds over the mean of the eight.",
            "",
            "| Held-out run | Checked-in pins | New pins |",
            "|---|---|---|",
            *(f"| {run_id} | {old:.3f} | {new:.3f} |" for run_id, old, new in rows),
            f"| **Median** | **{before:.3f}** | **{after:.3f}** |",
            "",
        ]
        if before <= BAR:
            lines.append(f"The checked-in pins are within the bar ({BAR:.2f}): no refresh.")
        elif after > BAR:
            lines.append(f"Neither pin file is within the bar ({BAR:.2f}): no refresh.")
            status = 1
        else:
            text = "\n".join(pin_lines(owners, len(fit), SHARDS)) + "\n"
            args.pins.write_text(text, encoding="utf-8")
            lines.append(
                f"The checked-in pins are over the bar ({BAR:.2f}) and the new pins are within"
                f" it: the pin file is rewritten, {len(owners)} files pinned."
            )
    lines.append(f"GitHub API calls: {calls}.")
    report = "\n".join(lines) + "\n"
    args.report.write_text(report, encoding="utf-8")
    print(report, end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())

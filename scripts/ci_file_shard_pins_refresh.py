"""Refresh a backend shard pin file and its weights file from recent pull-request runs.

``scripts/ci_file_shard_pins.py`` plans a platform's pin and weights files from
artifacts a person downloaded. This script makes the same plan for
``.github/workflows/shard-pin-refresh.yml``, which runs it every week for Linux
and for Windows (``--platform``), and adds the three rules a refresh nobody
watches needs:

Input
    The newest ``RUNS`` green first-attempt ``CI`` runs of same-repository pull
    requests in which every one of the platform's backend shards ran the full
    suite on a fleet runner. The shard count is the one the platform's
    checked-in pin file names in its ``# shards: N`` header, so each platform
    keeps its own. Only the full suite reads the pin file, and its
    ``Prewarm assertion rewrites`` step runs in no other scope, so that step is
    the test: a frontend-only or leaf-scope run measures a few hundred files,
    and one such run among five moved a plan (5,450 worker-seconds against
    about 41,000). Pull-request runs are the runs a person waits for. On Linux
    they measure under the sysmon coverage core unless the repository variable
    ``CI_COVERAGE_SYSMON`` is ``off``, and a file's weight depends on the core,
    so the report names it; the Windows shards run without coverage.
Hold-out
    The newest ``HELD_OUT`` runs are held out. The new pins are planned from the
    others as ``scripts/ci_file_shard_pins.py`` plans the checked-in ones: every
    file with a weight on Linux (``--every-file``), the ``WINDOWS_PINS``
    heaviest on Windows, whose leaf scope in ``ci.yml`` reads the pin file as
    its list of heavy files. Then the checked-in pins and the new ones are
    replayed on each held-out run: the run's own per-file seconds summed on the
    shard a pin names, an unpinned file on its hash shard, and the heaviest
    shard divided by the mean of all shards.
Bar
    The pin file and the weights file are rewritten only when the median of
    that figure is over ``BAR`` under the checked-in pins and ``BAR`` or under
    with the new ones. A real run sits about 0.1 above its replay, from runner
    variation the replay does not see, so the bar is judged on the replay.
    ``BAR`` is 1.04: on run 49237465009 (2026-12-14) the checked-in pins replayed
    at 1.078 on Linux and 1.083 on Windows, and new pins at 1.021 and 1.024. New
    pins that miss the bar are not written, and the script exits 1 so a person
    looks. The weights file holds the measured seconds of the same plan, which
    ``scripts/ci_file_shards.py`` spreads a ``--file-shard-targets`` list by.

Every call goes through ``gh api`` with the caller's token, and a run for one
platform makes at most ``1 + 2 * 100 + shards * RUNS``: the run list (one page of
100 runs), one job list for each candidate, an artifact list for each full-suite
candidate and one download per shard for each run read. An artifact download
answers a server error now and then, so a failed call is tried twice more, 20
seconds apart. Each artifact is read in memory; one Linux run's eight unpack to
about 450 MB.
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
# Only when it is missing: a test process has the root behind ``test/`` already.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ci.coverage_core import SWITCH_VARIABLE, switches  # noqa: E402
from scripts.ci_file_shard_pins import (  # noqa: E402
    DEFAULT_OUT,
    DEFAULT_PINS,
    add_seconds,
    pin_lines,
    place,
    weight_lines,
    weights,
)
from scripts.ci_file_shards import DEFAULT_WEIGHTS, hash_shard, read_pins  # noqa: E402

RUNS = 20
HELD_OUT = 5
BAR = 1.04
# The step names a platform's shard job runs: the tests, and the full-suite-only step.
STEPS = {
    "linux": ("Run tests (shard ", "Prewarm assertion rewrites (shard "),
    "windows": ("Run tests (Windows shard ", "Prewarm assertion rewrites (Windows shard "),
}
# Pinning every file would send each Windows leaf diff of five or more files to
# the full suite (WINDOWS_LEAF_MAX_PINNED in ci.yml).
WINDOWS_PINS = DEFAULT_PINS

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


def pinned_shards(path: Path) -> int:
    """The shard count a pin file's ``# shards: N`` header names; ``read_pins`` checks the rest."""
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.removeprefix("#").partition(":")
        if line.startswith("#") and key.strip() == "shards":
            return int(value)
    raise SystemExit(f"{path} has no '# shards: N' line")


def full_suite_on_fleet(jobs: list[dict[str, Any]], platform: str, count: int) -> bool:
    """True when the platform's ``count`` shard jobs all ran the full suite on a fleet runner."""
    run_step, full_suite_step = STEPS[platform]
    shards = [job for job in jobs if any(s["name"].startswith(run_step) for s in job["steps"])]
    return len(shards) == count and all(
        any(label.startswith("codebuild-") for label in job["labels"])
        and any(
            s["name"].startswith(full_suite_step) and s["conclusion"] == "success"
            for s in job["steps"]
        )
        for job in shards
    )


def run_seconds(
    fetch: Fetch, repo: str, run_id: int, platform: str, shards: int
) -> dict[str, float] | None:
    """One run's per-file test seconds from its per-shard progress artifacts, or None."""
    listing = json.loads(fetch(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"))
    ids = {item["name"]: item["id"] for item in listing["artifacts"] if not item["expired"]}
    names = [f"{platform}-pytest-progress-{shard}" for shard in range(1, shards + 1)]
    if any(name not in ids for name in names):
        return None
    seconds: defaultdict[str, float] = defaultdict(float)
    for name in names:
        data = fetch(f"repos/{repo}/actions/artifacts/{ids[name]}/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                add_seconds(archive.read(member).decode("utf-8").splitlines(), seconds)
    return seconds


def select(
    fetch: Fetch, repo: str, platform: str, shards: int
) -> list[tuple[int, dict[str, float]]]:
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
        if not full_suite_on_fleet(json.loads(jobs)["jobs"], platform, shards):
            continue
        seconds = run_seconds(fetch, repo, run["id"], platform, shards)
        if seconds is not None:
            chosen.append((run["id"], seconds))
    return chosen


def heaviest_over_mean(seconds: dict[str, float], owners: dict[str, int], shards: int) -> float:
    load = [0.0] * shards
    for name, value in seconds.items():
        load[owners.get(name, hash_shard(name, shards)) - 1] += value
    return max(load) / statistics.mean(load)


def main(argv: list[str] | None = None, fetch: Fetch = gh_api) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--report", type=Path, required=True, help="markdown report to write")
    parser.add_argument("--platform", choices=sorted(STEPS), default="linux")
    parser.add_argument("--pins", type=Path, help="default: the platform's pin file")
    parser.add_argument("--weights", type=Path, help="default: the platform's weights file")
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout the pins are for")
    args = parser.parse_args(argv)
    pins = args.pins or DEFAULT_OUT[args.platform]
    weights_file = args.weights or DEFAULT_WEIGHTS[args.platform]
    calls = 0

    def counted(path: str) -> bytes:
        nonlocal calls
        calls += 1
        return fetch(path)

    shards = pinned_shards(pins)
    runs = select(counted, args.repo, args.platform, shards)
    if args.platform == "linux":
        sysmon = switches("pull_request", os.environ.get(SWITCH_VARIABLE, ""))
        core = "sysmon" if sysmon else "C tracer"
        measured = f"coverage core: {core}, as {SWITCH_VARIABLE} sets it now"
    else:
        measured = "measured without coverage"
    lines = [
        f"### {args.platform.capitalize()} backend shard pins",
        "",
        f"Input: {len(runs)} green, full-suite, same-repository pull-request runs on the fleet "
        f"runners, newest first ({measured}).",
    ]
    status = 0
    if len(runs) < RUNS:
        lines.append(f"{RUNS} are needed; the pin file is left as it is.")
        status = 1
    else:
        held, fit = runs[:HELD_OUT], runs[HELD_OUT:]
        planned = weights([seconds for _, seconds in fit]).items()
        weight = {name: value for name, value in planned if (args.root / name).is_file()}
        if args.platform == "linux":
            count = sum(value > 0 for value in weight.values())
        else:
            count = WINDOWS_PINS
        owners = place(weight, shards, count)
        checked_in = read_pins(pins, shards)
        rows = [
            (
                run_id,
                heaviest_over_mean(s, checked_in, shards),
                heaviest_over_mean(s, owners, shards),
            )
            for run_id, s in held
        ]
        before = statistics.median(row[1] for row in rows)
        after = statistics.median(row[2] for row in rows)
        lines += [
            f"New pins are planned from the {len(fit)} older runs ("
            + ", ".join(str(run_id) for run_id, _ in fit)
            + f") and replayed, as the checked-in pins are, on the {len(held)} newest. Each"
            f" figure is the heaviest shard's test seconds over the mean of the {shards}.",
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
            text = "\n".join(pin_lines(owners, len(fit), shards)) + "\n"
            pins.write_text(text, encoding="utf-8")
            text = "\n".join(weight_lines(weight, len(fit))) + "\n"
            weights_file.write_text(text, encoding="utf-8")
            lines.append(
                f"The checked-in pins are over the bar ({BAR:.2f}) and the new pins are within"
                f" it: the pin and weights files are rewritten, {len(owners)} files pinned."
            )
    lines.append(f"GitHub API calls: {calls}.")
    report = "\n".join(lines) + "\n"
    args.report.write_text(report, encoding="utf-8")
    print(report, end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())

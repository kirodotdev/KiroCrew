#!/usr/bin/env python3
"""Re-run a fork review lane whose run ended without posting its result.

A fork pull request's Stage-2 lanes run on ``workflow_run`` from the default
branch when Fast Gate completes. Each lane posts one check-run on the head,
bound to the pull request and to that Fast Gate run by its ``external_id``
(``<lane>-pr-<PR>-<fast gate run>-<attempt>``). PR Readiness counts a lane whose
newest row of that id is not completed as ``(not started)``.

A lane run can end without posting that row: its job hangs on a GitHub read
until the job timeout, or its checkout fails and the publish call hangs. The run
is then complete, the row never comes, and PR Readiness waits on the lane until
someone re-runs it. A fork's author cannot re-run a workflow on the base
repository, and a recompute of PR Readiness re-derives the same pending, so
nothing clears it.

This script is that re-run, driven by ``pr-readiness-sweep.yml`` for a pending
verdict that PR Readiness stamped ``[fork-lane-unbound]``. For each lane whose
newest row for the pull request's current Fast Gate run is not completed, it finds the
lane's run for that exact Fast Gate run and attempt by its run name, which every
fork lane sets at run creation (``<workflow name> [fast-gate <run id>-<attempt>]``),
so the run is found even when no step of it ran. It re-runs that run's failed jobs
only when the run is complete and failed, until it has had
``MAX_RERUN_ATTEMPTS`` attempts (two re-runs). A run still in flight, a lane that posted its row
(any verdict, BLOCK included), a superseded Fast Gate run and a same-repository
pull request are left alone. Once the re-run posts the row, the sweep's evidence
test re-fires PR Readiness as for any completed check.

Nothing here is fatal to the sweep: every failure is reported and the next sweep
tries again.
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _load_sibling():
    path = Path(__file__).resolve().parent / "republish_withheld_verdict.py"
    spec = importlib.util.spec_from_file_location("republish_withheld_verdict", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_rw = _load_sibling()

# Check-run name -> (fork workflow file, external_id prefix). The prefixes are
# the ones PR Readiness binds each fork lane row by;
# test_rerun_stranded_fork_lanes.py pins this table against pr-readiness.yml.
LANES = {
    "Internal Content Scan": ("fork-internal-content-scan.yml", "internal-content-scan-pr-"),
    "Opus 5.5 Review": ("fork-opus-review.yml", "opus-pr-"),
    "GPT 6.1 Review": ("fork-gpt-review.yml", "gpt-pr-"),
    "Design Review": ("fork-design-review.yml", "design-pr-"),
    "UX Review": ("fork-ux-review.yml", "ux-pr-"),
    "First Principles Review": ("fork-first-principles-review.yml", "first-principles-pr-"),
    "Security Scope Review": ("fork-security-scope-review.yml", "scope-pr-"),
}

RUN_CREATED_WINDOW = timedelta(minutes=30)  # lane runs start seconds after Fast Gate ends

# Run conclusions that leave failed jobs to re-run (a startup failure has no jobs).
RERUNNABLE = {"failure", "cancelled", "timed_out"}


def _completed_ids(repo: str, head: str) -> set[str] | None:
    """The ``external_id``s on ``head`` whose newest check-run (by id) is completed."""
    pages = _rw._gh_json(
        [
            "api",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            f"repos/{repo}/commits/{head}/check-runs?per_page=100&filter=all",
        ]
    )
    if not isinstance(pages, list):
        return None
    rows = [row for page in pages for row in (page.get("check_runs") or [])]
    # The newest row per external_id, as PR Readiness selects it (max_by(.id)).
    newest = {r.get("external_id") or "": r for r in sorted(rows, key=lambda r: r.get("id") or 0)}
    return {x for x, row in newest.items() if row.get("status") == "completed"}


def _lane_runs(repo: str, workflow: str, trigger: dict) -> list[dict] | None:
    """The lane workflow's runs created around the Fast Gate run's completion, or
    ``None`` when they cannot be read."""
    done = datetime.strptime(trigger["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    lo = (done - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hi = (done + RUN_CREATED_WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")
    pages = _rw._gh_json(
        [
            "api",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            f"repos/{repo}/actions/workflows/{workflow}/runs"
            f"?event=workflow_run&created={lo}..{hi}&per_page=100",
        ]
    )
    if not isinstance(pages, list):
        return None
    return [r for page in pages for r in (page.get("workflow_runs") or []) if isinstance(r, dict)]


def _rerun_failed(repo: str, run_id: int) -> bool:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                "gh",
                "api",
                "--method",
                "POST",
                f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs",
            ],
            capture_output=True,
            text=True,
            timeout=_rw.SUBPROCESS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def rerun_stranded(repo: str, pr: str, head: str) -> int:
    """Re-run every fork lane run that ended without its row for ``head``.
    Returns the number of runs re-run."""
    meta = _rw._resolve_pr_meta(repo, pr)
    if meta is None:
        print(f"PR #{pr}: could not read the pull request; the next sweep retries.")
        return 0
    is_fork, head_repo, head_ref = meta
    if not is_fork:
        return 0
    trigger = _rw._fork_trigger_run(repo, head, head_repo, head_ref)
    if trigger is None or trigger.get("conclusion") != "success":
        return 0
    attempt = trigger.get("run_attempt") if isinstance(trigger.get("run_attempt"), int) else 1
    bound = f"{pr}-{trigger['id']}-{attempt}"
    done = _completed_ids(repo, head)
    if done is None:
        print(f"PR #{pr}: could not read the check-runs on {head}; the next sweep retries.")
        return 0
    tag = f"[fast-gate {trigger['id']}-{attempt}]"
    rerun = 0
    for name, (workflow, prefix) in LANES.items():
        if prefix + bound in done:
            continue
        runs = _lane_runs(repo, workflow, trigger)
        if runs is None:
            print(f"PR #{pr}: could not list the {workflow} runs; the next sweep retries.")
            continue
        # The lane's run for this Fast Gate run and attempt: its run name ends
        # with the tag. The Actions API returns the run name in BOTH `name` and
        # `display_title`, so the workflow name cannot be read back from `name`;
        # the listing is already this one workflow's runs.
        named = [r for r in runs if (r.get("display_title") or "").endswith(f" {tag}")]
        run = max(named, key=lambda r: r.get("id") or 0) if named else None
        if run is None:
            print(
                f"PR #{pr}: {name} has no result for {head}, and no {workflow} run named "
                f"{tag} was found; nothing to re-run."
            )
            continue
        if run.get("status") != "completed":
            continue
        if run.get("conclusion") not in RERUNNABLE:
            # A run that finished without failing has no failed job to re-run.
            print(
                f"PR #{pr}: {name} ({workflow} run {run['id']}) ended "
                f"{run.get('conclusion')} without its result for {head}; re-run it from "
                f"the Actions tab."
            )
            continue
        run_attempt = run.get("run_attempt") if isinstance(run.get("run_attempt"), int) else 1
        if run_attempt >= _rw.MAX_RERUN_ATTEMPTS:
            print(
                f"PR #{pr}: {name} ({workflow} run {run['id']}) ended without its result for "
                f"{head} after {run_attempt} attempts; not re-running it. Re-run it from the "
                f"Actions tab."
            )
            continue
        if _rerun_failed(repo, run["id"]):
            rerun += 1
            print(
                f"PR #{pr}: re-running the failed jobs of {name} ({workflow} run {run['id']}), "
                f"which ended {run.get('conclusion')} without its result for {head}."
            )
        else:
            print(
                f"PR #{pr}: could not re-run {name} ({workflow} run {run['id']}); "
                f"the next sweep retries."
            )
    return rerun


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", required=True, help="pull request number")
    parser.add_argument("--head", required=True, help="current head SHA")
    args = parser.parse_args(argv)
    rerun_stranded(args.repo, args.pr, args.head)
    return 0  # failures are reported and retried next tick


if __name__ == "__main__":
    raise SystemExit(main())

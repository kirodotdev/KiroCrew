"""Policy pins for .github/workflows/pr-readiness-sweep.yml's concurrency block,
job timeout and the step that starts the next sweep.

Lives in its own module so it runs on EVERY matrix leg: the behavioural tests in
test_pr_readiness_sweep.py carry a module-level skipif for the POSIX toolchain
(bash, jq, GNU date) they execute the sweep script with, and a pure YAML
assertion parked there would be silently skipped -- not failed -- on Windows or
on any runner image missing jq, letting the ratchet vanish for
reasons unrelated to the invariant it guards.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "pr-readiness-sweep.yml"

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="requires the workflow file")


def test_concurrency_never_cancels_the_incumbent_run() -> None:
    """The sweep is the backstop that unfreezes a stale required readiness
    status, so it must survive runner saturation. A queued run already holds
    the concurrency slot; with ``cancel-in-progress: true`` the next scheduled
    tick cancels it, and once queue latency exceeds the cron interval every run
    is killed by its own successor before executing a step -- the workflow can
    never run again exactly when it is most needed. The fixed group
    alone collapses overlap (GitHub keeps at most one pending run per group);
    the incumbent must never be a cancellation target."""
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert doc["concurrency"]["group"] == "pr-readiness-sweep"
    assert doc["concurrency"]["cancel-in-progress"] is False


def test_job_timeout_outlasts_a_measured_sweep() -> None:
    """Recomputes are dispatched only after the GraphQL scan and the per-PR
    pass, so a run the job timeout cuts off before then dispatches none. At
    about 750 open pull requests the scan takes up to 12 minutes and the pass
    up to 5, and a full MAX_DISPATCH drain about 6-7 more, so a cap at 15
    ends runs before their first dispatch. The cap must clear that sum with
    headroom for the open set to grow."""
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert doc["jobs"]["sweep"]["timeout-minutes"] >= 30


def test_a_sweep_that_succeeds_starts_the_next_one() -> None:
    """GitHub starts the ``*/5`` schedule only about every 11 minutes and a
    sweep runs about 6, so without a chain a finished lane waits mostly for
    the next start. A sweep that succeeds dispatches its successor as its last
    step before the call-count report: only after a successful run (no
    ``always()``, so a failing sweep cannot restart itself in a loop), only when
    the scan read at least one pull request (an empty scan still succeeds, in a
    minute or two), only on the upstream repository's main, and with
    GITHUB_TOKEN, whose ``workflow_dispatch`` starts a run. The schedule stays
    as the backstop."""
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["sweep"]["steps"]
    names = [step.get("name") for step in steps]
    assert names[-2:] == ["Start the next sweep", "Report GitHub API call counts"]
    start = steps[-2]
    assert start["if"] == (
        "github.repository == 'kirodotdev/KiroCrew' && github.ref == 'refs/heads/main' && "
        "steps.refire.outputs.scanned > 0"
    )
    (refire,) = [step for step in steps if step.get("id") == "refire"]
    assert refire["name"] == "Re-fire readiness for stale pull requests"
    assert start["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert "gh workflow run pr-readiness-sweep.yml " in start["run"]
    # PyYAML reads a bare ``on:`` key as the boolean True.
    triggers = doc.get("on") or doc[True]
    assert triggers.get("schedule")
    assert "workflow_dispatch" in triggers

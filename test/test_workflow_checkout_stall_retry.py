"""Ratchet: a stalled checkout fetch aborts, and a lazy checkout is retried.

A stalled HTTP fetch sends no error, so actions/checkout's own fetch retry never
fires and the step hangs until the job times out. Every workflow that checks
out sets ``GIT_HTTP_LOW_SPEED_LIMIT``/``GIT_HTTP_LOW_SPEED_TIME`` at the top
level so git aborts such a transfer and checkout retries it. Its checkout phase
is not retried, and a blobless or sparse clone fetches blobs there, so each such
step carries a retry twin (see ``_checkout_retry``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from _checkout_retry import check_twin, is_lazy_checkout, is_retry

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))

#: (workflow file, job id) whose lazy checkout carries no retry. Each says why.
NO_RETRY: frozenset[tuple[str, str]] = frozenset(
    {
        # Fails open by design: a failed checkout releases the heavy jobs, and a
        # retry would push its step budgets past the job's own timeout.
        ("ci.yml", "lint-gate"),
        # Fails fast by design: a step before the scope is resolved must not
        # soft-fail, or the job reaches later steps with no scope.
        ("fork-security-scope-review.yml", "generate"),
    }
)


def _checks_out(text: str) -> bool:
    return "uses: actions/checkout@" in text


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_a_workflow_that_checks_out_aborts_a_stalled_transfer(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if not _checks_out(text):
        pytest.skip("no checkout")
    env = yaml.safe_load(text).get("env") or {}
    assert env.get("GIT_HTTP_LOW_SPEED_LIMIT") == "1000", path.name
    assert env.get("GIT_HTTP_LOW_SPEED_TIME") == "120", path.name


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_lazy_checkout_is_followed_by_its_retry(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for job_id, job in (doc.get("jobs") or {}).items():
        steps = (job or {}).get("steps") or []
        for index, step in enumerate(steps):
            where = f"{path.name}:{job_id} step {index}"
            if is_retry(step):
                assert index and is_lazy_checkout(steps[index - 1]), where
            elif is_lazy_checkout(step) and (path.name, job_id) in NO_RETRY:
                assert index + 1 == len(steps) or not is_retry(steps[index + 1]), where
            elif is_lazy_checkout(step):
                assert index + 1 < len(steps) and is_retry(steps[index + 1]), where
                check_twin(step, steps[index + 1])

"""A create that omits ``timeout_secs`` is held to the default wake budget.

``validate_create_timeouts`` documents that on a command or script job
``timeout_secs`` must cover the subprocess ``timeout`` plus the cleanup
allowance, and that ``0`` means the default for both. An update already holds
the default budget to that rule; a create skipped it whenever ``timeout_secs``
was omitted, so a script job with ``timeout=3600`` was stored with the default
1800 s wake budget and every run that needs more than the run deadline (2760 s with every
allowance) was ended as a timed-out failure, though its own bound allowed 3600 s.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.cron import _JOB_TIMEOUT_SECS, CronService
from kiro_crew.cron_service.execution import (
    _SUBPROC_CLEANUP_ALLOWANCE_SECS,
    effective_wake_budget,
)

_SCRIPT = "~/.kiro/crew/crons/x.py:f"


@pytest.mark.parametrize(
    "kind",
    [{"script": _SCRIPT}, {"command": "true"}],
    ids=["script", "command"],
)
def test_a_create_without_timeout_secs_is_held_to_the_default_wake_budget(
    tmp_path: Path, kind: dict[str, str]
) -> None:
    svc = CronService(base_dir=tmp_path)
    svc._load()
    # The MCP schema's own ceiling for ``timeout`` (0..3600). Even with the
    # pool-queue, gate and vet allowances added, the run's deadline
    # (1800 + 900 + 30 + 30 = 2760 s) ends before this script's bound.
    sub_timeout = 3600
    assert sub_timeout + _SUBPROC_CLEANUP_ALLOWANCE_SECS > _JOB_TIMEOUT_SECS

    # The update path refuses this pair: the default budget cannot cover it.
    other = svc.add_job(name="u", message="m", every_secs=3600, **kind)
    with pytest.raises(ValueError, match="wake budget"):
        svc.update_job(other.id, timeout=sub_timeout)  # flake-ok: a job field, not a wait

    # The create path must refuse the same pair rather than store a job whose
    # every run the wake deadline ends before the script's own timeout.
    created = None
    try:
        created = svc.add_job(
            name="t",
            message="m",
            every_secs=3600,
            timeout=sub_timeout,  # flake-ok: a job field, not a wait
            **kind,
        )
    except ValueError as exc:
        assert "wake budget" in str(exc)
    if created is not None:
        from kiro_crew import cron as seams

        deadline = (
            effective_wake_budget(created)
            + seams._pool_queue_allowance(created)
            + seams._gate_budget_allowance(created)
            + seams._vet_allowance(created)
        )
        pytest.fail(
            f"create stored timeout={created.timeout} with a wake budget of "
            f"{effective_wake_budget(created)}s: the run deadline with every allowance "
            f"is {deadline}s, so a run is ended before its own {created.timeout}s "
            "subprocess bound; the update path refuses this pair"
        )
    assert [j.id for j in svc.list_jobs()] == [other.id]


def test_a_create_whose_timeout_fits_the_default_budget_still_saves(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    svc._load()
    fits = _JOB_TIMEOUT_SECS - _SUBPROC_CLEANUP_ALLOWANCE_SECS
    job = svc.add_job(
        name="t",
        message="m",
        every_secs=3600,
        script=_SCRIPT,
        timeout=fits,  # flake-ok: a job field, not a wait
    )
    assert job.timeout_secs == _JOB_TIMEOUT_SECS

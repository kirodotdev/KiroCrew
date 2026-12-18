"""The gateway hands a page refresh job's digest to the script launcher.

``cron_exec._cron_run_script`` passes ``page_refresh.expected_digest(job)`` as
``expected_sha256``, so the launcher runs only the bytes the job's file name hashes
(``cron_script_verified``). Any other script job is launched as before.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from slack_gateway_cron_exec_coverage_helpers import _cron_cb, _job, _make_orchestrator

from kiro_crew.dashboard import page_refresh
from kiro_crew.slack import gateway as gw

_DIGEST = "ab" * 32


async def _launch(job: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def _runner(*_args: Any, **kwargs: Any) -> dict[str, str]:
        seen.append(kwargs)
        return {"status": "ok"}

    async with _cron_cb(_make_orchestrator()) as cb:
        with patch.object(gw, "run_script_sandboxed", _runner):
            await cb(job)
    return seen


@pytest.mark.asyncio
async def test_a_refresh_job_is_launched_with_its_digest() -> None:
    job = _job(
        script=f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh",
        managed_by=page_refresh.managed_key("ada", "ci"),
    )
    assert await _launch(job) == [{"expected_sha256": _DIGEST}]


@pytest.mark.asyncio
async def test_another_script_job_is_launched_as_before() -> None:
    assert await _launch(_job(script="probes.py:check")) == [{}]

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


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["crew_dashboard", "crew_log"])
async def test_a_refresh_skipped_while_a_switch_is_off_never_pauses_the_job(
    monkeypatch, switch: str
) -> None:
    """With the Crew Dashboard or the crew log off, a refresh has nowhere to record:
    each due run is skipped before launch, never counted, and the job stays on."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.members import crew_panel_enabled  # noqa: F401 - patched by name

    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    monkeypatch.setattr(
        page_refresh,
        "applied_refresh",
        lambda _slug: (3, [{"type": "ci", "every_min": 10, "script": "x"}]),
    )
    monkeypatch.setattr(page_refresh, "script_spec", lambda _slug, _src: script)
    monkeypatch.setattr(page_refresh, "tamper_reason", lambda _job: None)
    on = {"crew_dashboard": True, "crew_log": True}
    monkeypatch.setattr("kiro_crew.members.crew_panel_enabled", lambda: on["crew_dashboard"])
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: on["crew_log"])
    launched: list[str] = []

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        launched.append(job.id)
        if not all(on.values()):  # what the record door answers with a switch off
            return {"status": "error", "error": "crew_log_append() failed: switched off"}
        return {"status": "ok"}

    on[switch] = False
    async with _cron_cb(
        _make_orchestrator(), gate_reason=lambda j: page_refresh.run_refusal(j) or ""
    ) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            for _ in range(7):  # past the default auto-pause threshold of 5
                await cb(job)
            assert launched == [] and job.enabled is True and job.consecutive_failures == 0
            on[switch] = True
            await cb(job)
    assert launched == [job.id] and job.last_status == "ok" and job.enabled is True


@pytest.mark.asyncio
@pytest.mark.parametrize("outage", ["unrecorded", "switched_off_mid_run"])
async def test_a_refresh_whose_record_could_not_land_is_not_counted(monkeypatch, outage) -> None:
    """A write the door refused for a recording outage (no crew-log unit yet, the Bot's
    identity unresolvable, an append failing), or a switch turned off during the run,
    settles as a skip: seven such runs leave the job on with no failure counted."""
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    off = {"now": ""}
    monkeypatch.setattr(page_refresh, "recording_off", lambda: off["now"])

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        if outage == "unrecorded":
            page_refresh.note_unrecorded(f"cron:{job.id}")  # what the door does
        else:
            off["now"] = "the crew log"  # switched off after the pre-launch check
        return {"status": "error", "error": "crew_log_append() failed: not recorded"}

    async with _cron_cb(_make_orchestrator()) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            for _ in range(7):
                off["now"] = ""
                await cb(job)
    assert job.enabled is True and job.consecutive_failures == 0
    assert job.last_error.startswith("Skipped:")


@pytest.mark.asyncio
async def test_a_refresh_scripts_own_error_still_counts(monkeypatch) -> None:
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {"status": "error", "error": "ZeroDivisionError: division by zero"}

    async with _cron_cb(_make_orchestrator()) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            await cb(job)
    assert job.consecutive_failures == 1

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


_REFUSED = "RuntimeError: crew_log_append() failed ({code}): the door said no"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "crew_log_off",
        "crew_panel_disabled",
        "crew_log_unavailable",
        "member_identity_unavailable",
        "append_failed",
    ],
)
async def test_a_refresh_that_ended_on_a_recording_refusal_is_not_counted(
    monkeypatch, code
) -> None:
    """A run that ended on the record door's refusal for the recording side (a switch
    turned off mid-run, no crew-log unit yet, the Bot's identity unresolvable, an append
    failing) settles as a skip: seven of them leave the job on with no failure."""
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {"status": "error", "error": _REFUSED.format(code=code)}

    async with _cron_cb(_make_orchestrator()) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            for _ in range(7):
                await cb(job)
    assert job.enabled is True and job.consecutive_failures == 0
    # A skipped run: its own row says why, and the previous outcome stands.
    assert job.run_skipped is True
    assert job.last_result.startswith("Skipped:") and code in job.last_result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("managed_by", "error"),
    [
        # A refresh that caught the refusal and then failed some other way.
        ("page", "ZeroDivisionError: division by zero"),
        # A refusal for the record's content is the script's doing.
        ("page", "RuntimeError: crew_log_append() failed (record_too_large): too big"),
        # An ordinary script cron keeps its failure for the same refusal.
        ("", "RuntimeError: crew_log_append() failed (crew_log_off): off"),
    ],
    ids=["own-error", "content-refusal", "ordinary-cron"],
)
async def test_any_other_failed_run_still_counts(monkeypatch, managed_by, error) -> None:
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    key = page_refresh.managed_key("ada", "ci") if managed_by else ""
    job = _job(script=script, managed_by=key, enabled=True)

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {"status": "error", "error": error}

    async with _cron_cb(_make_orchestrator()) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            await cb(job)
    assert job.consecutive_failures == 1


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ({"error": "off", "code": "crew_log_off"}, "crew_log_append() failed (crew_log_off): off"),
        ({"error": "no code"}, "crew_log_append() failed: no code"),
        ({"error": "odd", "code": "not an id"}, "crew_log_append() failed: odd"),
    ],
)
def test_crew_log_append_carries_the_doors_code_in_its_error(monkeypatch, reply, message) -> None:
    """What ``unrecorded_reason`` reads: the refusal's code, from the door's own reply."""
    from kiro_crew.cron_script_context import ScriptContext

    ctx = ScriptContext(_job(id="j1"))
    monkeypatch.setattr(ctx, "_post", lambda _path, _body: reply)
    with pytest.raises(RuntimeError) as raised:
        ctx.crew_log_append("ci", {"ok": True})
    assert str(raised.value) == message


@pytest.mark.asyncio
async def test_a_recording_skip_writes_no_failure_record_for_the_page(monkeypatch) -> None:
    """The page's ``failed`` notice is for the script's own failure: a run that ended
    on a recording outage records none, and the run reads as skipped."""
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    recorded: list[str] = []

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        return {"status": "error", "error": _REFUSED.format(code="append_failed")}

    async def failure(_self: Any, failed: Any) -> None:
        recorded.append(failed.id)

    orch = _make_orchestrator()
    monkeypatch.setattr(type(orch), "_record_bound_script_failure", failure, raising=False)
    async with _cron_cb(orch) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            await cb(job)
    assert recorded == [] and job.run_skipped is True

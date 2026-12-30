"""The gateway hands a page refresh job's digest to the script launcher.

``cron_exec._cron_run_script`` passes ``page_refresh.expected_digest(job)`` as
``expected_sha256``, so the launcher runs only the bytes the job's file name hashes
(``cron_script_verified``). Any other script job is launched as before. Every launch
also carries the run's claim reader (``run_cancelled``): None outside a run, and inside
one a reader that follows the run claim's ``cancelled`` flag.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from slack_gateway_cron_exec_coverage_helpers import _cron_cb, _job, _make_orchestrator

from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.dashboard import page_refresh
from kiro_crew.slack import gateway as gw

_DIGEST = "ab" * 32


@pytest.fixture(autouse=True)
def _bots_exist(_floor_monkeypatch):
    """The test home's roster holds none of these tests' Bots."""
    _floor_monkeypatch.setattr(page_refresh, "_no_such_bot", lambda _slug: False)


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
    assert await _launch(job) == [{"expected_sha256": _DIGEST, "run_cancelled": None}]


@pytest.mark.asyncio
async def test_another_script_job_is_launched_as_before() -> None:
    assert await _launch(_job(script="probes.py:check")) == [{"run_cancelled": None}]


@pytest.mark.asyncio
async def test_a_refresh_job_s_launch_carries_its_run_s_claim_reader() -> None:
    """Inside a run (``RUN_CLAIM`` set, as ``_execute`` sets it around the callback) the
    digest call site hands the launcher a reader of that run's claim, not None."""
    job = _job(
        script=f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh",
        managed_by=page_refresh.managed_key("ada", "ci"),
    )
    claim = SimpleNamespace(cancelled=False, stopped=False, withdraw=None)
    previous = RUN_CLAIM.get()
    RUN_CLAIM.set((job.id, claim))
    try:
        seen = await _launch(job)
    finally:
        RUN_CLAIM.set(previous)
    assert seen[0]["expected_sha256"] == _DIGEST
    reader = seen[0]["run_cancelled"]
    assert reader is not None and reader() is False
    claim.cancelled = True
    assert reader() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "managed_by, script",
    [
        ("dashboard-refresh:ada:ci:nightly", "/crons/nightly.py:main"),
        (page_refresh.managed_key("ada", "ci"), "/crons/dashboard-refresh/ada/ci_.py:refresh"),
    ],
    ids=["broken-key", "empty-digest"],
)
async def test_a_refresh_job_with_no_digest_is_never_launched(
    monkeypatch, managed_by, script
) -> None:
    """Under the refresh prefix with no digest to pin: nothing launches, never an
    unpinned run of whatever the file holds, and the owner is not told the script
    changed, since no digest was compared."""
    seen: list[dict[str, Any]] = []
    kinds: list[bool] = []

    async def alert(_self: Any, _job: Any, *_a: Any, changed_script: bool = False, **_k: Any):
        kinds.append(changed_script)
        return True

    def _runner(*_args: Any, **kwargs: Any) -> dict[str, str]:
        seen.append(kwargs)
        return {"status": "ok"}

    job = _job(script=script, managed_by=managed_by)
    orch = _make_orchestrator()
    monkeypatch.setattr(type(orch), "_alert_cron_failure", alert, raising=False)
    async with _cron_cb(orch) as cb:
        with patch.object(gw, "run_script_sandboxed", _runner):
            await cb(job)
    assert seen == []
    assert job.last_status == "error" and "no digest" in job.last_error
    assert kinds == [False]


@pytest.mark.asyncio
async def test_a_launch_refused_by_todays_policy_is_told_in_its_own_words(monkeypatch) -> None:
    """Uncounted, as an integrity refusal, but not a changed script: the bytes matched."""
    kinds: list[bool] = []

    async def alert(_self: Any, _job: Any, *_a: Any, changed_script: bool = False, **_k: Any):
        kinds.append(changed_script)
        return True

    def _runner(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "status": "error",
            "error": "Error: refused by the current policy (x)",
            "integrity_refused": True,
            "policy_refused": True,
        }

    job = _job(
        script=f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh",
        managed_by=page_refresh.managed_key("ada", "ci"),
    )
    orch = _make_orchestrator()
    monkeypatch.setattr(type(orch), "_alert_cron_failure", alert, raising=False)
    async with _cron_cb(orch) as cb:
        with patch.object(gw, "run_script_sandboxed", _runner):
            await cb(job)
    assert "current policy" in job.last_error and job.consecutive_failures == 0
    assert kinds == [False]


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
    monkeypatch.setattr(page_refresh, "script_refusal", lambda _job: None)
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
        "cron_not_member_bound",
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
    assert job.run_skipped is True and job.run_row == "success"  # it ran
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
        # No answer at all (the loopback refused): the recording side is down.
        ({"error": "refused"}, "crew_log_append() failed (gateway_unreachable): refused"),
        # An answer with no code is the door's own, never the recording side's.
        (
            {"error": "no code", "status_code": 400},
            "crew_log_append() failed: no code",
        ),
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


# ── Shared checks ──


def _alerts(monkeypatch, orch: Any) -> list[str]:
    alerted: list[str] = []

    async def alert(_self: Any, failed: Any, *_a: Any, **_k: Any) -> None:
        alerted.append(failed.id)

    monkeypatch.setattr(type(orch), "_alert_cron_failure", alert, raising=False)
    return alerted


def _denied_audits(sel_obj: Any) -> list[Any]:
    return [
        c for c in sel_obj.log_tool_invocation.call_args_list if c.kwargs.get("outcome") == "denied"
    ]


def _skipped_cleanly(job: Any, alerted: list[str], sel_obj: Any) -> None:
    assert job.run_skipped is True and job.enabled is True
    assert job.last_status == "ok"  # the previous outcome stands
    assert job.consecutive_failures == 0
    assert job.last_result.lower().startswith("skipped:")
    assert alerted == [] and _denied_audits(sel_obj) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_launch", "while_waiting"])
async def test_a_switch_off_skips_the_run_at_either_gate(monkeypatch, when: str) -> None:
    """Off when the run comes due, or turned off while it waited for a worker (the
    claim-time re-vet): a skip either way, never a denial, an alert or a failure."""
    from unittest.mock import MagicMock

    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    job.last_status = "ok"
    calls = {"n": 0}

    def gate(_job: Any) -> str:
        calls["n"] += 1
        if when == "while_waiting" and calls["n"] == 1:
            return ""  # on at the fire-time gate
        return page_refresh.RefreshSkip(page_refresh.NOT_RECORDING_SKIP.format(what="the crew log"))

    launched: list[str] = []

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        launched.append(job.id)
        return {"status": "ok"}

    sel_obj = MagicMock()
    orch = _make_orchestrator()
    alerted = _alerts(monkeypatch, orch)
    async with _cron_cb(orch, gate_reason=gate, sel_obj=sel_obj) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            await cb(job)
    assert launched == []
    _skipped_cleanly(job, alerted, sel_obj)


@pytest.mark.asyncio
async def test_a_bot_paused_while_its_refresh_waits_skips_at_claim_time(monkeypatch) -> None:
    """Paused after the gateway's own pause check, before a worker claims the run:
    the claim-time re-vet (``run_refusal``) sees it and the run is skipped."""
    from unittest.mock import MagicMock

    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    job.last_status = "ok"
    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    monkeypatch.setattr(
        page_refresh,
        "applied_refresh",
        lambda _slug: (3, [{"type": "ci", "every_min": 10, "script": "x"}]),
    )
    monkeypatch.setattr(page_refresh, "script_spec", lambda _slug, _src: script)
    monkeypatch.setattr(page_refresh, "script_refusal", lambda _job: None)
    paused = {"now": False}
    monkeypatch.setattr(page_refresh, "_bot_paused_now", lambda _slug: paused["now"])
    calls = {"n": 0}

    def gate(j: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            paused["now"] = True  # paused while the run waited for a worker
        return page_refresh.run_refusal(j) or ""

    launched: list[str] = []
    sel_obj = MagicMock()
    orch = _make_orchestrator()
    alerted = _alerts(monkeypatch, orch)
    async with _cron_cb(orch, gate_reason=gate, sel_obj=sel_obj) as cb:
        with patch.object(
            gw, "run_script_sandboxed", lambda *_a, **_k: launched.append(1) or {"status": "ok"}
        ):
            await cb(job)
    assert launched == []
    _skipped_cleanly(job, alerted, sel_obj)


# ── A job's life at the run's own entry: one row per way a refresh run ends ──

_POLICY = "Error: blocked by policy: scripts are off on this host"

#: ``(id, gate verdict, runner answer, outcome)``. Outcome columns: ``ran`` (the script
#: launched), ``status`` (last_status after; "ok" is the previous outcome kept),
#: ``skipped`` (run_skipped), ``fails`` (consecutive_failures after), ``alert``
#: (``None`` no alert asked; else the ``changed_script`` flag it was asked with),
#: ``denied`` (a denied audit), ``record`` (a failure record written onto the page).
_LIFE: list[tuple[str, Any, Any, dict[str, Any]]] = [
    (
        "recording off",
        page_refresh.RefreshSkip(page_refresh.NOT_RECORDING_SKIP.format(what="the crew log")),
        None,
        dict(ran=False, status="ok", skipped=True, fails=0, alert=None, denied=False, record=False),
    ),
    (
        "bot paused",
        page_refresh.RefreshSkip("skipped: the Bot is paused"),
        None,
        dict(ran=False, status="ok", skipped=True, fails=0, alert=None, denied=False, record=False),
    ),
    (
        "job off",
        page_refresh.OFF_ERROR,
        None,
        dict(
            ran=False,
            status="error",
            skipped=False,
            fails=0,
            alert=False,
            denied=True,
            record=False,
        ),
    ),
    (
        "retired",
        page_refresh.RETIRED_ERROR,
        None,
        dict(
            ran=False,
            status="error",
            skipped=False,
            fails=0,
            alert=False,
            denied=True,
            record=False,
        ),
    ),
    (
        "script changed",
        page_refresh.TAMPERED_ERROR,
        None,
        dict(
            ran=False, status="error", skipped=False, fails=0, alert=True, denied=True, record=False
        ),
    ),
    (
        # Refused on its own reason: a file that is gone is no change, so no alert.
        "script gone",
        page_refresh.MISSING_ERROR,
        None,
        dict(
            ran=False,
            status="error",
            skipped=False,
            fails=0,
            alert=False,
            denied=True,
            record=False,
            gone=True,
        ),
    ),
    (
        "policy",
        _POLICY,
        None,
        dict(
            ran=False,
            status="error",
            skipped=False,
            fails=0,
            alert=False,
            denied=True,
            record=False,
        ),
    ),
    (
        "launcher refuses the digest",
        "",
        {"status": "error", "error": "Error: changed", "integrity_refused": True},
        dict(
            ran=True, status="error", skipped=False, fails=0, alert=True, denied=True, record=False
        ),
    ),
    (
        "launcher finds the file gone",
        "",
        {"status": "error", "error": "Error: changed", "integrity_refused": True, "missing": True},
        dict(
            ran=True,
            status="error",
            skipped=False,
            fails=0,
            alert=False,
            denied=True,
            record=False,
            gone=True,
        ),
    ),
    (
        "recording refused mid-run",
        "",
        {"status": "error", "error": _REFUSED.format(code="crew_log_off")},
        dict(ran=True, status="ok", skipped=True, fails=0, alert=None, denied=False, record=False),
    ),
    (
        "recording unreachable mid-run",
        "",
        {"status": "error", "error": _REFUSED.format(code="gateway_unreachable")},
        dict(ran=True, status="ok", skipped=True, fails=0, alert=None, denied=False, record=False),
    ),
    (
        "script error",
        "",
        {"status": "error", "error": "RuntimeError: upstream 503"},
        dict(
            ran=True, status="error", skipped=False, fails=1, alert=False, denied=False, record=True
        ),
    ),
    (
        "success",
        "",
        {"status": "ok"},
        dict(ran=True, status="ok", skipped=False, fails=0, alert=None, denied=False, record=False),
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gate", "answer", "want"), [r[1:] for r in _LIFE], ids=[r[0] for r in _LIFE]
)
async def test_a_refresh_runs_life_settles_as_its_table_row_says(
    monkeypatch, gate: Any, answer: Any, want: dict[str, Any]
) -> None:
    """Every way a page refresh run ends, settled at ``_cron_run_script``: Schedule's
    status, the skip mark, the failure count, the owner's alert (and whether it is the
    changed-script one), the denied audit and the page's failure record."""
    from unittest.mock import MagicMock

    monkeypatch.setattr(page_refresh, "recording_off", lambda: "")
    # The file's state as the alert reads it: changed (other bytes), or gone.
    want = dict(want)
    gone = want.pop("gone", False)
    monkeypatch.setattr(page_refresh, "script_changed", lambda _job: not gone)
    script = f"/crons/dashboard-refresh/ada/ci_{_DIGEST}.py:refresh"
    job = _job(script=script, managed_by=page_refresh.managed_key("ada", "ci"), enabled=True)
    job.last_status = "ok"
    launched: list[str] = []
    alerts: list[bool] = []
    details: list[str] = []
    records: list[str] = []

    def runner(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        launched.append(job.id)
        return dict(answer or {"status": "ok"})

    async def alert(_self: Any, _job: Any, *_a: Any, **kw: Any) -> None:
        alerts.append(bool(kw.get("changed_script")))
        details.append(str(_a[0]) if _a else "")

    async def failure(_self: Any, failed: Any) -> None:
        records.append(failed.id)

    sel_obj = MagicMock()
    orch = _make_orchestrator()
    monkeypatch.setattr(type(orch), "_alert_cron_failure", alert, raising=False)
    monkeypatch.setattr(type(orch), "_record_bound_script_failure", failure, raising=False)
    async with _cron_cb(orch, gate_reason=gate, sel_obj=sel_obj) as cb:
        with patch.object(gw, "run_script_sandboxed", runner):
            await cb(job)
    got = dict(
        ran=bool(launched),
        status=job.last_status,
        skipped=bool(job.run_skipped),
        fails=job.consecutive_failures,
        alert=alerts[0] if alerts else None,
        denied=bool(_denied_audits(sel_obj)),
        record=bool(records),
    )
    assert got == want
    assert job.enabled is True  # no row turns the job off
    if want["alert"]:
        # One change is one alert, whichever stage caught it: told in the gates' words.
        assert details == [page_refresh.TAMPERED_ERROR]

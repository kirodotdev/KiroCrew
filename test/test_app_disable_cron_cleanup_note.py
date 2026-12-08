"""A clean app disable lists no unfinished step; an unfinished cleanup lists one.

``on_app_disable`` writes ``cron_cleanup`` as prose: ``removed N job(s)`` on
success, ``failed: ...`` when the store could not be changed. The disable
response copies every teardown warning and failure into ``warnings``, which the
Apps page shows as "not every step finished", so only a ``failed:`` value or a
value of no known shape may land there.

``job_cleanup`` is written the same way: ``removed N run record(s)`` on
success, ``partial: ...`` when records remain or workers are still running,
``failed: ...`` when the cleanup raised ``OSError``. Both unfinished shapes reach
``warnings``; the success note does not.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

from kiro_crew.apps import hooks_integration as hi
from kiro_crew.apps import teardown as teardown_mod
from kiro_crew.apps.job_sdk import CleanupResult
from kiro_crew.apps.manager import enable_app
from kiro_crew.cron import CronService


async def _disable_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hooks_result: dict[str, Any]
) -> dict[str, Any]:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    enable_app(APP)

    async def _hooks(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return dict(hooks_result)

    monkeypatch.setattr(teardown_mod, "on_app_disable", _hooks)
    monkeypatch.setattr(teardown_mod, "stop_app_backend", lambda n: None)
    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        resp = await client.post(f"/api/apps/{APP}/disable")
        assert resp.status == 200, await resp.text()
        body: dict[str, Any] = await resp.json()
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hooks_result",
    [
        pytest.param({"cron_cleanup": "removed 1 job(s)"}, id="one-job-removed"),
        pytest.param({"cron_cleanup": "removed 4 job(s)"}, id="four-jobs-removed"),
        pytest.param({}, id="no-jobs"),
        pytest.param(
            {
                "hooks_shutdown": "ok",
                "cron_cleanup": "removed 2 job(s)",
                "job_cleanup": "removed 3 run record(s)",
            },
            id="every-step-succeeded",
        ),
    ],
)
async def test_clean_disable_lists_no_unfinished_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hooks_result: dict[str, Any]
) -> None:
    body = await _disable_with(tmp_path, monkeypatch, hooks_result)
    assert "warnings" not in body, body
    assert body["ok"] is True


@pytest.mark.asyncio
async def test_failed_cron_cleanup_is_still_an_unfinished_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = await _disable_with(
        tmp_path,
        monkeypatch,
        {"cron_cleanup": "failed: cron store busy — jobs may still be enabled"},
    )
    assert body["warnings"] == [
        "cron cleanup incomplete: failed: cron store busy — jobs may still be enabled"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("2 job(s) left enabled", id="unknown-prose"),
        pytest.param("removed 1 job(s) and then gave up", id="success-prefix-with-tail"),
        pytest.param("removed some job(s)", id="no-count"),
        pytest.param("removed 0 job(s)", id="zero-is-never-written"),
        pytest.param("removed 01 job(s)", id="leading-zero"),
        pytest.param("removed \u0661 job(s)", id="non-ascii-digit"),
    ],
)
async def test_unknown_cron_cleanup_value_still_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    body = await _disable_with(tmp_path, monkeypatch, {"cron_cleanup": value})
    assert body["warnings"] == [value]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("partial: removed 2, 1 worker(s) still running", id="workers-still-running"),
        pytest.param("partial: removed 0, 3 run record(s) remain", id="records-remain"),
        pytest.param("failed: run records may remain", id="store-unreadable"),
    ],
)
async def test_unfinished_job_cleanup_is_an_unfinished_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    body = await _disable_with(
        tmp_path, monkeypatch, {"cron_cleanup": "removed 1 job(s)", "job_cleanup": value}
    )
    assert body["warnings"] == [f"job cleanup incomplete: {value}"]
    assert body["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("2 worker(s) still running", id="unknown-prose"),
        pytest.param("removed 0 run record(s)", id="zero-is-never-written"),
        pytest.param("removed 1 run record(s) and then gave up", id="success-prefix-with-tail"),
    ],
)
async def test_unknown_job_cleanup_value_still_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    body = await _disable_with(tmp_path, monkeypatch, {"job_cleanup": value})
    assert body["warnings"] == [value]


async def _job_cleanup_written_for(
    monkeypatch: pytest.MonkeyPatch, cleanup: CleanupResult
) -> dict[str, Any]:
    """The ``job_cleanup`` note the real writer produces for *cleanup*."""

    async def _remove_all() -> CleanupResult:
        return cleanup

    monkeypatch.setattr(hi, "get_sdk", lambda name: SimpleNamespace(remove_all_async=_remove_all))
    monkeypatch.setattr(hi, "sel", lambda: MagicMock())
    written: dict[str, Any] = {}
    await hi._cleanup_app_jobs("demo", written)
    return written


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cleanup", "note", "expected_warnings"),
    [
        pytest.param(CleanupResult(removed=3), "removed 3 run record(s)", None, id="clean"),
        pytest.param(
            CleanupResult(removed=2, failed=1, still_running=1),
            "partial: removed 2, 1 run record(s) remain; 1 worker(s) still running",
            [
                "job cleanup incomplete: partial: removed 2, 1 run record(s) remain; "
                "1 worker(s) still running"
            ],
            id="unfinished",
        ),
    ],
)
async def test_teardown_reads_the_job_writers_own_notes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cleanup: CleanupResult,
    note: str,
    expected_warnings: list[str] | None,
) -> None:
    """The notes the real job cleanup writes are the ones teardown classifies."""
    written = await _job_cleanup_written_for(monkeypatch, cleanup)
    assert written == {"job_cleanup": note}
    body = await _disable_with(tmp_path, monkeypatch, written)
    assert body.get("warnings") == expected_warnings, body


@pytest.mark.asyncio
async def test_teardown_reads_the_cron_writers_own_success_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note the real cleanup writes is the one teardown accepts as success."""
    (tmp_path / "crons.json").write_text(json.dumps({"version": 2, "jobs": []}), encoding="utf-8")
    svc = CronService(base_dir=tmp_path)
    await svc.add_job_async("ours", "tick", every_secs=3600, created_by="app:demo")

    async def _stop(app_name: str, *, bounded: bool = False) -> bool:
        return True

    monkeypatch.setattr(
        hi,
        "_lifecycle_dispatcher",
        SimpleNamespace(_cron_service=svc, stop_detached_startup_hooks=_stop),
    )
    monkeypatch.setattr(hi, "sel", lambda: MagicMock())
    written: dict[str, Any] = {}
    await hi._cleanup_app_crons("demo", written)
    assert written == {"cron_cleanup": "removed 1 job(s)"}

    body = await _disable_with(tmp_path, monkeypatch, written)
    assert "warnings" not in body, body

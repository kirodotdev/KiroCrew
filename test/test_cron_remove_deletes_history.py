"""A caller-requested cron removal deletes the job's run history on every surface.

The dashboard's delete route is one of several ways to remove a job: the MCP
``cron_remove`` tool and the CLI call :meth:`CronService.remove_job`, the MCP
``cron_remove_all`` tool calls :meth:`CronService.remove_jobs_sync`, and the
messaging commands and the apps SDK call :meth:`CronService.remove_job_async`,
and the dashboard's card Undo calls :meth:`CronService.remove_job_if_async`.
Each of them deletes ``cron-history/<job id>.jsonl`` and the job's index rows,
so a removed job leaves no history file behind. An app's disable, uninstall and
boot disarm remove its jobs by owner with ``delete_history=True`` and delete only
that app's history. An automated one-shot removal
(``one_shot_path`` set) keeps the history: the run path appends that run's
record after the removal.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

import kiro_crew.cron as cron_mod
import kiro_crew.mcp_cron as mcp_cron
from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronRunRecord

# ``add_job`` imports this module on first use, and it binds ``sel`` by name at import.
# Imported here, before the fixture below replaces ``kiro_crew.sel.sel``, so that binding
# is the real accessor and not a stand-in that outlives the test (see the same import in
# ``test_cron_auto_pause_limit.py``).
from kiro_crew.dashboard import chat_folders_paths  # noqa: F401
from kiro_crew.dashboard.handlers.cron import api_cron_delete


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(cron_mod.sel, "sel", lambda: MagicMock())
    svc = CronService(base_dir=tmp_path)
    assert svc.get_history().enabled
    return svc


def _history_file(service: CronService, tmp_path: Path, job_id: str) -> Path:
    service.get_history()._append_sync(
        CronRunRecord(job_id=job_id, started_at=1.0, finished_at=2.0, summary="ran")
    )
    path = tmp_path / "cron-history" / f"{job_id}.jsonl"
    assert path.exists()
    return path


def _index_job_ids(tmp_path: Path) -> set[str]:
    index = tmp_path / "cron-history" / "_index.jsonl"
    text = index.read_text(encoding="utf-8") if index.exists() else ""
    return {line.split('"job_id": "')[1].split('"')[0] for line in text.splitlines() if line}


def test_remove_job_deletes_the_history(service, tmp_path):
    job = service.add_job("direct", "run", every_secs=3600)
    path = _history_file(service, tmp_path, job.id)

    assert service.remove_job(job.id, actor="cli", source="cli")

    assert not path.exists()
    assert job.id not in _index_job_ids(tmp_path)


def test_remove_job_async_deletes_the_history(service, tmp_path):
    job = service.add_job("chat", "run", every_secs=3600)
    path = _history_file(service, tmp_path, job.id)

    assert asyncio.run(service.remove_job_async(job.id, actor="slack", source="slack"))

    assert not path.exists()
    assert job.id not in _index_job_ids(tmp_path)


def test_remove_job_if_async_deletes_the_history(service, tmp_path):
    """The dashboard's card Undo removes through the compare-and-delete path."""
    from kiro_crew.dashboard.change_cards import cron_job_revision

    job = service.add_job("card", "run", every_secs=3600)
    path = _history_file(service, tmp_path, job.id)

    outcome = asyncio.run(
        service.remove_job_if_async(
            job.id,
            expected_revision=cron_job_revision(service.get_job(job.id)),
            revision_of=cron_job_revision,
            actor="dashboard",
            source="api_cron_delete",
        )
    )

    assert outcome == "removed"
    assert not path.exists()
    assert job.id not in _index_job_ids(tmp_path)


def test_control_a_refused_compare_and_delete_keeps_the_history(service, tmp_path):
    """A card Undo refused because the job changed since the card applied removes nothing."""
    from kiro_crew.dashboard.change_cards import cron_job_revision

    job = service.add_job("card", "run", every_secs=3600)
    path = _history_file(service, tmp_path, job.id)
    stale_revision = cron_job_revision(service.get_job(job.id))
    service.update_job(job.id, name="edited by another tab")

    outcome = asyncio.run(
        service.remove_job_if_async(
            job.id,
            expected_revision=stale_revision,
            revision_of=cron_job_revision,
            actor="dashboard",
            source="api_cron_delete",
        )
    )

    assert outcome == "changed"
    assert service.get_job(job.id) is not None
    assert path.exists(), "the refused removal deleted the history file"
    assert job.id in _index_job_ids(tmp_path), "the refused removal deleted the index rows"


def test_cron_remove_tool_deletes_the_history(service, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_cron, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(mcp_cron, "_authz_session_key", lambda: "sess-a")
    job = service.add_job("mcp", "run", every_secs=3600, session_key="sess-a")
    path = _history_file(service, tmp_path, job.id)

    assert mcp_cron._call_tool_inner("cron_remove", {"job_id": job.id}) == f"Removed job: {job.id}"

    assert not path.exists()


def test_a_failed_history_delete_does_not_fail_the_removal(service, tmp_path, monkeypatch):
    job = service.add_job("flaky", "run", every_secs=3600)
    _history_file(service, tmp_path, job.id)

    def _boom(_job_id: str) -> bool:
        raise RuntimeError("history down")

    monkeypatch.setattr(service.get_history(), "delete_job_history_sync", _boom)

    assert service.remove_job(job.id, actor="cli", source="cli")
    assert service.get_job(job.id) is None


def test_an_automated_one_shot_removal_keeps_the_history(service, tmp_path):
    job = service.add_job("once", "run", at_ts=1.0)
    path = _history_file(service, tmp_path, job.id)

    removed = asyncio.run(
        service.remove_job_async(job.id, actor="cron", source="cron", one_shot_path="cron_gateway")
    )

    assert removed
    assert path.exists(), "the run path still appends this run's record after the removal"


def test_remove_jobs_deletes_the_history(service, tmp_path):
    first = service.add_job("a", "run", every_secs=3600)
    second = service.add_job("b", "run", every_secs=3600)
    paths = [_history_file(service, tmp_path, job.id) for job in (first, second)]

    removed, missing = asyncio.run(
        service.remove_jobs([first.id, second.id, "ghost"], actor="chat", source="chat")
    )

    assert sorted(removed) == sorted([first.id, second.id])
    assert missing == ["ghost"]
    assert not any(path.exists() for path in paths)
    assert not {first.id, second.id} & _index_job_ids(tmp_path)


def test_cron_remove_all_tool_deletes_the_history(service, tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_cron, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(mcp_cron, "_authz_session_key", lambda: "sess-a")
    monkeypatch.setattr(mcp_cron, "sel", lambda: MagicMock())
    mine = [
        service.add_job(name, "run", every_secs=3600, session_key="sess-a") for name in ("a", "b")
    ]
    other = service.add_job("other", "run", every_secs=3600, session_key="sess-b")
    paths = [_history_file(service, tmp_path, job.id) for job in mine]
    other_path = _history_file(service, tmp_path, other.id)

    assert mcp_cron._call_tool_inner("cron_remove_all", {}) == "Removed 2 job(s)."

    left = [path.name for path in paths if path.exists()]
    assert not left, f"cron_remove_all removed this session's jobs and left their history: {left}"
    assert not {job.id for job in mine} & _index_job_ids(tmp_path)
    assert other_path.exists(), "another session's job keeps its history"


def test_control_the_dashboard_route_deletes_the_history_once(service, tmp_path, monkeypatch):
    job = service.add_job("dash", "run", every_secs=3600)
    path = _history_file(service, tmp_path, job.id)
    history = service.get_history()
    real_delete = history._delete_job_history_sync
    deletes: list[str] = []

    def _counting_delete(job_id: str) -> bool:
        deletes.append(job_id)
        return real_delete(job_id)

    monkeypatch.setattr(history, "_delete_job_history_sync", _counting_delete)
    state = MagicMock()
    state.crons = service
    state.owner_id = ""
    app = as_owner(web.Application())
    app["state"] = state
    app.router.add_delete("/api/crons/{job_id}", api_cron_delete)

    async def _delete() -> int:
        async with TestClient(TestServer(app)) as client:
            resp = await client.delete(f"/api/crons/{job.id}")
            return resp.status

    assert asyncio.run(_delete()) == 200
    assert not path.exists()
    assert deletes == [job.id], "the dashboard route deletes the history exactly once"


def _app_jobs_with_history(service: CronService, tmp_path: Path):
    """Two jobs of app ``upd-app``, one of ``other-app`` and a person's, each with history."""
    mine = [
        service.add_job(name, "run", every_secs=3600, created_by="app:upd-app")
        for name in ("upd-app/digest", "upd-app/cleanup")
    ]
    others = [
        service.add_job("other-app/digest", "run", every_secs=3600, created_by="app:other-app"),
        service.add_job("person", "run", every_secs=3600),
    ]
    mine_paths = [_history_file(service, tmp_path, job.id) for job in mine]
    other_paths = [_history_file(service, tmp_path, job.id) for job in others]
    return mine, mine_paths, others, other_paths


def _assert_only_the_app_history_went(tmp_path, mine, mine_paths, others, other_paths):
    left = [path.name for path in mine_paths if path.exists()]
    assert not left, f"the app teardown removed its jobs and left their history: {left}"
    assert not {job.id for job in mine} & _index_job_ids(tmp_path)
    assert all(path.exists() for path in other_paths), "another owner's history was deleted"
    assert {job.id for job in others} <= _index_job_ids(tmp_path)


def test_app_remove_all_deletes_only_that_apps_history(service, tmp_path, monkeypatch):
    """Disable and uninstall tear an app down through ``CronSDK.remove_all``."""
    from kiro_crew.apps import cron_sdk

    monkeypatch.setattr(cron_sdk, "sel", lambda: MagicMock())
    mine, mine_paths, others, other_paths = _app_jobs_with_history(service, tmp_path)

    assert cron_sdk.CronSDK("upd-app", service).remove_all() == 2

    _assert_only_the_app_history_went(tmp_path, mine, mine_paths, others, other_paths)


def test_app_remove_all_async_deletes_only_that_apps_history(service, tmp_path, monkeypatch):
    from kiro_crew.apps import cron_sdk

    monkeypatch.setattr(cron_sdk, "sel", lambda: MagicMock())
    mine, mine_paths, others, other_paths = _app_jobs_with_history(service, tmp_path)

    removed = asyncio.run(cron_sdk.CronSDK("upd-app", service).remove_all_async())

    assert removed == 2
    _assert_only_the_app_history_went(tmp_path, mine, mine_paths, others, other_paths)


def test_app_boot_disarm_deletes_only_that_apps_history(service, tmp_path, monkeypatch):
    from kiro_crew.apps import bridges_crons

    monkeypatch.setattr(bridges_crons, "sel", lambda: MagicMock())
    mine, mine_paths, others, other_paths = _app_jobs_with_history(service, tmp_path)

    assert asyncio.run(bridges_crons.disarm_app_crons_for_execution("upd-app", service)) == 2

    _assert_only_the_app_history_went(tmp_path, mine, mine_paths, others, other_paths)


def test_control_a_by_owner_removal_keeps_history_unless_asked(service, tmp_path):
    """The reload retire and a grant revoke remove by owner and keep the history."""
    mine, mine_paths, _others, _other_paths = _app_jobs_with_history(service, tmp_path)

    removed = asyncio.run(service.remove_jobs_by_owner("app:upd-app"))

    assert sorted(removed) == sorted(job.id for job in mine)
    assert all(path.exists() for path in mine_paths)

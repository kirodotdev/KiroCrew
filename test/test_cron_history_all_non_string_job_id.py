"""One history row whose ``job_id`` is not a string must not break the run history of every job.

``GET /api/crons/history`` (the Schedule page's Executions view) and
``kirocrew cron history --all`` read the shared index through
``CronHistoryStore.get_all_history(job_ids=None)`` and then look each row's
``job_id`` up in a ``{job id: job}`` dict to add ``job_name``. A row whose
``job_id`` is a list or an object (a hand edit, another writer) cannot be
hashed, so the lookup raised and the whole page answered 500; a number reached
the redaction scanners and raised there. The job-filtered read already leaves
such a row out (``test_cron_history_non_string_text.py``); the unfiltered read
must do the same and serve the other runs.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.dashboard.handlers.cron import api_cron_history_all

_BAD_IDS = [["j"], {"a": 1}, 5]


@web.middleware
async def _owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _app(crons: CronService) -> web.Application:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(crons=crons, push_refresh=MagicMock())
    app.router.add_get("/api/crons/history", api_cron_history_all)
    return app


async def _seed(crons: CronService, bad_job_id: Any) -> str:
    """Two real runs of a real job, with one index line between them whose job_id is *bad_job_id*."""
    job = crons.add_job(name="digest", message="m", every_secs=3600)
    history = crons.get_history()
    await history.append(CronRunRecord(run_id="older", job_id=job.id, summary="first"))
    with Path(history._index_path).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"job_id": bad_job_id, "run_id": "bad", "summary": "x"}) + "\n")
    await history.append(CronRunRecord(run_id="newer", job_id=job.id, summary="second"))
    return job.id


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_job_id", _BAD_IDS, ids=["list", "object", "number"])
async def test_the_executions_view_serves_the_other_runs(tmp_path, bad_job_id: Any) -> None:
    crons = CronService(base_dir=tmp_path)
    await _seed(crons, bad_job_id)

    async with TestClient(TestServer(_app(crons))) as client:
        resp = await client.get("/api/crons/history")
        text = await resp.text()

    assert resp.status == 200, text
    body = json.loads(text)
    assert [r["run_id"] for r in body["runs"]] == ["newer", "older"]
    assert [r["job_name"] for r in body["runs"]] == ["digest", "digest"]
    assert body["total"] == 2
    # The row stays on disk: only the read leaves it out.
    assert '"bad"' in Path(crons.get_history()._index_path).read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_job_id", _BAD_IDS, ids=["list", "object", "number"])
async def test_the_unfiltered_store_read_leaves_the_row_out(tmp_path, bad_job_id: Any) -> None:
    crons = CronService(base_dir=tmp_path)
    await _seed(crons, bad_job_id)

    rows, total = await crons.get_history().get_all_history(limit=20, offset=0)

    assert [r["run_id"] for r in rows] == ["newer", "older"]
    assert total == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_run_id", _BAD_IDS, ids=["list", "object", "number"])
async def test_a_non_string_run_id_row_is_left_out_as_the_filtered_read_does(
    tmp_path, bad_run_id: Any
) -> None:
    crons = CronService(base_dir=tmp_path)
    job_id = await _seed(crons, None)
    history = crons.get_history()
    with Path(history._index_path).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"job_id": job_id, "run_id": bad_run_id, "summary": "y"}) + "\n")

    rows, _ = await history.get_all_history(limit=20, offset=0)
    filtered, _ = await history.get_all_history(job_ids=[job_id], limit=20, offset=0)

    assert "y" not in [r.get("summary") for r in rows]
    assert "y" not in [r.get("summary") for r in filtered]


@pytest.mark.asyncio
async def test_a_row_with_a_null_job_id_is_still_listed(tmp_path) -> None:
    """Control: a ``null`` id was served before and still is (the page skips its empty name)."""
    crons = CronService(base_dir=tmp_path)
    await _seed(crons, None)

    async with TestClient(TestServer(_app(crons))) as client:
        resp = await client.get("/api/crons/history")
        text = await resp.text()

    assert resp.status == 200, text
    assert [r["run_id"] for r in json.loads(text)["runs"]] == ["newer", "bad", "older"]


@pytest.mark.parametrize("bad_job_id", _BAD_IDS, ids=["list", "object", "number"])
def test_cli_cron_history_all_lists_the_other_runs(tmp_path, capsys, bad_job_id: Any) -> None:
    import asyncio

    from kiro_crew.cli_cron_history import cron_history

    crons = CronService(base_dir=tmp_path)
    asyncio.run(_seed(crons, bad_job_id))
    args = argparse.Namespace(job_id=None, run_id=None, all=True, json=True, status=None, limit=20)

    cron_history(crons, args)

    body = json.loads(capsys.readouterr().out)
    assert [r["run_id"] for r in body["runs"]] == ["newer", "older"]

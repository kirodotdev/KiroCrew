"""The file viewer's refused reads carry its tool kind, so Repeated failures can name them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import failure_recurrence
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import files as files_mod


def _client() -> TestClient:
    app = web.Application()
    app.router.add_get("/api/file-read", handlers.api_file_read)
    app.router.add_post("/api/file-kinds", handlers.api_file_kinds)
    return TestClient(TestServer(as_owner(app)))


def _read_rows(sel_private_root, outcome: str = "denied") -> list[dict]:
    text = (Path(sel_private_root) / "security_events.jsonl").read_text(encoding="utf-8")
    rows = [r for r in map(json.loads, text.splitlines()) if r["event_type"] == "tool_invocation"]
    assert [(r["operation"], r["outcome"]) for r in rows] == [("file_read", outcome)]
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "error"),
    [
        pytest.param("notes/today.md", "invalid input", id="fails-the-path-schema"),
        pytest.param(
            "~/notes\x01today.md", "invalid or forbidden path", id="refused-by-the-path-check"
        ),
    ],
)
async def test_a_refused_file_viewer_read_is_named_by_the_viewer(sel_private_root, path, error):
    async with _client() as client:
        resp = await client.get("/api/file-read", params={"path": path})
        assert resp.status == 400
        assert (await resp.json())["error"] == error
    rows = _read_rows(sel_private_root)
    assert failure_recurrence.signature(rows[0]) == "file_viewer|||"


@pytest.mark.asyncio
async def test_a_refused_path_chip_lookup_is_named_by_the_viewer(sel_private_root):
    path = "~/notes\x01today.md"
    async with _client() as client:
        resp = await client.post("/api/file-kinds", json={"paths": [path]})
        assert resp.status == 200
        assert (await resp.json())["kinds"] == {path: "missing"}
    rows = _read_rows(sel_private_root)
    assert failure_recurrence.signature(rows[0]) == "file_viewer|||"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "send",
    [
        pytest.param(
            lambda client: client.get("/api/file-read", params={"path": "~/notes/today.md"}),
            id="read",
        ),
        pytest.param(
            lambda client: client.get(
                "/api/file-read", params={"path": "notes/today.md", "resolve": "1"}
            ),
            id="read-resolving-a-relative-path",
        ),
        pytest.param(
            lambda client: client.post("/api/file-kinds", json={"paths": ["~/notes/today.md"]}),
            id="path-chip-lookup",
        ),
    ],
)
async def test_a_busy_probe_on_a_file_viewer_route_is_named_by_the_viewer(
    sel_private_root, monkeypatch, send
):
    async def busy(*_args, **_kwargs):
        raise files_mod._PathProbeBusy()

    monkeypatch.setattr(files_mod, "_run_path_probe", busy)
    async with _client() as client:
        resp = await send(client)
        assert resp.status == 503
        assert (await resp.json())["code"] == "path_probe_busy"
    rows = _read_rows(sel_private_root, "failure")
    assert failure_recurrence.signature(rows[0]) == "file_viewer|||path_probe_busy"

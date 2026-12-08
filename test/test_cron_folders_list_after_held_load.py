"""``GET /api/cron-folders`` after a held boot load lists the folders on disk.

A ``cron_folders.json`` read that fails at boot (a Windows sharing violation: an
antivirus scan or a sync client holding the file) marks the folder set unknown,
and every write re-reads the file first
(``test_folder_store_failed_load_guard.py``). The list route re-reads it too, so
the Schedule page shows the folders on disk once the file reads again, rather
than no folders and every filed job as ungrouped.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard.handlers.cron_board import api_cron_folders, api_cron_folders_create

_CRON = [{"id": "c1", "name": "Reports", "order": 0}, {"id": "c2", "name": "Ops", "order": 1}]


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return tmp_path


def _fail_reads_of(monkeypatch, name: str) -> None:
    """Make ``Path.read_text`` on *name* raise, as a Windows share-mode-0 holder does."""
    real = Path.read_text

    def _read_text(self, *args, **kwargs):
        if self.name == name:
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read_text)


@pytest.mark.asyncio
async def test_the_list_after_a_held_load_shows_the_folders_on_disk(cfg, tmp_path, monkeypatch):
    (cfg / "cron_folders.json").write_text(json.dumps(_CRON), encoding="utf-8")
    state = _make_state(tmp_path)
    with monkeypatch.context() as held:
        _fail_reads_of(held, "cron_folders.json")
        state.load_cron_folders()
    # The holder has let go; the file reads again.
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/cron-folders", api_cron_folders)
    app.router.add_post("/api/cron-folders", api_cron_folders_create)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/cron-folders")
        assert resp.status == 200
        listed = [f["name"] for f in await resp.json()]
        assert listed == ["Reports", "Ops"], (
            f"GET /api/cron-folders listed {listed!r} after a held boot load; "
            "cron_folders.json holds ['Reports', 'Ops']"
        )

        # The page showed both folders, so the person has no reason to make
        # "Reports" again; if they do, it is their second folder of that name.
        resp = await client.post("/api/cron-folders", json={"name": "Weekly"})
        assert resp.status == 200
        resp = await client.get("/api/cron-folders")
        assert [f["name"] for f in await resp.json()] == ["Reports", "Ops", "Weekly"]
    on_disk = [f["id"] for f in json.loads((cfg / "cron_folders.json").read_text("utf-8"))]
    assert on_disk[:2] == ["c1", "c2"] and len(on_disk) == 3


@pytest.mark.asyncio
async def test_the_list_on_a_still_unreadable_store_answers_as_before(cfg, tmp_path):
    original = json.dumps(_CRON).encode()[:-1]  # a typo: the file never parses
    (cfg / "cron_folders.json").write_bytes(original)
    state = _make_state(tmp_path)
    state.load_cron_folders()
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/cron-folders", api_cron_folders)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/cron-folders")
        assert resp.status == 200
        assert await resp.json() == []
    assert (cfg / "cron_folders.json").read_bytes() == original

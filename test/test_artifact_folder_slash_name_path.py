"""A folder whose own name holds ``/`` is reached by the path the folder list gives it.

A person can name a library folder ``UI/UX`` (create and rename keep the ``/``), and
``GET /api/artifact-folders`` and the ``artifact_folder_list`` tool list it with the path
``UI/UX``. Both path resolvers split a path on ``/`` and walk it one name at a time, so
before this fix that listed path reached nothing: a move created ``UI`` holding ``UX``,
and rename, move and delete answered ``folder not found``. A path whose names hold no
``/`` resolves exactly as before, and where a real ``UI`` > ``UX`` chain exists too, the
walk still picks the chain.

The tests count folders and check where an artifact is filed; nothing is timed.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew import mcp_core
from kiro_crew.artifacts import ArtifactFolderStore, ArtifactNotFoundError, ArtifactStore
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_folder_create,
    api_artifact_folders,
    api_artifact_set_folder,
)


@pytest.fixture
def stores(tmp_path: Path, monkeypatch):
    store = ArtifactStore(root=tmp_path / "artifacts")
    fstore = ArtifactFolderStore(path=tmp_path / "artifact_folders.json")
    monkeypatch.setattr(art_mod, "_default_store", store)
    monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
    return store, fstore


@pytest.fixture
def unrestricted(monkeypatch):
    from kiro_crew.dashboard.handlers import artifacts as art_handlers
    from kiro_crew.dashboard.handlers.artifacts_parts import artifact_folders as af

    # Through the facade, which carries the patch to every owner that binds the name.
    monkeypatch.setattr(art_handlers, "_is_restricted_session", lambda _s, _r: False)
    # The create route starts a background icon generation; keep it inert.
    monkeypatch.setattr(af, "_spawn_artifact_folder_icon_task", lambda *a, **k: None)


def _request(*, body: dict | None = None, match: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = match or {}
    req.query = {}
    attach_json_body(req, json.dumps(body).encode() if isinstance(body, dict) else b"")
    req.app = {"state": MagicMock(), "_restricted_session": False}
    return req


@pytest.mark.asyncio
async def test_moving_to_the_listed_path_files_into_that_folder(stores, unrestricted) -> None:
    store, fstore = stores
    resp = await api_artifact_folder_create(_request(body={"name": "UI/UX"}))
    assert resp.status == 201
    ui_ux = json.loads(resp.body)
    listed = json.loads((await api_artifact_folders(_request())).body)["folders"]
    assert [f["path"] for f in listed] == ["UI/UX"]

    art = store.create(name="Wireframes", content="# wireframes")
    resp = await api_artifact_set_folder(
        _request(body={"folder": "UI/UX"}, match={"slug": art.slug})
    )
    assert resp.status == 200
    folders_after = fstore.list()
    assert len(folders_after) == 1, "moving to the listed path minted new folders: " + ", ".join(
        f"{f['name']} (parent {f['parent_id'] or 'root'})" for f in folders_after
    )
    assert json.loads(resp.body)["folder_id"] == ui_ux["id"]
    assert store.get(art.slug).folder_id == ui_ux["id"]

    # A new subfolder named by path goes under that folder, not under a new chain.
    resp = await api_artifact_set_folder(
        _request(body={"folder": "UI/UX/Mockups"}, match={"slug": art.slug})
    )
    assert resp.status == 200
    folders_after = fstore.list()
    assert len(folders_after) == 2
    mockups = next(f for f in folders_after if f["name"] == "Mockups")
    assert mockups["parent_id"] == ui_ux["id"]
    assert store.get(art.slug).folder_id == mockups["id"]


@pytest.mark.asyncio
async def test_a_folder_created_under_the_listed_path_lands_in_it(stores, unrestricted) -> None:
    _store, fstore = stores
    ui_ux = fstore.create("UI/UX")
    resp = await api_artifact_folder_create(_request(body={"name": "Icons", "parent": "UI/UX"}))
    assert resp.status == 201
    assert json.loads(resp.body)["parent_id"] == ui_ux["id"]
    assert len(fstore.list()) == 2


@pytest.mark.parametrize(
    "name, ref",
    [
        ("UI/UX", "ui / ux"),
        ("/Docs", "/Docs"),
        ("Docs/", "Docs"),
        ("UI//UX", "UI/UX"),
        ("UI//UX", "UI//UX"),
    ],
)
def test_the_listed_path_resolves_in_any_spelling_the_walk_accepts(
    stores, name: str, ref: str
) -> None:
    _store, fstore = stores
    f = fstore.create(name)
    assert fstore.resolve_path(ref) == f["id"]
    assert fstore.resolve_path(ref, create_missing=True) == f["id"]
    assert len(fstore.list()) == 1


def test_a_slash_named_folder_is_found_below_a_parent(stores) -> None:
    _store, fstore = stores
    design = fstore.create("Design")
    ab = fstore.create("A/B tests", parent_id=design["id"])
    assert fstore.resolve_path("Design/A/B tests") == ab["id"]


def test_the_walk_still_wins_where_a_real_chain_holds_the_same_path(stores) -> None:
    _store, fstore = stores
    fstore.create("UI/UX")
    ui = fstore.create("UI")
    ux = fstore.create("UX", parent_id=ui["id"])
    assert fstore.resolve_path("UI/UX") == ux["id"]


def test_an_unrelated_first_name_does_not_hide_the_listed_path(stores) -> None:
    _store, fstore = stores
    fstore.create("UI")
    ui_ux = fstore.create("UI/UX")
    assert fstore.resolve_path("UI/UX", create_missing=True) == ui_ux["id"]
    assert len(fstore.list()) == 2


def test_a_path_no_folder_lists_still_misses_or_is_created(stores) -> None:
    _store, fstore = stores
    fstore.create("UI/UX")
    with pytest.raises(ArtifactNotFoundError):
        fstore.resolve_path("Nope/UI/UX")
    made = fstore.resolve_path("Plain/Child", create_missing=True)
    assert fstore.breadcrumb(made) == "Plain/Child"
    assert len(fstore.list()) == 3


def test_the_folder_tools_find_the_listed_path() -> None:
    listing = {
        "folders": [
            {"id": "f_uiux", "name": "UI/UX", "parent_id": "", "path": "UI/UX"},
            {"id": "f_design", "name": "Design", "parent_id": "", "path": "Design"},
            {
                "id": "f_ab",
                "name": "A/B tests",
                "parent_id": "f_design",
                "path": "Design/A/B tests",
            },
            {"id": "f_old", "name": "Old", "parent_id": "f_uiux", "path": "UI/UX/Old"},
            {"id": "f_lead", "name": "/Lead", "parent_id": "", "path": "/Lead"},
        ]
    }
    with patch("kiro_crew.mcp_core._get", return_value=listing):
        assert mcp_core._resolve_artifact_folder_id("UI/UX") == ("f_uiux", None)
        assert mcp_core._resolve_artifact_folder_id("ui / ux") == ("f_uiux", None)
        assert mcp_core._resolve_artifact_folder_id("design/a/b tests") == ("f_ab", None)
        assert mcp_core._resolve_artifact_folder_id("UI/UX/Old") == ("f_old", None)
        assert mcp_core._resolve_artifact_folder_id("Lead") == ("f_lead", None)
        assert mcp_core._resolve_artifact_folder_id("Design") == ("f_design", None)
        fid, err = mcp_core._resolve_artifact_folder_id("UI/UX/New")
        assert fid == "" and err and "folder not found" in err


def test_the_folder_tools_prefer_the_walk_over_a_listed_path() -> None:
    listing = {
        "folders": [
            {"id": "f_uiux", "name": "UI/UX", "parent_id": "", "path": "UI/UX"},
            {"id": "f_ui", "name": "UI", "parent_id": "", "path": "UI"},
            {"id": "f_ux", "name": "UX", "parent_id": "f_ui", "path": "UI/UX"},
        ]
    }
    with patch("kiro_crew.mcp_core._get", return_value=listing):
        assert mcp_core._resolve_artifact_folder_id("UI/UX") == ("f_ux", None)

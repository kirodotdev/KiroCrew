"""A folder delete tells every open window what left.

Each artifact a ``delete_contents=true`` cascade destroys is announced with the
``artifact_update {slug, deleted: true}`` frame the single-artifact delete sends, so an
open library card, a popout or an artifact page of it reacts as it does to that delete.
Every folder delete, empty or not, also sends an ``artifact_folders`` refresh, so the
folder itself leaves each window's folder list: no artifact frame names it.

The test counts the frames that reach ``DashboardState``. Nothing is timed.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactFolderStore, ArtifactNotFoundError, ArtifactStore
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_delete,
    api_artifact_folder_delete,
)


@pytest.fixture
def stores(tmp_path: Path, monkeypatch):
    store = ArtifactStore(root=tmp_path / "artifacts")
    fstore = ArtifactFolderStore(path=tmp_path / "artifact_folders.json")
    monkeypatch.setattr(art_mod, "_default_store", store)
    monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
    return store, fstore


@pytest.fixture(autouse=True)
def unrestricted(_floor_monkeypatch):
    from kiro_crew.dashboard.handlers import artifacts as art_handlers

    # Through the facade, which carries the patch to every owner that binds the name.
    _floor_monkeypatch.setattr(art_handlers, "_is_restricted_session", lambda _s, _r: False)


def _request(state: MagicMock, *, match: dict, query: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = match
    req.query = query or {}
    attach_json_body(req, b"")
    req.app = {"state": state, "_restricted_session": False}
    return req


def _deleted_frames(state: MagicMock) -> list[str]:
    return sorted(
        c.args[0] for c in state.push_artifact_update.call_args_list if c.kwargs.get("deleted")
    )


def _folder_refreshes(state: MagicMock) -> int:
    return sum(1 for c in state.push_refresh.call_args_list if c.args == ("artifact_folders",))


async def _delete_folder(fid: str, *, cascade: bool) -> MagicMock:
    state = MagicMock()
    query = {"delete_contents": "true"} if cascade else None
    resp = await api_artifact_folder_delete(_request(state, match={"id": fid}, query=query))
    assert resp.status == 200, resp.body
    return state


@pytest.mark.asyncio
async def test_a_single_delete_announces_the_artifact(stores) -> None:
    """The control: the funnel's own delete sends one deleted frame."""
    store, _fstore = stores
    art = store.create(name="Draft", content="# draft")
    state = MagicMock()
    resp = await api_artifact_delete(_request(state, match={"slug": art.slug}))
    assert resp.status == 200
    assert _deleted_frames(state) == [art.slug]


@pytest.mark.asyncio
async def test_a_cascade_announces_every_artifact_of_a_nested_tree(stores) -> None:
    store, fstore = stores
    drafts = fstore.create("Drafts")
    old = fstore.create("Old", parent_id=drafts["id"])
    older = fstore.create("Older", parent_id=old["id"])
    a = store.create(name="Plan", content="# plan", folder_id=drafts["id"])
    b = store.create(name="Notes", content="# notes", folder_id=old["id"])
    c = store.create(name="Log", content="# log", folder_id=older["id"])
    keep = store.create(name="Elsewhere", content="# kept")

    state = await _delete_folder(drafts["id"], cascade=True)

    for slug in (a.slug, b.slug, c.slug):
        with pytest.raises(ArtifactNotFoundError):
            store.get(slug)
    assert _deleted_frames(state) == sorted(
        [a.slug, b.slug, c.slug]
    ), f"the cascade destroyed 3 artifacts and announced {len(_deleted_frames(state))}"
    assert store.get(keep.slug).slug == keep.slug
    assert _folder_refreshes(state) == 1


@pytest.mark.asyncio
async def test_an_empty_folder_delete_refreshes_the_folder_list(stores) -> None:
    _store, fstore = stores
    empty = fstore.create("Empty")
    state = await _delete_folder(empty["id"], cascade=True)
    assert _deleted_frames(state) == []
    assert _folder_refreshes(state) == 1


@pytest.mark.asyncio
async def test_the_keep_path_announces_no_deletion_but_refreshes_the_folders(stores) -> None:
    """Deleting only the folder destroys no artifact; its contents move up a level."""
    store, fstore = stores
    f = fstore.create("F")
    art = store.create(name="a", content="x", folder_id=f["id"])
    state = await _delete_folder(f["id"], cascade=False)
    assert store.get(art.slug).folder_id == ""
    assert _deleted_frames(state) == []
    assert _folder_refreshes(state) == 1


@pytest.mark.asyncio
async def test_a_refused_folder_delete_announces_nothing(stores) -> None:
    state = MagicMock()
    resp = await api_artifact_folder_delete(_request(state, match={"id": "missing"}))
    assert resp.status == 404
    assert _deleted_frames(state) == []
    assert _folder_refreshes(state) == 0

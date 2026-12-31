"""Folder listing and folder moves build the folder-id map a fixed number of times."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest
from artifacts_handlers_helpers import _request

from kiro_crew import artifacts as art_mod
from kiro_crew.artifact_store.folders import FOLDER_PATH_SEP, ArtifactFolderStore
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as H

#: ``_ordered`` builds one map for the sort and ``breadcrumbs`` builds one for
#: every path. Neither grows with the folder count.
_LISTING_BUILDS = 2
#: ``reparent`` builds one map and hands it to its depth and subtree checks.
_REPARENT_BUILDS = 1


@dataclass
class _Tree:
    store: ArtifactFolderStore
    ids: list[str]
    paths: dict[str, str]
    depths: dict[str, int]


def _tree_records(folders: int) -> tuple[list[dict], dict[str, str], dict[str, int]]:
    """A three-way tree, with each folder's path and depth worked out as it is built."""
    records: list[dict] = []
    paths: dict[str, str] = {}
    depths: dict[str, int] = {}
    for i in range(folders):
        fid = f"id{i:04d}"
        parent = records[(i - 1) // 3]["id"] if i % 3 and records else ""
        name = f"f{i}"
        records.append({"id": fid, "name": name, "order": i, "parent_id": parent})
        paths[fid] = f"{paths[parent]}{FOLDER_PATH_SEP}{name}" if parent else name
        depths[fid] = depths[parent] + 1 if parent else 0
    return records, paths, depths


@pytest.fixture(name="make_tree")
def make_tree_fixture(tmp_path: Path, monkeypatch) -> Callable[[int], _Tree]:
    """Write the tree's folder file once, then open the stores the handlers use."""

    def make(folders: int) -> _Tree:
        records, paths, depths = _tree_records(folders)
        path = tmp_path / "artifact_folders.json"
        path.write_text(json.dumps(records), encoding="utf-8")
        fstore = ArtifactFolderStore(path=path)
        monkeypatch.setattr(art_mod, "_default_store", ArtifactStore(root=tmp_path / "artifacts"))
        monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
        monkeypatch.setattr(H, "_is_restricted_session", lambda _s, _r: False)
        return _Tree(fstore, [r["id"] for r in records], paths, depths)

    return make


class _MapBuilds:
    """Counts ``ArtifactFolderStore._by_id`` calls made after :meth:`start`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        self._monkeypatch = monkeypatch

    def start(self) -> None:
        real = ArtifactFolderStore._by_id

        def counted(store: ArtifactFolderStore) -> dict:
            self.count += 1
            return real(store)

        self._monkeypatch.setattr(ArtifactFolderStore, "_by_id", counted)


@pytest.fixture(name="builds")
def builds_fixture(monkeypatch) -> _MapBuilds:
    return _MapBuilds(monkeypatch)


@pytest.mark.asyncio
@pytest.mark.parametrize("folders", [20, 100, 500])
async def test_folder_list_builds_the_id_map_a_fixed_number_of_times(
    make_tree, builds, folders
) -> None:
    make_tree(folders)
    builds.start()
    resp = await H.api_artifact_folders(_request())
    assert resp.status == 200
    assert builds.count == _LISTING_BUILDS, f"{folders} folders: {builds.count} map builds"


@pytest.mark.asyncio
async def test_listing_keeps_every_path_and_the_shallowest_first_order(make_tree) -> None:
    tree = make_tree(40)
    resp = await H.api_artifact_folders(_request())
    listed = json.loads(resp.body)["folders"]
    assert {f["id"]: f["path"] for f in listed} == tree.paths
    order = {fid: i for i, fid in enumerate(tree.ids)}
    expected = sorted(tree.ids, key=lambda fid: (tree.depths[fid], order[fid]))
    assert [f["id"] for f in listed] == expected


@pytest.mark.parametrize("folders", [20, 100])
def test_folder_move_builds_the_id_map_a_fixed_number_of_times(make_tree, builds, folders):
    tree = make_tree(folders)
    dest = tree.store.create(name="dest")["id"]
    builds.start()
    moved = tree.store.reparent(tree.ids[1], dest)
    assert moved["parent_id"] == dest
    assert builds.count == _REPARENT_BUILDS, f"{folders} folders: {builds.count} map builds"

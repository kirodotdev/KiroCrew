"""The MCP folder tools find a folder by the over-100-character path that made it.

The folder store cuts every new segment to 100 characters (``ArtifactFolderStore.clean_name``).
The rename, move and delete tools resolve a path as typed first and, when that names no folder,
with each segment cut the store's way. Folders are made and listed through the real routes; the
tools' writes are recorded, never sent.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactFolderStore, ArtifactStore
from kiro_crew.dashboard.handlers.artifacts import api_artifact_folders, api_artifact_set_folder
from kiro_crew.mcp_core import _call_tool_inner

#: A folder a Bot names after a report title: 122 characters, cut by the store to 100.
LONG = (
    "Q4 2026 competitive analysis - pricing, packaging and go-to-market comparison "
    "across the top five vendors in the EU market"
)
#: Its first 100 characters end in a space, which the store's cut strips as well.
SPACED = "x" * 99 + " " + "tail that the store drops"


@pytest.fixture
def stores(tmp_path: Path, monkeypatch):
    store = ArtifactStore(root=tmp_path / "artifacts")
    fstore = ArtifactFolderStore(path=tmp_path / "artifact_folders.json")
    monkeypatch.setattr(art_mod, "_default_store", store)
    monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
    from kiro_crew.dashboard.handlers import artifacts as art_handlers

    monkeypatch.setattr(art_handlers, "_is_restricted_session", lambda _s, _r: False)
    return store, fstore


def _request(*, body: dict | None = None, match: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = match or {}
    req.query = {}
    attach_json_body(req, json.dumps(body).encode() if isinstance(body, dict) else b"")
    req.app = {"state": MagicMock(), "_restricted_session": False}
    return req


def _file_by_path(store: ArtifactStore, path: str) -> str:
    """File a new artifact by *path* through the move route; return its folder id."""
    art = store.create(name="Report", content="# report")
    resp = asyncio.run(
        api_artifact_set_folder(_request(body={"folder": path}, match={"slug": art.slug}))
    )
    assert resp.status == 200, resp.body
    return json.loads(resp.body)["folder_id"]


def _listing() -> dict:
    return json.loads(asyncio.run(api_artifact_folders(_request())).body)


def _tool(name: str, args: dict, listing: dict) -> tuple[str, list[tuple[str, str]]]:
    """Run an MCP folder tool over *listing*; return its reply and the writes it sent."""
    sent: list[tuple[str, str]] = []

    def _patch(path, body):
        sent.append(("PATCH", path))
        return {"id": path.rsplit("/", 1)[-1], "path": "x"}

    def _delete(path):
        sent.append(("DELETE", path))
        return {"reparented_artifact_slugs": []}

    with (
        patch("kiro_crew.mcp_core._get", return_value=listing),
        patch("kiro_crew.mcp_core._patch", side_effect=_patch),
        patch("kiro_crew.mcp_core._delete", side_effect=_delete),
    ):
        return _call_tool_inner(name, args), sent


@pytest.mark.parametrize(
    "tool, args, verb",
    [
        ("artifact_folder_rename", {"name": "Q4 analysis"}, "PATCH"),
        ("artifact_folder_move", {"new_parent": "root"}, "PATCH"),
        ("artifact_folder_delete", {}, "DELETE"),
    ],
    ids=["rename", "move", "delete"],
)
@pytest.mark.parametrize(
    "path", [f"Research/{LONG}", f"Research/{SPACED}"], ids=["long-title", "cut-on-a-space"]
)
def test_the_path_that_filed_an_artifact_reaches_its_folder(
    stores, tool: str, args: dict, verb: str, path: str
) -> None:
    store, fstore = stores
    fid = _file_by_path(store, path)
    assert _file_by_path(store, path) == fid, "the store files the same path twice"
    out, sent = _tool(tool, {"folder": path, **args}, _listing())
    assert "folder not found" not in out, out
    assert sent and sent[0][0] == verb and sent[0][1].split("?")[0].endswith(f"/{fid}"), sent


def test_a_long_new_parent_is_the_folder_the_store_made(stores) -> None:
    store, fstore = stores
    target = _file_by_path(store, f"Research/{LONG}")
    other = _file_by_path(store, "Drafts")
    with (
        patch("kiro_crew.mcp_core._get", return_value=_listing()),
        patch("kiro_crew.mcp_core._patch", return_value={"path": "x"}) as mock_patch,
    ):
        out = _call_tool_inner(
            "artifact_folder_move", {"folder": "Drafts", "new_parent": f"Research/{LONG}"}
        )
    assert "folder not found" not in out, out
    assert mock_patch.call_args.args == (f"/api/artifact-folders/{other}", {"parent_id": target})


def test_two_paths_that_differ_past_the_cut_name_the_one_folder_both_filed_into(stores) -> None:
    store, fstore = stores
    a = _file_by_path(store, LONG[:100] + " (draft)")
    b = _file_by_path(store, LONG[:100] + " (final)")
    assert a == b and len(fstore.list()) == 1
    listing = _listing()
    for ref in (LONG[:100] + " (draft)", LONG[:100] + " (final)"):
        out, sent = _tool("artifact_folder_rename", {"folder": ref, "name": "Q4"}, listing)
        assert sent == [("PATCH", f"/api/artifact-folders/{a}")], out


def test_the_whole_path_fallback_cuts_a_long_segment_below_a_slash_name(stores) -> None:
    store, fstore = stores
    fstore.create("UI/UX")
    fid = _file_by_path(store, f"UI/UX/{LONG}")
    assert fstore.breadcrumb(fid) == f"UI/UX/{LONG[:100].rstrip()}"
    out, sent = _tool("artifact_folder_delete", {"folder": f"UI/UX/{LONG}"}, _listing())
    assert sent == [("DELETE", f"/api/artifact-folders/{fid}")], out


# Controls: what resolved on the pin resolves the same, and a miss is still a miss.


def test_a_short_path_and_the_listed_cut_path_resolve_as_before(stores) -> None:
    store, fstore = stores
    short = _file_by_path(store, "Research/Q3")
    long_id = _file_by_path(store, f"Research/{LONG}")
    listing = _listing()
    for ref, want in (
        ("Research/Q3", short),
        ("research / q3", short),
        (f"Research/{LONG[:100]}", long_id),
        (long_id, long_id),
    ):
        _out, sent = _tool("artifact_folder_rename", {"folder": ref, "name": "n"}, listing)
        assert sent == [("PATCH", f"/api/artifact-folders/{want}")], ref


def test_a_long_path_the_store_does_not_hold_is_still_not_found(stores) -> None:
    store, fstore = stores
    _file_by_path(store, f"Research/{LONG}")
    listing = _listing()
    for ref in (f"Research/Z{LONG}", f"Other/{LONG}", f"Research/{LONG}/Child"):
        out, sent = _tool("artifact_folder_delete", {"folder": ref}, listing)
        assert sent == [] and "folder not found" in out, ref


def test_a_path_that_matches_uncut_never_reaches_a_folder_named_its_cut_prefix(stores) -> None:
    # "İ" lowercases to "i" plus U+0307: typed lowercase, the name's cut is the sibling's.
    store, fstore = stores
    sibling = fstore.create("x" * 99 + "i")["id"]
    intended = fstore.create("x" * 99 + "İ")["id"]
    out, sent = _tool(
        "artifact_folder_delete",
        {"folder": "x" * 99 + "i\u0307", "delete_contents": True},
        _listing(),
    )
    assert len(sent) == 1 and sent[0][0] == "DELETE", out
    path, _, query = sent[0][1].partition("?")
    assert path == f"/api/artifact-folders/{intended}" != f"/api/artifact-folders/{sibling}"
    assert "delete_contents=true" in query, sent


def test_two_siblings_behind_one_cut_name_are_refused_not_guessed(stores) -> None:
    store, fstore = stores
    filed = _file_by_path(store, LONG)
    newer = fstore.create(LONG)["id"]
    fstore.reorder([{"id": newer, "order": -1}])  # the PATCH route's reorder
    listing = _listing()
    assert [f["id"] for f in listing["folders"]] == [newer, filed]
    out, sent = _tool("artifact_folder_delete", {"folder": LONG, "delete_contents": True}, listing)
    assert sent == [] and "folder not found" in out, out

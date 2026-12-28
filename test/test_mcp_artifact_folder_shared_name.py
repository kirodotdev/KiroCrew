"""The MCP folder tools do not take the first of two same-named artifact folders.

The folder store lets two folders under one parent hold the same name. The rename, move and delete
tools resolve a folder path by walking it name by name: a path whose walk reaches two folders is
refused with both ids, and so is a path the walk misses that two listed paths match. The
save, artifact-move and folder-create tools refuse such a path before they send it. Folders are
made by the real store and listed through the real route; the tools' writes are recorded, never
sent.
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
from kiro_crew.dashboard.handlers.artifacts import api_artifact_folders
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.testing.synthetic_credentials import github_classic

_TAIL = " — pass the folder id instead of a path"


@pytest.fixture
def stores(tmp_path: Path, monkeypatch):
    store = ArtifactStore(root=tmp_path / "artifacts")
    fstore = ArtifactFolderStore(path=tmp_path / "artifact_folders.json")
    monkeypatch.setattr(art_mod, "_default_store", store)
    monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
    from kiro_crew.dashboard.handlers import artifacts as art_handlers

    monkeypatch.setattr(art_handlers, "_is_restricted_session", lambda _s, _r: False)
    return store, fstore


def _request() -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = {}
    req.query = {}
    attach_json_body(req, b"")
    req.app = {"state": MagicMock(), "_restricted_session": False}
    return req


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


def _refusal(path: str, *ids: str) -> str:
    return (
        f"Error: {len(ids)} folders render the same path {path} ({', '.join(sorted(ids))}){_TAIL}"
    )


@pytest.mark.parametrize(
    "tool, args",
    [
        ("artifact_folder_rename", {"name": "Old reports"}),
        ("artifact_folder_move", {"new_parent": "root"}),
        ("artifact_folder_delete", {}),
        ("artifact_folder_delete", {"delete_contents": True}),
    ],
    ids=["rename", "move", "delete", "delete-contents"],
)
def test_a_name_two_siblings_hold_is_refused_with_both_ids(stores, tool: str, args: dict) -> None:
    _, fstore = stores
    a, b = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
    out, sent = _tool(tool, {"folder": "Reports", **args}, _listing())
    assert sent == [], out
    assert out == _refusal("Reports", a, b)


def test_a_drag_in_the_sidebar_does_not_change_the_answer(stores) -> None:
    _, fstore = stores
    a, b = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
    expected = _refusal("Reports", a, b)
    before, sent_before = _tool("artifact_folder_delete", {"folder": "Reports"}, _listing())
    fstore.reorder([{"id": b, "order": -1}])
    listing = _listing()
    assert [f["id"] for f in listing["folders"]] == [b, a]
    after, sent_after = _tool("artifact_folder_delete", {"folder": "Reports"}, listing)
    assert (before, after) == (expected, expected)
    assert sent_before == [] and sent_after == []


def test_siblings_that_differ_only_in_case_are_refused(stores) -> None:
    _, fstore = stores
    a, b = fstore.create("Reports")["id"], fstore.create("reports")["id"]
    out, sent = _tool("artifact_folder_rename", {"folder": "REPORTS", "name": "Old"}, _listing())
    assert sent == [], out
    assert out == _refusal("REPORTS", a, b)


def test_a_new_parent_two_siblings_name_is_refused(stores) -> None:
    _, fstore = stores
    a, b = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
    fstore.create("Inbox")
    out, sent = _tool(
        "artifact_folder_move", {"folder": "Inbox", "new_parent": "Reports"}, _listing()
    )
    assert sent == [], out
    assert out == _refusal("Reports", a, b)


def test_a_child_both_namesakes_hold_is_refused_with_the_two_children(stores) -> None:
    _, fstore = stores
    first, second = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
    leaf_a = fstore.create("2026", parent_id=first)["id"]
    leaf_b = fstore.create("2026", parent_id=second)["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": "Reports/2026"}, _listing())
    assert sent == [], out
    assert out == _refusal("Reports/2026", leaf_a, leaf_b)


def test_two_slash_named_folders_with_no_chain_are_refused(stores) -> None:
    _, fstore = stores
    a, b = fstore.create("UI/UX")["id"], fstore.create("UI/UX")["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": "UI/UX"}, _listing())
    assert sent == [], out
    assert out == _refusal("UI/UX", a, b)


def test_a_chain_through_namesakes_and_a_slash_named_folder_are_refused(stores) -> None:
    # The walk branches across the two Reports and only the second holds 2026, so one chain is
    # left; the slash-named root folder renders the same path, so neither is the caller's pick.
    _, fstore = stores
    slash = fstore.create("Reports/2026")["id"]
    fstore.create("Reports")
    second = fstore.create("Reports")["id"]
    leaf = fstore.create("2026", parent_id=second)["id"]
    listing = _listing()
    assert [f["id"] for f in listing["folders"]][0] == slash
    out, sent = _tool("artifact_folder_delete", {"folder": "Reports/2026"}, listing)
    assert sent == [], out
    assert out == _refusal("Reports/2026", slash, leaf)


def test_a_refusal_echoes_a_credential_shaped_path_masked(stores) -> None:
    # The stored names hold the made-up credential in upper case, which the listing serves as
    # stored; the path is typed in the credential's own case and matches both folders.
    _, fstore = stores
    typed = github_classic()
    a = fstore.create(f"keys {typed.upper()}")["id"]
    b = fstore.create(f"keys {typed.upper()}")["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": f"keys {typed}"}, _listing())
    assert sent == [], out
    assert typed not in out
    assert out.startswith("Error: 2 folders render the same path keys ")
    assert out.endswith(f"({', '.join(sorted([a, b]))}){_TAIL}")


# Controls: a path that names one folder, by a chain, an id or a sole name, and a miss.


@pytest.mark.parametrize("holder", [0, 1], ids=["under-the-first", "under-the-second"])
def test_control_a_child_one_namesake_holds_is_reached_by_its_path(stores, holder: int) -> None:
    _, fstore = stores
    namesakes = [fstore.create("Reports")["id"], fstore.create("Reports")["id"]]
    leaf = fstore.create("2026", parent_id=namesakes[holder])["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": "Reports/2026"}, _listing())
    assert sent == [("DELETE", f"/api/artifact-folders/{leaf}")], out


def test_control_a_chain_is_taken_over_two_folders_named_with_the_path(stores) -> None:
    _, fstore = stores
    fstore.create("Reports/2026")
    fstore.create("Reports/2026")
    reports = fstore.create("Reports")["id"]
    leaf = fstore.create("2026", parent_id=reports)["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": "Reports/2026"}, _listing())
    assert sent == [("DELETE", f"/api/artifact-folders/{leaf}")], out


def test_control_one_of_two_namesakes_is_reached_by_its_id(stores) -> None:
    _, fstore = stores
    fstore.create("Reports")
    second = fstore.create("Reports")["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": second}, _listing())
    assert sent == [("DELETE", f"/api/artifact-folders/{second}")], out


def test_control_a_sole_folder_resolves_in_any_case(stores) -> None:
    _, fstore = stores
    only = fstore.create("Reports")["id"]
    out, sent = _tool("artifact_folder_delete", {"folder": "reports"}, _listing())
    assert sent == [("DELETE", f"/api/artifact-folders/{only}")], out


def test_control_a_name_no_folder_has_is_not_found(stores) -> None:
    _, fstore = stores
    fstore.create("Reports")
    fstore.create("Reports")
    out, sent = _tool("artifact_folder_delete", {"folder": "Drafts"}, _listing())
    assert sent == [] and out == "Error: folder not found: Drafts"


def test_control_a_path_no_folder_has_is_echoed_masked(stores) -> None:
    _, fstore = stores
    fstore.create("Reports")
    typed = github_classic()
    out, sent = _tool("artifact_folder_delete", {"folder": f"keys {typed}"}, _listing())
    assert sent == [] and typed not in out
    assert out.startswith("Error: folder not found: keys ")


def _filing(name: str, args: dict, listing: dict) -> tuple[str, list[str]]:
    """Run a tool that files into a folder path; return its reply and the paths it wrote to."""
    sent: list[str] = []

    def _write(path, body):
        sent.append(path)
        return {"slug": "note", "id": "new", "folder_id": "new"}

    with (
        patch("kiro_crew.mcp_core._get", return_value=listing),
        patch("kiro_crew.mcp_core._post", side_effect=_write),
        patch("kiro_crew.mcp_core._patch", side_effect=_write),
    ):
        return _call_tool_inner(name, args), sent


#: Each tool that files into a folder path, with the argument that takes the path.
_FILING = [
    ("artifact_save", {"name": "note", "content": "# n", "kind": "markdown"}, "folder"),
    ("artifact_move", {"slug": "note"}, "folder"),
    ("artifact_folder_create", {"name": "2027"}, "parent"),
]


@pytest.mark.parametrize("tool, args, key", _FILING, ids=[row[0] for row in _FILING])
class TestFilingIntoASharedName:
    """The save, move and folder-create tools refuse a path two folders render, too."""

    def test_a_shared_name_is_refused_with_both_ids_and_nothing_is_sent(
        self, stores, tool, args, key
    ):
        _, fstore = stores
        first, second = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
        reply, sent = _filing(tool, {**args, key: "Reports"}, _listing())
        assert (reply, sent) == (_refusal("Reports", first, second), [])

    def test_a_new_folder_under_a_shared_name_is_refused(self, stores, tool, args, key):
        _, fstore = stores
        first, second = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
        reply, sent = _filing(tool, {**args, key: "Reports/new"}, _listing())
        # An id alone would file into "Reports" itself, so the reply says how to go on.
        shared = _refusal("Reports", first, second).removesuffix(_TAIL)
        assert reply.startswith(shared + " — create the rest of the path under the id")
        assert sent == []

    @pytest.mark.parametrize("name", ["L" * 120, "Cafe\u0301"], ids=["over-long", "decomposed"])
    def test_a_name_the_store_keeps_in_another_form_is_refused(self, stores, tool, args, key, name):
        _, fstore = stores
        first, second = fstore.create(name)["id"], fstore.create(name)["id"]
        reply, sent = _filing(tool, {**args, key: name}, _listing())
        assert "2 folders render the same path" in reply and sent == []
        assert first in reply and second in reply

    def test_an_id_a_sole_path_and_a_new_path_are_sent(self, stores, tool, args, key):
        _, fstore = stores
        first, second = fstore.create("Reports")["id"], fstore.create("Reports")["id"]
        fstore.create("2026", parent_id=second)
        for ref in (first, "Reports/2026", "reports/2026/deep", "Elsewhere/new"):
            reply, sent = _filing(tool, {**args, key: ref}, _listing())
            assert len(sent) == 1, (ref, reply)

    def test_a_folder_list_that_cannot_be_read_stops_nothing(self, stores, tool, args, key):
        reply, sent = _filing(tool, {**args, key: "Reports"}, {"error": "gateway is busy"})
        assert len(sent) == 1, reply

"""Chat folders ride a whole-install export and import (`dashboard.folder_portability`)."""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

import pytest

from kiro_crew.dashboard.folder_portability import (
    FolderMergeResult,
    add_missing_folders,
    import_folders,
    live_folder_merge,
    read_archive_folders,
)
from kiro_crew.mcp_dashboard import _chat_folder_siblings
from kiro_crew.portability import apply_import_zip, create_export_zip


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """An install under ``a/home/x`` with two chat folders, one with a project."""
    old_home = tmp_path / "a" / "home" / "x"
    new_home = tmp_path / "b" / "Users" / "x"
    mc = old_home / ".kiro" / "crew"
    mc.mkdir(parents=True)
    new_home.mkdir(parents=True)
    folders = [
        {"id": "f-app", "name": "App", "parent_id": "", "project_dir": str(old_home / "app")},
        {"id": "f-gone", "name": "Gone", "parent_id": "f-app", "project_dir": "/nowhere/here"},
    ]
    (mc / "folders.json").write_text(json.dumps(folders))
    monkeypatch.setenv("HOME", str(old_home))
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    return old_home, new_home


def _export(tmp_path: Path) -> Path:
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(create_export_zip(include_sessions=True)[0])
    return zip_path


def _target(new_home: Path, monkeypatch, existing: list[dict] | None = None) -> Path:
    target = new_home / ".kiro" / "crew"
    target.mkdir(parents=True)
    if existing is not None:
        (target / "folders.json").write_text(json.dumps(existing))
    monkeypatch.setenv("HOME", str(new_home))
    monkeypatch.setenv("KIROCREW_HOME", str(target))
    return target


def test_export_carries_folders_json(homes, tmp_path):
    with zipfile.ZipFile(_export(tmp_path)) as zf:
        assert any(name.endswith("/folders.json") for name in zf.namelist())


@pytest.mark.skipif(sys.platform == "win32", reason="Home relocation is POSIX-only")
@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_import_adds_missing_folders_and_keeps_existing(homes, tmp_path, monkeypatch, mode):
    _old_home, new_home = homes
    zip_path = _export(tmp_path)
    mine = {"id": "f-app", "name": "Mine", "parent_id": ""}
    target = _target(new_home, monkeypatch, existing=[mine])

    summary = apply_import_zip(zip_path, mode=mode)

    rows = {row["id"]: row for row in json.loads((target / "folders.json").read_text())}
    # A folder this install already has is left exactly as it is, in both modes.
    assert rows["f-app"] == mine
    # The archive's other folder arrives, without the old computer's project path.
    assert rows["f-gone"]["name"] == "Gone"
    assert "project_dir" not in rows["f-gone"]
    assert "folders (merged: 1 added, 1 already here)" in summary["items"]


def test_imported_folder_carries_no_project(homes, tmp_path, monkeypatch):
    _old_home, new_home = homes
    zip_path = _export(tmp_path)
    target = _target(new_home, monkeypatch)
    (new_home / "app").mkdir()

    apply_import_zip(zip_path, mode="merge")

    rows = {row["id"]: row for row in json.loads((target / "folders.json").read_text())}
    # A path from the archive is never resolved here, so it is not carried.
    assert set(rows) == {"f-app", "f-gone"}
    assert all("project_dir" not in row for row in rows.values())


def test_add_missing_folders_is_add_only():
    current = [{"id": "a", "name": "here"}]
    changed, result = add_missing_folders(current, [_row("a", "x"), _row("b", "B")])
    assert changed and result.added == {"b"} and result.already_here == 1
    assert current[0] == {"id": "a", "name": "here"}
    assert [row["id"] for row in current] == ["a", "b"]
    assert add_missing_folders(current, [_row("b", "B")])[0] is False


def _row(folder_id: str, name: str, parent_id: str = "") -> dict:
    return {"id": folder_id, "name": name, "parent_id": parent_id}


def test_add_skips_a_name_its_parent_already_holds():
    current = [{"id": "local", "name": "Code channels", "parent_id": ""}]
    _changed, result = add_missing_folders(
        current, [_row("arch", " code CHANNELS "), _row("kid", "Kid", "arch")]
    )
    # One folder of a name per parent, so a channel that finds it by name sees one;
    # the skipped folder's child moves to the top level.
    assert result.added == {"kid"} and result.skipped == 1
    assert next(row for row in current if row["id"] == "kid")["parent_id"] == ""


def test_add_never_nests_into_a_member_home():
    home = {"id": "home", "name": "Mate", "parent_id": "", "mate_home": True, "owner_app": "m"}
    current = [home]
    add_missing_folders(current, [_row("home", "Mate"), _row("in", "In", "home")])
    assert next(row for row in current if row["id"] == "in")["parent_id"] == ""


def test_archive_rows_keep_only_create_fields(tmp_path):
    rows = [
        {
            "id": "f",
            "name": "  F  ",
            "parent_id": "f",
            "mate_home": True,
            "owner_app": "member:x",
            "channel": "slack",
            "created_by_session": "s",
            "steering_dirs": ["/etc"],
            "tags": ["t"],
            "color": "not-a-colour",
            "icon": "text",
            "order": 3,
        },
        {"id": "g", "name": {"nested": 1}},
        {"id": "f", "name": "second f"},
        "not a row",
    ]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    read = read_archive_folders(tmp_path)
    assert read is not None and read[1] == 2
    read = read[0]
    assert isinstance(read[0].pop("created_at"), float)
    assert read == [
        {
            "id": "f",
            "name": "F",
            "collapsed": False,
            "hidden": False,
            "parent_id": "",
            "default_agent": "",
            "default_destination_crew": "",
        }
    ]


def _rows(staged: Path) -> list[dict]:
    read = read_archive_folders(staged)
    assert read is not None
    return read[0]


def test_folders_past_the_cap_are_counted_and_reported(tmp_path):
    from kiro_crew.dashboard.chat_folders_records import MAX_CHAT_FOLDERS

    rows = [_row(f"f{i}", f"F{i}") for i in range(MAX_CHAT_FOLDERS + 1)]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    summary: dict = {"items": []}

    import_folders(tmp_path, summary, lambda incoming: FolderMergeResult(added=frozenset({"x"})))

    assert "folders (skipped: 1 not added)" in summary["items"]
    assert summary["refused_merges"] == ["folders"]


def test_archive_numbers_too_big_for_a_float_are_ignored(tmp_path):
    (tmp_path / "folders.json").write_text(
        '[{"id": "f", "name": "F", "created_at": 1' + "0" * 400 + "}]"
    )
    assert _rows(tmp_path)[0]["created_at"] < 1e10


def test_archive_default_agent_must_be_an_agent_name(tmp_path):
    rows = [
        {"id": "a", "name": "A", "default_agent": " my-agent "},
        {"id": "b", "name": "B", "default_agent": "x" * 65},
    ]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    agents = [row["default_agent"] for row in _rows(tmp_path)]
    assert agents == ["my-agent", ""]


def test_a_parent_loop_is_cut_without_moving_the_row_above_it(tmp_path):
    rows = [_row("d", "D", "a"), _row("a", "A", "b"), _row("b", "B", "a")]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    parents = {row["id"]: row["parent_id"] for row in _rows(tmp_path)}
    assert parents == {"d": "a", "a": "", "b": "a"}


def test_archive_folders_with_nan_are_refused(tmp_path):
    (tmp_path / "folders.json").write_text('[{"id": "f", "name": "F", "order": NaN}]')
    with pytest.raises(ValueError):
        read_archive_folders(tmp_path)


def test_live_merge_goes_through_the_folder_store():
    class _State:
        def __init__(self) -> None:
            self.folders = [{"id": "a", "name": "A", "parent_id": ""}]

        async def mutate_folders(self, mutate):
            _changed, result = mutate(self.folders)
            return result

    state = _State()

    async def run():
        merge = live_folder_merge(state, asyncio.get_running_loop())
        return await asyncio.wait_for(asyncio.to_thread(merge, [_row("b", "B")]), 30)

    result = asyncio.run(run())
    assert result.added == {"b"}
    assert [row["id"] for row in state.folders] == ["a", "b"]


def test_unreadable_archive_folders_are_refused_by_name(homes, tmp_path, monkeypatch):
    _old_home, new_home = homes
    zip_path = tmp_path / "bad.zip"
    with zipfile.ZipFile(_export(tmp_path)) as src, zipfile.ZipFile(zip_path, "w") as dst:
        for info in src.infolist():
            data = b"{}" if info.filename.endswith("/folders.json") else src.read(info)
            dst.writestr(info, data)
    target = _target(new_home, monkeypatch)

    summary = apply_import_zip(zip_path, mode="merge")

    assert "folders" in summary["refused_merges"]
    assert not (target / "folders.json").exists()


def _sidebar(rows: list[dict], parent: str = "") -> list[str]:
    """The names under *parent* in the order the sidebar's Custom sort draws them."""
    return [row["name"] for row in _chat_folder_siblings(rows, parent)]


#: As a drag leaves them: Gamma dragged to the top and Sub-2 above Sub-1. A drag
#: writes only ``order``, so the file keeps the order the folders were created in.
_ARRANGED = [
    {"id": "fa", "name": "Alpha", "parent_id": "", "order": 1},
    {"id": "fb", "name": "Beta", "parent_id": "", "order": 2},
    {"id": "fc", "name": "Gamma", "parent_id": "", "order": 0},
    {"id": "s1", "name": "Sub-1", "parent_id": "fa", "order": 4},
    {"id": "s2", "name": "Sub-2", "parent_id": "fa", "order": 3},
]


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_imported_folders_keep_the_order_the_old_sidebar_drew(tmp_path, monkeypatch, mode):
    source = tmp_path / "source"
    source.mkdir()
    (source / "folders.json").write_text(json.dumps(_ARRANGED))
    monkeypatch.setenv("KIROCREW_HOME", str(source))
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    zip_path = _export(tmp_path)
    mine = {"id": "mine", "name": "Mine", "parent_id": "", "order": 0}
    target = _target(tmp_path / "new", monkeypatch, existing=[mine])

    summary = apply_import_zip(zip_path, mode=mode)

    rows = json.loads((target / "folders.json").read_text())
    assert "folders (merged: 5 added, 0 already here)" in summary["items"]
    # This install's own folder stays as it was, first; the archive's follow it.
    assert rows[0] == mine
    assert _sidebar(_ARRANGED) == ["Gamma", "Alpha", "Beta"]
    assert _sidebar(rows) == ["Mine", "Gamma", "Alpha", "Beta"]
    assert _sidebar(rows, "fa") == ["Sub-2", "Sub-1"]


def test_folders_from_before_order_and_tied_orders_keep_their_name_order(tmp_path):
    rows = [
        {"id": "fz", "name": "zed", "parent_id": ""},
        {"id": "fy", "name": "Yak", "parent_id": "", "order": None},
        {"id": "fx", "name": "Xin", "parent_id": "", "order": "bad"},
        {"id": "fw", "name": "Wok", "parent_id": "", "order": -1},
        {"id": "k2", "name": "b", "parent_id": "fz", "order": 5},
        {"id": "k1", "name": "A", "parent_id": "fz", "order": 5},
    ]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    current: list[dict] = []

    add_missing_folders(current, _rows(tmp_path))

    # Rows saved before folders had an ``order`` (or with one the sidebar reads as 0)
    # are drawn by name, and so are siblings whose ``order`` ties.
    assert _sidebar(rows) == _sidebar(current) == ["Wok", "Xin", "Yak", "zed"]
    assert _sidebar(rows, "fz") == _sidebar(current, "fz") == ["A", "b"]


def test_a_parent_loop_and_the_archive_cap_still_read_in_file_order(tmp_path):
    from kiro_crew.dashboard.chat_folders_records import MAX_CHAT_FOLDERS

    # Sorted before the cut, "b" would be met first and moved to the top level instead.
    loop = [{**_row("a", "A", "b"), "order": 1}, {**_row("b", "B", "a"), "order": 0}]
    (tmp_path / "folders.json").write_text(json.dumps(loop))
    assert {row["id"]: row["parent_id"] for row in _rows(tmp_path)} == {"a": "", "b": "a"}

    # The row past the cap is the last in the file, though the sidebar drew it first.
    many = [_row(f"f{i}", f"F{i}") for i in range(MAX_CHAT_FOLDERS)]
    (tmp_path / "folders.json").write_text(json.dumps([*many, {**_row("x", "X"), "order": -1}]))
    read = read_archive_folders(tmp_path)
    assert read is not None and read[1] == 1
    assert "x" not in {row["id"] for row in read[0]}


def test_the_local_cap_leaves_out_the_folders_the_old_sidebar_drew_last(tmp_path):
    from kiro_crew.dashboard.chat_folders_records import MAX_CHAT_FOLDERS

    rows = [{**_row(i, i.upper()), "order": n} for i, n in (("x", 2), ("y", 0), ("z", 1))]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    current = [_row(f"l{i}", f"L{i}") for i in range(MAX_CHAT_FOLDERS - 2)]

    _changed, result = add_missing_folders(current, _rows(tmp_path))

    assert result.added == {"y", "z"} and result.skipped == 1


def test_the_local_cap_never_keeps_a_subfolder_without_its_folder(tmp_path):
    from kiro_crew.dashboard.chat_folders_records import MAX_CHAT_FOLDERS

    # Work and its subfolders came first; A, B and C were made later and dragged above it.
    rows = [
        {**_row("w", "Work"), "order": 3},
        {**_row("k1", "Kid1", "w"), "order": 0},
        {**_row("k2", "Kid2", "w"), "order": 1},
        *({**_row(i, i.upper()), "order": n} for i, n in (("a", 0), ("b", 1), ("c", 2))),
    ]
    (tmp_path / "folders.json").write_text(json.dumps(rows))
    current = [_row(f"l{i}", f"L{i}") for i in range(MAX_CHAT_FOLDERS - 4)]

    _changed, result = add_missing_folders(current, _rows(tmp_path))

    # The old sidebar drew A, B, C, Work, then Work's two subfolders: those two are left out.
    assert result.added == {"a", "b", "c", "w"} and result.skipped == 2


def test_live_merge_keeps_the_old_sidebar_order_under_a_folder_already_here(tmp_path):
    class _State:
        def __init__(self) -> None:
            self.folders = [
                {"id": "fa", "name": "Mine", "parent_id": "", "order": 0},
                {"id": "kid", "name": "Kid", "parent_id": "fa", "order": 1},
            ]

        async def mutate_folders(self, mutate):
            _changed, result = mutate(self.folders)
            return result

    (tmp_path / "folders.json").write_text(json.dumps(_ARRANGED))
    state = _State()

    async def run():
        merge = live_folder_merge(state, asyncio.get_running_loop())
        return await asyncio.wait_for(asyncio.to_thread(merge, _rows(tmp_path)), 30)

    result = asyncio.run(run())

    assert result.already_here == 1 and state.folders[0]["name"] == "Mine"
    assert _sidebar(state.folders) == ["Mine", "Gamma", "Beta"]
    # The archive's children of a folder this install has come after its own.
    assert _sidebar(state.folders, "fa") == ["Kid", "Sub-2", "Sub-1"]

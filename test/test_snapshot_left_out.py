"""An app's backup goes without the files that cannot be checked, and a Replace loses none."""

from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv

from conftest import requires_symlinks
from kiro_crew import snapshot as snap
from kiro_crew import snapshot_left_out, snapshot_redact, snapshot_restore
from kiro_crew.snapshot_components import CRONS_HOME_FILE
from kiro_crew.testing.synthetic_credentials import github_classic

_TOKEN = github_classic(seed=21)
_PICTURE = b"\x89PNG\r\n\x1a\n\x00\x00"
#: Files a home holds that no redactor can read.
_UNREADABLE = {
    "workspace/pictures/a.png": _PICTURE,
    "workspace/mine.db": b"SQLite format 3\x00broken",
    "uploads/scan.pdf": b"%PDF-1.7\n\xff\xfe\x00",
    "workspace/map.gpkg": b"SQLite format 3\x00\xff",
}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    for name, data in {**_UNREADABLE, "workspace/note.md": f"key {_TOKEN}\n".encode()}.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_bytes(data)
    # No snapshot carries a database's log, so the copy does not name it.
    (home / "workspace/mine.db-wal").write_bytes(b"\x00\xffwal")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


def _copy(tmp_path, components="workspace,uploads"):
    """The copy an app gets of the home in use, and its report."""
    out = tmp_path / "out"
    argv = [str(out), "--components", components, *unpinnable_argv()]
    assert snap.snapshot_main(argv) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    workdir = tmp_path / "work"
    workdir.mkdir()
    return snap.redacted_bundle_copy(bundle, workdir, for_app=True)


@pytest.fixture
def copy(home, tmp_path):
    return _copy(tmp_path)


def _files(archive: Path) -> dict[str, bytes]:
    with tarfile.open(archive) as tf:
        return {
            m.name.split("/", 1)[1]: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()
        }


def _restore(bundle: Path, mode: str = "replace", *more: str) -> int:
    return snap.restore_main([str(bundle), "--mode", mode, "--force", *more, *unpinnable_argv()])


def test_the_copy_says_what_it_goes_without(copy):
    archive, report = copy
    files = _files(archive)

    assert _TOKEN.encode() not in b"".join(files.values()) + "".join(files).encode()
    assert "workspace/note.md" in files
    assert not set(files) & set(_UNREADABLE)
    written = json.loads(files["MANIFEST.json"])["redaction"]
    assert report.left_out.count == len(_UNREADABLE)
    assert written["left_out_names"] == sorted(_UNREADABLE)


def _contents(home: Path) -> dict[str, bytes]:
    return {p.relative_to(home).as_posix(): p.read_bytes() for p in home.rglob("*") if p.is_file()}


def test_a_replace_that_would_lose_a_file_changes_nothing_and_names_it(copy, home, capsys):
    before = _contents(home)

    assert _restore(copy[0]) == 1

    assert _contents(home) == before
    assert not list(home.glob("pre-restore-*"))
    said = capsys.readouterr().out
    # The log beside the database too: no bundle carries it. Not the ``-shm`` that reading
    # the database leaves, which holds no row.
    assert f"goes without {len(_UNREADABLE) + 1} path(s) that this home still has" in said
    assert "workspace/mine.db, workspace/mine.db-wal" in said
    assert "workspace/pictures/a.png" in said and "move all of them out of the home" in said


def test_a_dry_run_gives_the_answer_of_the_replace_and_changes_nothing(
    tmp_path, monkeypatch, capsys
):
    """Also for an agent setting: the Replace puts the live one back, so it stops nothing."""
    setting = "workspace/.kiro/agents/helper.json"
    job = {
        "id": "c1",
        "name": "job",
        "message": "",
        "command": "echo hi",
        "schedule": {"kind": "cron", "cron_expr": "0 9 * * *"},
        "enabled": True,
    }
    hook = {"id": "h1", "name": "hook", "command": "echo hi", "enabled": True}
    # Both hold commands that a restore switches off, in the staged copy only.
    running = {
        CRONS_HOME_FILE: json.dumps({"version": 2, "jobs": [job]}).encode(),
        "hooks.json": json.dumps({"hooks": [hook]}).encode(),
    }
    files = {"workspace/note.md": b"a note\n", "workspace/a.png": _PICTURE, setting: b"\xff"}
    chosen = "workspace,crons,config"
    archive = _copy_of(tmp_path, monkeypatch, {**files, **running}, chosen)
    new = tmp_path / "new"
    for name, data in {"workspace/a.png": b"live", setting: b"live", **running}.items():
        (new / name).parent.mkdir(parents=True, exist_ok=True)
        (new / name).write_bytes(data)
    before = _contents(new)
    audited: list[str] = []
    monkeypatch.setattr(snap, "_audit", lambda event, *_a: audited.append(event))
    assert _restore(archive, "replace", "--dry-run") == 1
    assert audited == []
    assert (
        "1 path(s) that this home still has, a folder with everything in it: workspace/a.png."
        in capsys.readouterr().out
    )
    assert _restore(archive, "merge", "--dry-run") == 0
    assert _contents(new) == before

    (new / "workspace/a.png").unlink()
    del before["workspace/a.png"]
    assert _restore(archive, "replace", "--dry-run") == 0
    assert _contents(new) == before
    assert _restore(archive) == 0
    assert (new / setting).read_bytes() == b"live" and (new / "workspace/note.md").is_file()

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "none"))
    assert _restore(archive, "replace", "--dry-run") == 0
    assert not (tmp_path / "none/workspace").exists()


def test_a_dry_run_of_a_backup_that_misses_nothing_stops_after_its_list(
    tmp_path, monkeypatch, capsys
):
    archive = _copy_of(tmp_path, monkeypatch, {"workspace/note.md": b"a note\n"}, "workspace")

    def late(*_a, **_k):
        pytest.fail("not for this backup")

    monkeypatch.setattr(snap, "_refuse_corrupt_source_databases", late)
    monkeypatch.setattr(snap, "_hold_back_executables", late)
    assert _restore(archive, "replace", "--dry-run") == 0
    assert capsys.readouterr().out.rstrip().endswith("  workspace/note.md")


def test_the_way_out_that_the_refusal_names_and_a_merge(copy, home, tmp_path):
    assert _restore(copy[0], "merge") == 0
    assert all((home / name).read_bytes() == data for name, data in _UNREADABLE.items())
    for name in _UNREADABLE:
        shutil.move(home / name, tmp_path / Path(name).name)
    assert _restore(copy[0]) == 1, "the log of the database is still there"
    shutil.move(home / "workspace/mine.db-wal", tmp_path)

    assert _restore(copy[0]) == 0

    assert (home / "workspace/note.md").read_text(encoding="utf-8").startswith("key [REDACTED")


def _copy_of(tmp_path, monkeypatch, files: dict[str, bytes], components: str) -> Path:
    """The copy an app gets of a home that holds *files*; the home in use is then another one."""
    for name, data in files.items():
        (tmp_path / "old" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "old" / name).write_bytes(data)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "old"))
    archive, _report = _copy(tmp_path, components)
    (tmp_path / "new").mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "new"))
    return archive


_MAP = "workspace/knowledge/map.pdf"
#: What lies among the memory and is none: an agent's own setting, which a restore never
#: installs, and a file manager's own file.
_SETTING = {
    "workspace/knowledge/.claude/settings.json": b"{}",
    "workspace/knowledge/desktop.ini": b"[ViewState]\n",
}


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("picture", [_MAP, "workspace/a.png"])
@pytest.mark.parametrize("setting", [{}, _SETTING])
def test_the_rest_is_restored_when_the_copy_holds_no_memory(
    tmp_path, monkeypatch, capsys, mode, picture, setting
):
    """The copy does not declare a part that it has nothing of: a restore would refuse it all.
    So for a home whose only memory file is left out, and for one that never had any."""
    pdf = _UNREADABLE["uploads/scan.pdf"]
    files = {"workspace/note.md": b"a note\n", picture: pdf, **setting}
    archive = _copy_of(tmp_path, monkeypatch, files, "memory,workspace")
    written = json.loads(_files(archive)["MANIFEST.json"])
    assert list(written["components"]) == ["workspace"]
    assert written["redaction"]["left_out_names"] == [picture]
    assert written["contents"]["workspace_files"] == 1 + len(
        setting
    ), "a file left out is not in the backup"

    assert _restore(archive, mode) == 0
    assert (tmp_path / "new/workspace/note.md").is_file()
    said = capsys.readouterr().out
    assert picture in said and "brings no memory" in said
    assert "Your settings restore normally" in said

    argv = [str(archive), "--mode", mode, "--force", "--components", "memory", *unpinnable_argv()]
    assert snap.restore_main(argv) != 0
    assert "does not contain: memory" in capsys.readouterr().out


def test_a_copy_without_memory_does_not_clear_the_memory_of_this_home(
    tmp_path, monkeypatch, capsys
):
    files = {"workspace/note.md": b"a note\n", "workspace/a.png": _PICTURE, **_SETTING}
    archive = _copy_of(tmp_path, monkeypatch, files, "memory,workspace")
    fact = tmp_path / "new/workspace/knowledge/fact.md"
    fact.parent.mkdir(parents=True)
    fact.write_text("a fact\n", encoding="utf-8")
    before = _contents(tmp_path / "new")

    assert _restore(archive) == 1
    assert _contents(tmp_path / "new") == before
    assert "this home has some in workspace/knowledge." in capsys.readouterr().out

    assert _restore(archive, "merge") == 0
    assert fact.is_file() and (tmp_path / "new/workspace/note.md").is_file()

    # A live agent setting is no memory: the Replace puts it back.
    fact.unlink()
    setting = fact.parent / ".claude/settings.json"
    setting.parent.mkdir()
    setting.write_text("{}", encoding="utf-8")
    assert _restore(archive, "replace", "--dry-run") == 0
    assert _restore(archive) == 0
    assert setting.is_file()


_NEEDS_A_LOCK = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a file it may not read"
)


@_NEEDS_A_LOCK
def test_a_file_that_the_build_could_not_read_is_named_too(home, tmp_path, capsys):
    locked = home / "workspace/locked.txt"
    locked.write_text("a note\n", encoding="utf-8")
    locked.chmod(0)
    archive, report = _copy(tmp_path)
    assert sorted(report.left_out.names) == sorted([*_UNREADABLE, "workspace/locked.txt"])
    for name in _UNREADABLE:
        (home / name).unlink()
    (home / "workspace/mine.db-wal").unlink()
    capsys.readouterr()
    assert _restore(archive, "replace") == 1
    said = capsys.readouterr().out
    assert (
        "1 path(s) that this home still has, a folder with everything in it: workspace/locked.txt."
        in said
    )


@_NEEDS_A_LOCK
def test_a_knowledge_database_that_the_build_could_not_read_refuses_the_copy(home, tmp_path):
    database = home / "workspace/knowledge/knowledge.db"
    database.parent.mkdir()
    database.write_bytes(b"SQLite format 3\x00")
    database.chmod(0)
    with pytest.raises(snap.RedactionFailed, match="workspace/knowledge/knowledge.db"):
        _copy(tmp_path, "memory,workspace")


@_NEEDS_A_LOCK
@pytest.mark.parametrize("folder", ["workspace/knowledge", "memory_stores/work"])
def test_a_locked_folder_that_can_hold_a_product_database_refuses_the_copy(home, tmp_path, folder):
    """Nobody can see whether the database is in there, so the copy does not go out."""
    locked = home / folder
    locked.mkdir(parents=True)
    locked.chmod(0)
    try:
        with pytest.raises(snap.RedactionFailed, match=folder):
            _copy(tmp_path, "memory,workspace")
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize(
    "name", ["workspace/knowledge/Knowledge.DB", "memory_stores/work/Memory.DB"]
)
def test_a_product_database_in_another_case_refuses_the_copy_too(home, tmp_path, name):
    """A disk that ignores case opens it as the live one, so it is no file to leave out."""
    (home / name).parent.mkdir(parents=True)
    (home / name).write_bytes(b"SQLite format 3\x00\xff\xfe")
    with pytest.raises(snap.RedactionFailed, match=name):
        _copy(tmp_path, "memory,workspace")


def test_which_lost_paths_can_hold_a_product_database():
    can = snapshot_redact._can_hold_product_database
    assert all(map(can, ("workspace", "memory_stores", "memory_stores/work/memory.db")))
    assert not any(map(can, ("workspace/shared", "workspace/knowledge/a.pdf", "uploads")))


@_NEEDS_A_LOCK
def test_a_team_list_that_the_build_could_not_read_stays_in_place(home, tmp_path):
    """The copy names it, and the Replace keeps the live one, so it does not stop."""
    teams = home / "crew-teams/teams.json"
    teams.parent.mkdir()
    teams.write_text("{}", encoding="utf-8")
    teams.chmod(0)
    for name in (*_UNREADABLE, "workspace/mine.db-wal"):
        (home / name).unlink()
    archive, report = _copy(tmp_path, "workspace,crew-teams")
    assert report.left_out.names == ["crew-teams/teams.json"]
    teams.chmod(0o600)
    assert _restore(archive, "replace", "--dry-run") == 0
    assert _restore(archive) == 0
    assert teams.read_text(encoding="utf-8") == "{}"


def test_a_folder_that_the_build_could_not_list_is_named_and_stops_a_replace(tmp_path):
    """The build has made the folder in the copy by then, and it stays empty."""
    snap_dir, _live = _trees(tmp_path, ("workspace/shared/a.md",))
    (snap_dir / "workspace/shared").mkdir()
    skipped = [{"reason": "unreadable_entry", "path": "workspace/shared"}]
    (snap_dir / "MANIFEST.json").write_text(json.dumps({"skipped": skipped}), encoding="utf-8")
    with snapshot_redact.for_app_policy():
        report = snapshot_redact.redact_bundle_for_egress(snap_dir)
    assert report.left_out.names == ["workspace/shared"]
    assert "workspace/shared" in _why(tmp_path)


def test_what_the_build_lost_counts_only_when_it_is_missing(tmp_path):
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/copied.db").write_bytes(b"")
    (tmp_path / "crons.json").write_text("{}", encoding="utf-8")
    skipped = [
        {"reason": "unreadable_entry", "path": "workspace/b.txt"},
        {"reason": "too_large", "path": "uploads/a.iso"},
        {"reason": "db_unpinned_source", "path": "workspace/copied.db"},
        {"reason": "unreadable_entry", "path": CRONS_HOME_FILE},
        # A link is never carried, so a copy without it is complete.
        {"reason": "symlink", "path": "workspace/link"},
        "damaged",
    ]
    manifest = tmp_path / "MANIFEST.json"
    manifest.write_text(json.dumps({"skipped": skipped}), encoding="utf-8")
    assert snapshot_left_out.lost_in_staging(tmp_path) == ["uploads/a.iso", "workspace/b.txt"]
    manifest.write_text(json.dumps({"skipped": 7}), encoding="utf-8")
    assert snapshot_left_out.lost_in_staging(tmp_path) == []


def test_the_manifest_counts_no_cache_file_when_nothing_is_left_out(tmp_path):
    for name in ("run.py", "__pycache__/run.cpython-312.pyc"):
        (tmp_path / "workspace" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "workspace" / name).write_bytes(b"pass\n")
    manifest = tmp_path / "MANIFEST.json"
    manifest.write_text(json.dumps({"contents": {"workspace_files": 2}}), encoding="utf-8")
    snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert json.loads(manifest.read_text(encoding="utf-8"))["contents"] == {"workspace_files": 1}


def test_the_manifest_counts_only_what_the_copy_holds(tmp_path):
    """Not a file that is left out, and not the Python cache that the copy drops."""
    for name in ("run.py", "__pycache__/run.cpython-312.pyc"):
        (tmp_path / "workspace" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "workspace" / name).write_bytes(b"pass\n")
    for name in ("workspace/a.png", "plan_memory/b.png", "notifications.jsonl"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b'{"title": "\xff"}\n')
    (tmp_path / "crons.json").write_text(json.dumps({"note": _TOKEN}), encoding="utf-8")
    (tmp_path / "memory_index.db").write_bytes(b"an index")
    counted = {"workspace_files": 3, "plan_memory_files": 1, "notifications_jsonl": 14}
    sizes = {"crons_json": 52, "memory_db": 7, "memory_index_db": 8}
    manifest = {"contents": {**counted, **sizes, "skill_count": 3}}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    with snapshot_redact.for_app_policy():
        snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert json.loads((tmp_path / "MANIFEST.json").read_text(encoding="utf-8"))["contents"] == {
        "workspace_files": 1,
        "plan_memory_files": 0,
        "notifications_jsonl": 0,
        "crons_json": (tmp_path / "crons.json").stat().st_size,
        "memory_db": 0,
        "memory_index_db": 0,
        "skill_count": 3,
    }


def test_a_copy_that_a_restore_would_refuse_for_its_size_is_not_made(tmp_path, monkeypatch):
    """The names of many small files can take more room than the files did."""
    home = tmp_path / "home"
    for n in range(40):
        (home / "workspace").mkdir(parents=True, exist_ok=True)
        (home / f"workspace/{n:02}{'a' * 20}.png").write_bytes(b"\xff")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    assert (
        snap.snapshot_main([str(tmp_path / "out"), "--components", "workspace", *unpinnable_argv()])
        == 0
    )
    bundle = next((tmp_path / "out").glob("*.tar.gz"))
    (tmp_path / "work").mkdir()
    with tarfile.open(bundle) as tf:
        size = sum(member.size for member in tf.getmembers())
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_BYTES", size)
    with pytest.raises(snap.RedactionFailed, match="uncompressed content"):
        snap.redacted_bundle_copy(bundle, tmp_path / "work", for_app=True)


def test_a_memory_database_that_cannot_be_read_still_refuses_the_whole_copy(tmp_path):
    """It is not a file that is left out: the copy never goes on as one without memory."""
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/a.png").write_bytes(_PICTURE)
    (tmp_path / "memory.db").write_bytes(b"SQLite format 3\x00broken")
    manifest = {"components": {"memory": "", "workspace": ""}}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    with snapshot_redact.for_app_policy():
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert json.loads((tmp_path / "MANIFEST.json").read_text(encoding="utf-8")) == manifest


def test_a_copy_with_another_memory_file_still_declares_memory(tmp_path, monkeypatch, capsys):
    files = {_MAP: _UNREADABLE["uploads/scan.pdf"], "workspace/knowledge/a.md": b"a fact\n"}
    archive = _copy_of(tmp_path, monkeypatch, files, "memory,workspace")
    assert sorted(json.loads(_files(archive)["MANIFEST.json"])["components"]) == [
        "memory",
        "workspace",
    ]
    assert _restore(archive) == 0
    assert "brings no memory" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize(
    "only", ["uploads/scan.pdf", "artifacts/one/a.png", "members/bo/a.png", "workspace/a.png"]
)
def test_the_rest_is_restored_when_any_other_part_is_left_empty(tmp_path, monkeypatch, only, mode):
    files = {only: _UNREADABLE["uploads/scan.pdf"], "skills/own/SKILL.md": b"a skill\n"}
    part = only.split("/")[0]
    archive = _copy_of(tmp_path, monkeypatch, files, f"{part},skills")
    assert _restore(archive, mode) == 0
    assert (tmp_path / "new/skills/own/SKILL.md").is_file()


def test_a_replace_on_another_computer_names_what_is_missing(copy, tmp_path, monkeypatch, capsys):
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(other))

    assert _restore(copy[0]) == 0

    assert (other / "workspace/note.md").is_file()
    assert not (other / "workspace/pictures/a.png").exists()
    said = capsys.readouterr().out
    assert f"{len(_UNREADABLE)} path(s) could not be read or checked" in said and "a.png" in said


def test_any_other_copy_is_still_refused(home, tmp_path):
    (tmp_path / "stage").mkdir()
    (tmp_path / "stage" / "a.png").write_bytes(_PICTURE)
    with pytest.raises(snapshot_redact.OpaqueFilesPresent):
        snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")
    assert (tmp_path / "stage" / "a.png").exists()


def test_a_copy_that_cannot_say_what_is_missing_is_refused(tmp_path):
    (tmp_path / "a.png").write_bytes(_PICTURE)
    with snapshot_redact.for_app_policy(), pytest.raises(ValueError, match="every file left out"):
        snapshot_redact.redact_bundle_for_egress(tmp_path)


@requires_symlinks
def test_a_link_is_taken_out_itself(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    kept = tmp_path / "kept.txt"
    kept.write_text("not in the copy", encoding="utf-8")
    (stage / "dangling").symlink_to(stage / "gone")
    (stage / "live").symlink_to(kept)
    left_out = snapshot_left_out.LeftOut()

    snapshot_left_out.take_out(stage, ["dangling", "live"], left_out)

    assert left_out.count == 2 and list(stage.iterdir()) == []
    assert kept.is_file()


def _why(tmp_path: Path, trees: tuple[str, ...] = ("workspace",)) -> str:
    return snapshot_left_out.why_not_replace(tmp_path / "snap", tmp_path / "live", trees)


@pytest.mark.parametrize("redaction", [None, {}, 7, {"redacted": True}])
def test_a_manifest_that_says_nothing_of_missing_files_stops_no_replace(tmp_path, redaction):
    """Any bundle but an app's, and every one made before this."""
    snap_dir, _live = _trees(tmp_path, ("workspace/a.png",))
    (snap_dir / "MANIFEST.json").write_text(json.dumps({"redaction": redaction}), encoding="utf-8")
    assert _why(tmp_path) == ""


@pytest.mark.parametrize("said", [None, 7, "workspace/a.png", {"a": 1}])
def test_a_list_of_names_that_is_none_names_nothing(tmp_path, said):
    (tmp_path / "MANIFEST.json").write_text(
        json.dumps({"redaction": {"left_out_names": said}}), encoding="utf-8"
    )
    assert snapshot_left_out.read_left_out(tmp_path) == []


def test_only_plain_paths_count(tmp_path):
    """A name from an edited manifest never leads out of the home, and none is taken apart that
    no system has."""
    bad = [7, "", ".", "/etc/passwd", "workspace/../a.png", "a//b", "a\0b", "a/" * 20_000 + "b"]
    _say(tmp_path, [*bad, "workspace/a.png"])
    assert snapshot_left_out.read_left_out(tmp_path) == ["workspace/a.png"]


def _say(snap_dir: Path, names: list) -> None:
    """Write the manifest of a copy that goes without *names*."""
    said = {"left_out_names": names}
    (snap_dir / "MANIFEST.json").write_text(json.dumps({"redaction": said}), encoding="utf-8")


def _trees(tmp_path: Path, live_names: tuple[str, ...]) -> tuple[Path, Path]:
    """An extracted copy with an empty workspace, and a home that holds *live_names*."""
    snap_dir, live = tmp_path / "snap", tmp_path / "live"
    (snap_dir / "workspace").mkdir(parents=True)
    for name in live_names:
        (live / name).parent.mkdir(parents=True, exist_ok=True)
        (live / name).write_bytes(name.encode())
    return snap_dir, live


@pytest.mark.parametrize("folder", ["workspace", "memory_stores", "crew-teams"])
def test_only_a_file_in_a_folder_that_is_replaced_counts(tmp_path, folder):
    snap_dir, _live = _trees(tmp_path, (f"{folder}/deep/a.png",))
    _say(snap_dir, [f"{folder}/deep/a.png", f"{folder}/gone.png"])

    assert (
        f"goes without 1 path(s) that this home still has, a folder with everything in it: {folder}/deep/a.png."
        in _why(tmp_path, ("skills", folder))
    )
    assert _why(tmp_path, ("skills", folder[:-1])) == ""


def test_a_folder_in_another_case_counts_where_it_is_the_same_folder(tmp_path):
    snap_dir, live = _trees(tmp_path, ("workspace/knowledge/map.png",))
    _say(snap_dir, ["workspace/Knowledge/map.png"])
    same = os.path.lexists(live / "workspace/Knowledge")
    assert bool(_why(tmp_path, ("workspace/knowledge",))) is same


@requires_symlinks
def test_a_folder_under_two_names_is_one_folder(tmp_path, monkeypatch):
    """What a volume that ignores case answers, on one that does not. The second name is not
    the first in another case, so the test runs on both."""
    snap_dir, live = _trees(tmp_path, ("workspace/knowledge/map.png",))
    (live / "workspace/second").symlink_to(live / "workspace/knowledge", target_is_directory=True)
    _say(snap_dir, ["workspace/second/map.png"])
    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", os.stat)
        why = _why(tmp_path, ("workspace/knowledge",))
    assert "workspace/second/map.png" in why


def test_only_what_the_replace_clears_counts(tmp_path):
    """Not a file beside the team list, not a tree that the bundle does not carry, and not a
    file that the restore has staged to put back."""
    kept = (
        "crew-teams/a.png",
        "members/a.png",
        "uploads/a.png",
        "memory_stores/x/a.png",
        "workspace/.claude/a.png",
    )
    snap_dir, live = _trees(tmp_path, (*kept, "crew-teams/teams.json"))
    (snap_dir / "workspace/.claude").mkdir()
    (snap_dir / "workspace/.claude/a.png").write_bytes(b"live")
    _say(snap_dir, list(kept))
    snapshot_restore._refuse_left_out_files(snap_dir, live, None)

    _say(snap_dir, [*kept, "crew-teams/teams.json"])
    with pytest.raises(snapshot_restore.LeftOutFilesHere, match="1 path.*: crew-teams/teams.json"):
        snapshot_restore._refuse_left_out_files(snap_dir, live, None)


def test_a_file_managers_own_file_stops_no_replace(tmp_path):
    """The system makes it again, on a new computer too, and it is no memory."""
    names = ("workspace/.DS_Store", "workspace/art/Thumbs.db")
    snap_dir, live = _trees(tmp_path, (*names, "workspace/knowledge/.DS_Store"))
    _say(snap_dir, list(names))
    manifest = json.loads((snap_dir / "MANIFEST.json").read_text(encoding="utf-8"))
    manifest["redaction"]["without_memory"] = True
    (snap_dir / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    snapshot_restore._refuse_left_out_files(snap_dir, live, ["workspace"])


def test_a_refused_replace_writes_no_approvals_record(copy, home, monkeypatch):
    """It is written before the Replace, and only when the bundle has a recent project list."""
    from kiro_crew import project_mcp_approvals

    sealed: list[Path] = []
    monkeypatch.setattr(project_mcp_approvals, "seal_without_migration", sealed.append)
    monkeypatch.setattr(snap, "_do_replace", lambda *_a, **_k: pytest.fail("the check came late"))
    assert _restore(copy[0]) == 1
    assert sealed == []


@pytest.mark.parametrize(
    ("left_out", "carried"),
    [("workspace/Logo.png", "workspace/logo.png"), ("workspace/Art/a.png", "workspace/art/a.png")],
)
def test_another_file_of_the_bundle_in_another_case_does_not_stand_for_it(
    tmp_path, left_out, carried
):
    """Where case is ignored, the carried one would replace the live file of the first."""
    snap_dir, _live = _trees(tmp_path, (left_out,))
    (snap_dir / carried).parent.mkdir(exist_ok=True)
    (snap_dir / carried).write_bytes(b"text")
    _say(snap_dir, [left_out])
    assert left_out in _why(tmp_path)


@pytest.mark.parametrize("carried", ["workspace/Knowledge/fact.md", "workspace/knowledge/fact.md/"])
def test_nothing_in_the_bundle_stands_for_live_memory(tmp_path, carried):
    """Not a file in another case, which replaces the live one where case is ignored, and not
    a folder of that name."""
    snap_dir, live = _trees(tmp_path, ("workspace/knowledge/fact.md",))
    path = snap_dir / carried
    (path if carried.endswith("/") else path.parent).mkdir(parents=True)
    if not carried.endswith("/"):
        path.write_bytes(b"text")
    said = {"left_out_names": ["workspace/a.png"], "without_memory": True}
    (snap_dir / "MANIFEST.json").write_text(json.dumps({"redaction": said}), encoding="utf-8")
    with pytest.raises(snapshot_restore.LeftOutFilesHere, match="has some in workspace/knowledge"):
        snapshot_restore._refuse_left_out_files(snap_dir, live, ["workspace"])


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder it cannot enter"
)
def test_a_memory_folder_that_cannot_be_entered_is_left_to_the_replace(tmp_path):
    """It backs up every folder first, and says there what it cannot read."""
    snap_dir, live = _trees(tmp_path, ("workspace/knowledge/a/fact.md",))
    said = {"left_out_names": ["workspace/a.png"], "without_memory": True}
    (snap_dir / "MANIFEST.json").write_text(json.dumps({"redaction": said}), encoding="utf-8")
    (live / "workspace/knowledge/a").chmod(0o600)
    try:
        snapshot_restore._refuse_left_out_files(snap_dir, live, ["workspace"])
    finally:
        (live / "workspace/knowledge/a").chmod(0o700)


@pytest.mark.parametrize(
    ("name", "missed"),
    [
        ("workspace/.claude/settings.json", False),
        ("workspace/art/.Kiro/agents/a.json", False),
        ("workspace-team/.mcp.json", False),
        ("workspace/knowledge/.DS_Store", False),
        ("uploads/Desktop.ini", False),
        # An app's own database.
        ("workspace/photos/thumbs.db", True),
        ("workspace/knowledge/a.md", True),
        ("workspace/CLAUDE.md", True),
        # A restore puts an agent setting back in a workspace only.
        ("memory_stores/research/.mcp.json", True),
        ("uploads/.claude/a.png", True),
    ],
)
def test_what_a_replace_cannot_lose(name, missed):
    assert snapshot_left_out.never_missed(name) is not missed


def test_a_named_stores_only_file_is_memory(tmp_path):
    (tmp_path / "memory_stores/research").mkdir(parents=True)
    (tmp_path / "memory_stores/research/.mcp.json").write_text("{}", encoding="utf-8")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads/a.png").write_bytes(_PICTURE)
    manifest = {"components": {"memory": "", "uploads": ""}}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    with snapshot_redact.for_app_policy():
        snapshot_redact.redact_bundle_for_egress(tmp_path)
    written = json.loads((tmp_path / "MANIFEST.json").read_text(encoding="utf-8"))
    assert "memory" in written["components"] and written["redaction"]["left_out_names"] == [
        "uploads/a.png"
    ]


def test_a_file_that_ends_like_a_log_and_is_in_the_bundle_stops_nothing(tmp_path):
    snap_dir, _live = _trees(tmp_path, ("workspace/travel-journal",))
    (snap_dir / "workspace/travel-journal").write_bytes(b"carried")
    _say(snap_dir, ["workspace/travel"])
    assert _why(tmp_path) == ""


def test_a_name_that_no_file_has_stops_nothing(tmp_path):
    """Half a character: JSON can say it, and no system can be asked for it."""
    _say(_trees(tmp_path, ("workspace/a.md",))[0], ["workspace/\ud800.png"])
    assert _why(tmp_path) == ""


def test_a_folder_that_ends_like_a_log_stops_nothing(tmp_path):
    _say(_trees(tmp_path, ("workspace/map.gpkg-journal/note.md",))[0], ["workspace/map.gpkg"])
    assert _why(tmp_path) == ""


@pytest.mark.parametrize("here", [True, False])
def test_the_longest_name_a_folder_takes_is_looked_up(tmp_path, here):
    """Its log would have a name that no folder takes, which some calls raise on."""
    name = "workspace/" + "a" * 251 + ".png"
    snap_dir, _live = _trees(tmp_path, ("workspace/b.md",))
    if here and not snapshot_left_out.platform_compat.IS_WINDOWS:
        (tmp_path / "live" / name).write_bytes(_PICTURE)
    _say(snap_dir, [name])
    assert ("goes without 1 path(s)" in _why(tmp_path)) is (tmp_path / "live" / name).is_file()


def test_the_refusal_names_twelve_and_counts_the_rest(tmp_path):
    names = tuple(f"workspace/{n:02}.png" for n in range(14))
    snap_dir, _live = _trees(tmp_path, names)
    _say(snap_dir, list(names))
    said = _why(tmp_path)
    assert "goes without 14 path(s)" in said and "11.png (+2 more)" in said and "12.png" not in said


def test_a_name_in_another_case_counts_where_the_file_system_finds_it(tmp_path):
    snap_dir, live = _trees(tmp_path, ("workspace/Photo.png",))
    _say(snap_dir, ["workspace/photo.png"])
    assert bool(_why(tmp_path)) is os.path.lexists(live / "workspace/photo.png")


@pytest.mark.parametrize(
    "name", ["workspace/\\\\host\\share\\x", "\\\\host\\share/x", "C:/x", "workspace/a:b"]
)
def test_a_name_no_windows_file_has_is_never_looked_up_there(tmp_path, monkeypatch, name):
    """Joined to the home it is a share or a drive that the bundle chose."""
    snap_dir, _live = _trees(tmp_path, ("workspace/note.md",))
    _say(snap_dir, [name])
    looked: list[str] = []
    lstat = os.lstat
    with monkeypatch.context() as patch:
        patch.setattr(snapshot_left_out.platform_compat, "IS_WINDOWS", True)
        patch.setattr(os, "lstat", lambda path, **kw: looked.append(str(path)) or lstat(path, **kw))
        why = _why(tmp_path)
    assert why == "" and looked == []


@requires_symlinks
def test_a_link_at_a_named_path_counts_even_when_it_leads_nowhere(tmp_path):
    snap_dir, live = _trees(tmp_path, ("workspace/note.md",))
    (live / "workspace/a.png").symlink_to(tmp_path / "gone")
    _say(snap_dir, ["workspace/a.png"])
    assert "workspace/a.png" in _why(tmp_path)


def test_the_log_beside_a_left_out_database_is_left_out_too(tmp_path):
    snap_dir, _live = _trees(tmp_path, ())
    (snap_dir / "workspace/map.gpkg").write_bytes(b"SQLite format 3\x00\xff")
    (snap_dir / "workspace/map.gpkg-wal").write_bytes(b"")
    left_out = snapshot_left_out.LeftOut()
    snapshot_left_out.take_out(snap_dir, ["workspace/map.gpkg"], left_out)

    assert left_out.names == ["workspace/map.gpkg", "workspace/map.gpkg-wal"]


def test_a_folder_named_like_a_file_managers_file_stops_a_replace(tmp_path):
    snap_dir, live = _trees(tmp_path, ("workspace/photos/Thumbs.db",))
    _say(snap_dir, ["workspace/photos/Thumbs.db"])
    assert _why(tmp_path) == ""
    (live / "workspace/photos/Thumbs.db").unlink()
    (live / "workspace/photos/Thumbs.db").mkdir()
    assert "workspace/photos/Thumbs.db" in _why(tmp_path)


def test_a_log_in_another_spelling_is_not_the_log_of_the_database(tmp_path):
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/travel-journal").write_text("my trip", encoding="utf-8")
    brings = snapshot_left_out._brings
    assert brings(tmp_path, "workspace/travel-journal")
    for other in ("workspace/Travel-journal", "Workspace/travel-journal", "workspace/x/a", "a/b"):
        assert not brings(tmp_path, other)


def test_a_folder_that_is_named_like_a_log_stays(tmp_path):
    (tmp_path / "workspace/e.gpkg-journal").mkdir(parents=True)
    (tmp_path / "workspace/e.gpkg-journal/note.md").write_text("a note\n", encoding="utf-8")
    (tmp_path / "workspace/e.gpkg").write_bytes(b"SQLite format 3\x00\xff")
    (tmp_path / "MANIFEST.json").write_text("{}", encoding="utf-8")
    with snapshot_redact.for_app_policy():
        report = snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert report.left_out.names == ["workspace/e.gpkg"]
    assert (tmp_path / "workspace/e.gpkg-journal/note.md").is_file()


def test_a_name_that_only_looks_like_a_key_as_json_writes_it_is_named_masked(tmp_path):
    """The manifest would hide it, and then not say every file that is missing."""
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace/token=\u622a\u56fe.png").write_bytes(_PICTURE)
    (tmp_path / "MANIFEST.json").write_text("{}", encoding="utf-8")
    with snapshot_redact.for_app_policy():
        with pytest.raises(snapshot_redact.CredentialInPath, match="workspace/token=") as found:
            snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert not re.search(r"\u622a|\\u622a|png", str(found.value))
    assert len(list((tmp_path / "workspace").iterdir())) == 1


def test_a_name_that_is_not_utf8_can_be_printed():
    assert snap._safe_name(os.fsdecode(b"caf") + "\udce9.png").encode("utf-8") == b"caf\\udce9.png"


def test_a_file_past_the_read_limit_is_left_out_of_an_apps_copy_only(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot_redact, "_MAX_REDACTABLE_TEXT_BYTES", 8)
    (tmp_path / "big.txt").write_text("more than eight", encoding="utf-8")
    with pytest.raises(snapshot_redact._FileUnreadable):
        snapshot_redact.redact_bundle_for_egress(tmp_path)
    (tmp_path / "MANIFEST.json").write_text("{}", encoding="utf-8")
    with snapshot_redact.for_app_policy():
        report = snapshot_redact.redact_bundle_for_egress(tmp_path)
    assert report.left_out.names == ["big.txt"]


@pytest.mark.parametrize("folder", [True, False])
def test_a_key_in_a_name_refuses_the_whole_copy_and_is_not_shown(home, tmp_path, folder):
    """With a picture beside it too: nothing is delivered. The message is masked already."""
    name = f"workspace/{_TOKEN}/b.md" if folder else f"workspace/{_TOKEN}.txt"
    (home / name).parent.mkdir(exist_ok=True)
    (home / name).write_text("plain", encoding="utf-8")

    with pytest.raises(snap.RedactionFailed) as refused:
        _copy(tmp_path)

    assert _TOKEN not in str(refused.value) and "workspace/[REDACTED" in str(refused.value)
    assert "Rename them" in str(refused.value) and refused.value.__suppress_context__
    assert list((tmp_path / "work").glob("*.tar.gz")) == []


def test_a_name_that_only_a_companions_rule_finds_is_masked_too(tmp_path, monkeypatch):
    """The rule is for the end of a path, so it finds the folder and no file below it. Each
    path is masked by itself, as it was found: in a longer text the rule finds nothing."""
    import kiro_crew.apps.app_redaction as app_redaction

    (tmp_path / "workspace/acme-7").mkdir(parents=True)
    (tmp_path / "workspace/acme-7/note.md").write_text(f"key {_TOKEN}\n", encoding="utf-8")
    # Its own name is found too, and its path shows the folder's.
    (tmp_path / f"workspace/acme-7/{_TOKEN}/deep").mkdir(parents=True)
    (tmp_path / f"workspace/acme-7/{_TOKEN}.txt").write_text("plain", encoding="utf-8")
    # A store below it that cannot be cleaned would be refused by its full path.
    (tmp_path / "memory_stores/acme-7").mkdir(parents=True)
    (tmp_path / "memory_stores/acme-7/memory.db").write_bytes(b"SQLite format 3\x00broken")
    # And so would a file that cannot be read.
    read_text = Path.read_text

    def unreadable(path: Path, *args, **kwargs) -> str:
        if path.name == "note.md":
            raise PermissionError(13, "Permission denied", str(path))
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    (tmp_path / "workspace/cat.png").write_bytes(_PICTURE)
    (tmp_path / "MANIFEST.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        app_redaction, "redacted_for_app", lambda text: re.sub(r"acme-\d$", "[hidden]", text)
    )

    with snapshot_redact.for_app_policy(), pytest.raises(snapshot_redact.CredentialInPath) as found:
        snapshot_redact.redact_bundle_for_egress(tmp_path)

    assert found.value.paths == ["memory_stores/[hidden]", "workspace/[hidden]"]
    assert (tmp_path / "workspace/cat.png").exists(), "nothing is taken out of a refused copy"


def test_no_more_names_count_than_an_archive_has_members(tmp_path, monkeypatch):
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 2)
    _say(tmp_path, ["workspace/a.png", "workspace/b.png", "workspace/c.png"])
    assert snapshot_left_out.read_left_out(tmp_path) == ["workspace/a.png", "workspace/b.png"]

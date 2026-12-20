"""The live memory layout changes, but a local archive's names and scope do not."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import member_memory_backup, memory_backup, portability, snapshot
from kiro_crew.archive_layout import ArchiveLayoutError
from kiro_crew.portability_stream import _measure_nonsession_footprint

_WORKSPACE_SHADOWS = (
    "workspace/lessons.jsonl",
    "workspace/memory_index.db",
    "workspace/memory_index.db-wal",
    "workspace/memory_index.db-shm",
    "workspace/memory_index.db-journal",
)


def _write(root: Path, name: str, data: str) -> None:
    path = root / name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


@pytest.fixture
def split(tmp_path, monkeypatch):
    home = tmp_path / "crew"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    parent = home / "memory-generation"
    parent.mkdir(mode=0o700)
    generation = parent / "active"
    generation.mkdir(mode=0o700)
    for root, mark in ((home, "old"), (generation, "active")):
        for name in ("memory.db", "memory_index.db"):
            with closing(sqlite3.connect(root / name)) as db:
                db.execute("CREATE TABLE marker (value TEXT)")
                db.execute("INSERT INTO marker VALUES (?)", (mark,))
                db.commit()
        _write(root, "config.json", json.dumps({"agent": {"default_agent": mark}}))
        _write(root, "config.local.json", mark)
        _write(root, "workspace/memory/preferences.md", mark)
        _write(root, "workspace/knowledge/book.txt", mark)
        _write(root, "workspace/other.txt", mark)
        _write(root, "memory_stores/team/lessons.jsonl", mark)
        _write(root, "memory_stores/.member-api-key", "private")
        _write(root, "vault/example", "private")
    # Neither unpublished staging nor the permanent parent is a source tree.
    _write(parent / "pending", "workspace/memory/pending-only.md", "pending synthetic marker")
    _write(parent, "workspace/memory/parent-only.md", "parent synthetic marker")
    _write(home, "workspace/memory/retired.md", "never archived")
    _write(home, "memory_stores/retired/lessons.jsonl", "never archived")
    for name in _WORKSPACE_SHADOWS:
        _write(home, name, "retired, never archived")
    _write(home, "workspace/project/lessons.jsonl", "unrelated user file")
    return home


def _verify(entries, tmp_path, *, memory_only):
    assert set(_WORKSPACE_SHADOWS).isdisjoint(entries)
    assert {
        "workspace/memory/retired.md",
        "workspace/memory/pending-only.md",
        "workspace/memory/parent-only.md",
    }.isdisjoint(entries)
    assert "memory_stores/retired/lessons.jsonl" not in entries
    assert not any(k.startswith(("memory-generation/", "vault/")) for k in entries)
    assert "memory_stores/.member-api-key" not in entries
    assert entries["workspace/memory/preferences.md"] == b"active"
    assert entries["workspace/knowledge/book.txt"] == b"old"
    assert entries["memory_stores/team/lessons.jsonl"] == b"active"
    for name in ("memory.db", "memory_index.db"):
        local = tmp_path / name
        local.write_bytes(entries[name])
        with closing(sqlite3.connect(local)) as db:
            assert db.execute("SELECT value FROM marker").fetchall() == [("active",)]
    if memory_only:
        assert {"config.json", "config.local.json", "workspace/other.txt"}.isdisjoint(entries)
    else:
        assert entries["workspace/project/lessons.jsonl"] == b"unrelated user file"
        assert entries["workspace/other.txt"] == b"old"
        assert entries["config.local.json"] == b"old"
        assert json.loads(entries["config.json"])["agent"]["default_agent"] == "active"


@pytest.mark.parametrize("memory_only", [False, True])
def test_snapshot_stages_canonical_components_once(split, tmp_path, memory_only):
    archive = snapshot._build_snapshot(
        split,
        tmp_path / "out",
        "test",
        selected=["memory"] if memory_only else ["memory", "config", "workspace"],
        allow_unpinned=True,
        scratch_dir=tmp_path,
    )
    with tarfile.open(archive) as bundle:
        members = [m for m in bundle if m.isfile()]
        entries = {m.name.split("/", 1)[1]: bundle.extractfile(m).read() for m in members}
        assert len(entries) == len(members)
    _verify(entries, tmp_path, memory_only=memory_only)
    assert not (split / "memory_stores/.member-backups").exists()


@pytest.mark.parametrize("memory_only", [False, True])
def test_zip_plan_and_writer_read_same_canonical_entries(split, tmp_path, memory_only):
    raw, manifest = portability.create_export_zip(memory_only=memory_only)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = {name.split("/", 1)[1]: bundle.read(name) for name in bundle.namelist()}
        assert len(entries) == len(bundle.namelist())
    _verify(entries, tmp_path, memory_only=memory_only)
    assert manifest["contents"]["workspace_files"] == (2 if memory_only else 4)
    assert manifest["contents"]["memory_store_count"] == 1
    entries.pop("MANIFEST.json")
    assert _measure_nonsession_footprint(
        str(split), memory_only=memory_only, include_agent_templates=False
    ) == (len(entries), sum(map(len, entries.values())))
    assert not (split / "memory_stores/.member-backups").exists()
    assert portability.unbundled_agent_templates() == (["active"], 0)


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_archive_writers_refuse_split_destination_before_install(split, tmp_path, mode):
    path = tmp_path / "incoming.zip"
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("data/MANIFEST.json", "{}")
    with pytest.raises(ArchiveLayoutError, match="active memory generation"):
        portability.apply_import_zip(path, mode=mode)
    copy = snapshot._do_replace if mode == "replace" else snapshot._do_merge
    with pytest.raises(snapshot.UnsafeComponentRoot, match="active memory generation"):
        copy(tmp_path, split, ["workspace"])
    assert not list(split.glob("pre-restore-*"))
    assert (split / "config.local.json").read_text() == "old"
    assert (split / "memory-generation/active/config.local.json").read_text() == "active"


@pytest.mark.skipif(os.name != "posix", reason="only POSIX hosts admit a generation writer")
def test_import_without_posix_writer_lock_refuses_before_staging(tmp_path, monkeypatch):
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    path = tmp_path / "incoming.zip"
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("data/MANIFEST.json", "{}")
        bundle.writestr("data/workspace/memory/note.md", "incoming")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with pytest.raises(ArchiveLayoutError, match="lock.*O_NOFOLLOW"):
        portability.apply_import_zip(path, mode="merge")
    assert list(home.iterdir()) == []


def test_retained_store_paths_refuse_before_creating_backups(split, tmp_path):
    with pytest.raises(ArchiveLayoutError, match="retired"):
        memory_backup.backup_store(split / "memory.db")
    with pytest.raises(ArchiveLayoutError, match="retired"):
        member_memory_backup.backup_directory(split / "memory_stores/team/memory.db")
    alias = tmp_path / "data-link"
    alias.symlink_to(split, target_is_directory=True)
    with pytest.raises(ArchiveLayoutError, match="retired"):
        memory_backup.backup_store(alias / "memory.db")
    assert not (split / "backups").exists()
    assert not (split / "memory_stores/.member-backups").exists()


def test_workspace_only_uses_generation_without_falling_back(split, tmp_path):
    (split / "memory-generation/active/workspace/memory/preferences.md").unlink()
    archive = snapshot._build_snapshot(
        split,
        tmp_path / "out",
        "test",
        selected=["workspace"],
        allow_unpinned=True,
        scratch_dir=tmp_path,
    )
    with tarfile.open(archive) as bundle:
        names = set(bundle.getnames())
    assert "test/workspace/memory/retired.md" not in names
    assert "test/workspace/memory/preferences.md" not in names
    assert "test/workspace/other.txt" in names
    assert "test/memory.db" not in names


def test_sandbox_empty_parent_refuses_all_backup_readers(tmp_path, monkeypatch):
    from kiro_crew.sandbox_launch_mark import SANDBOX_MARKER

    home = tmp_path / "crew"
    parent = home / "memory-generation"
    parent.mkdir(parents=True, mode=0o700)
    _write(home, "workspace/memory/stale.md", "retired view")
    _write(home, "memory.db", "not a database")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    plan = portability.plan_export(memory_only=True)
    monkeypatch.setenv(SANDBOX_MARKER, "1")
    reads = (
        lambda: portability.plan_export(memory_only=True),
        lambda: portability.create_export_zip(memory_only=True),
        lambda: portability.stream_export_zip(io.BytesIO().write, plan),
        lambda: snapshot._estimate_selected_bytes(home, ["memory"]),
        lambda: snapshot._build_snapshot(
            home, tmp_path / "out", "backup", selected=["memory"], scratch_dir=tmp_path
        ),
        lambda: memory_backup.backup_store(home / "memory.db"),
        lambda: member_memory_backup.backup_store(home / "memory_stores/team/memory.db"),
        lambda: memory_backup.back_up_all_stores(),
    )
    for read in reads:
        with pytest.raises(ArchiveLayoutError, match="sandbox"):
            read()
    assert not (tmp_path / "out").exists()
    assert not (home / "backups").exists()
    assert not (home / "memory_stores/.member-backups").exists()
    assert list(parent.iterdir()) == []


def test_host_with_empty_parent_still_backs_up_legacy_memory(tmp_path, monkeypatch):
    home = tmp_path / "crew"
    parent = home / "memory-generation"
    parent.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _write(home, "workspace/memory/legacy.md", "legacy host")
    raw, _ = portability.create_export_zip(memory_only=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        (name,) = (n for n in bundle.namelist() if n.endswith("/workspace/memory/legacy.md"))
        assert bundle.read(name) == b"legacy host"
    archive = snapshot._build_snapshot(
        home,
        tmp_path / "out",
        "legacy",
        selected=["memory"],
        scratch_dir=tmp_path,
        allow_unpinned=True,
    )
    with tarfile.open(archive) as bundle:
        assert bundle.extractfile("legacy/workspace/memory/legacy.md").read() == b"legacy host"
    assert list(parent.iterdir()) == []


def test_explicit_pending_database_is_not_a_custom_store(split, tmp_path):
    pending = split / "memory-generation/pending"
    db = pending / "memory.db"
    _write(pending, "memory.db", "unpublished fixture")
    alias = tmp_path / "stage-alias"
    alias.symlink_to(pending, target_is_directory=True)
    for path in (db, alias / "memory.db"):
        with pytest.raises(ArchiveLayoutError, match="active memory generation"):
            memory_backup.backup_store(path)
        with pytest.raises(ArchiveLayoutError, match="active memory generation"):
            memory_backup.list_backups(path)
    assert not (pending / "backups").exists()


def test_non_store_under_active_is_not_a_custom_database(split):
    db = split / "memory-generation/active/vault/other.db"
    _write(db.parent, db.name, "unselected fixture")
    with pytest.raises(ArchiveLayoutError, match="unrecognized generation store path"):
        memory_backup.backup_store(db)
    assert not (db.parent / "backups").exists()


def test_direct_backup_names_do_not_include_the_generation(split):
    active = split / "memory-generation/active"
    db = active / "memory.db"
    backup = memory_backup.backup_store(db)
    assert backup.parent == active / "backups"
    assert backup.name.startswith("memory.") and backup.suffix == ".db"
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("SELECT value FROM marker").fetchall() == [("active",)]
    assert (
        member_memory_backup.backup_directory(active / "memory_stores/team/memory.db")
        == active / "memory_stores/.member-backups/team"
    )
    assert not (split / "backups").exists()


def test_active_backup_directory_cannot_redirect_to_pending(split):
    parent = split / "memory-generation"
    active = parent / "active"
    (active / "backups").symlink_to(parent / "pending", target_is_directory=True)
    with pytest.raises(ArchiveLayoutError, match="backup directory is redirected"):
        memory_backup.backup_store(active / "memory.db")
    assert not list((parent / "pending").glob("memory.*.db"))


def test_generation_config_alias_cannot_enter_export_or_template_notice(split, tmp_path):
    config = split / "memory-generation/active/config.json"
    config.unlink()
    decoy = tmp_path / "placeholder.json"
    decoy.write_text('{"agent":{"default_agent":"not-ours"}}', encoding="utf-8")
    os.link(decoy, config)
    with zipfile.ZipFile(io.BytesIO(portability.create_export_zip()[0])) as bundle:
        assert all(not n.endswith("/config.json") for n in bundle.namelist())
    assert portability.unbundled_agent_templates() == ([], 0)


@pytest.mark.parametrize("selected", [["memory"], ["workspace"], None])
def test_snapshot_refuses_unrestorable_global_lessons(split, tmp_path, selected):
    _write(split / "memory-generation/active", "lessons.jsonl", "active lesson")
    with pytest.raises(ArchiveLayoutError, match=r"global lessons\.jsonl"):
        snapshot._build_snapshot(
            split, tmp_path / "out", "test", selected=selected, scratch_dir=tmp_path
        )
    assert not (tmp_path / "out").exists()


def test_config_only_snapshot_still_works_with_global_lessons(split, tmp_path):
    _write(split / "memory-generation/active", "lessons.jsonl", "active lesson")
    archive = snapshot._build_snapshot(
        split,
        tmp_path / "out",
        "test",
        selected=["config"],
        scratch_dir=tmp_path,
        allow_unpinned=True,
    )
    with tarfile.open(archive) as bundle:
        assert "test/config.json" in bundle.getnames()
        assert "test/lessons.jsonl" not in bundle.getnames()


@pytest.mark.parametrize("memory_only", [False, True])
def test_all_zip_paths_refuse_unrestorable_global_lessons(split, memory_only):
    plan = portability.plan_export(memory_only=memory_only)
    _write(split / "memory-generation/active", "lessons.jsonl", "active lesson")
    with pytest.raises(ArchiveLayoutError, match=r"global lessons\.jsonl"):
        portability.plan_export(memory_only=memory_only)
    with pytest.raises(ArchiveLayoutError, match=r"global lessons\.jsonl"):
        portability.create_export_zip(memory_only=memory_only)
    with pytest.raises(ArchiveLayoutError, match=r"global lessons\.jsonl"):
        portability.stream_export_zip(io.BytesIO().write, plan)


def test_snapshot_estimate_excludes_only_retired_workspace_names(split):
    before = snapshot._estimate_selected_bytes(split, ["workspace"])
    for name in _WORKSPACE_SHADOWS:
        _write(split, name, "ignored")
    assert snapshot._estimate_selected_bytes(split, ["workspace"]) == before


def test_snapshot_entry_refusal_counts_generation_documents_by_staged_name(split, monkeypatch):
    active = split / "memory-generation/active"
    for day in range(1, 31):
        _write(active, f"workspace/memory/history/2000-01-{day:02d}.md", "active")
        _write(split, f"workspace/memory/history/1999-01-{day:02d}.md", "never archived")
    monkeypatch.setattr(snapshot, "_MAX_ARCHIVE_MEMBERS", 20)

    with pytest.raises(snapshot._ArchiveTooLarge) as refused:
        snapshot._estimate_selected_bytes(split, ["workspace"])

    # The folder is named as the bundle stages it and counts the active documents only:
    # its history folder, preferences.md and the 30 active days.
    message = str(refused.value)
    assert "(40 entries; most in workspace/memory (32)," in message, message
    assert "memory-generation" not in message, message


def test_global_lesson_symlink_is_not_treated_as_absent(split, tmp_path):
    (split / "memory-generation/active/lessons.jsonl").symlink_to(tmp_path / "missing")
    with pytest.raises(ArchiveLayoutError, match=r"global lessons\.jsonl"):
        portability.plan_export()

"""A snapshot's entry-count refusal names the folders that hold the entries.

The byte bound's refusal names the largest entry, and the import's size refusal names the
biggest folders. The entry bound named none, so a person whose workspace crossed it had to
hunt for the folder, and was not told that a package install or a tool cache among them is
safe to delete.

The size estimate's walk gives the same refusal before staging copies anything. It leaves
out the entries staging's screens drop, so they do not push a selection over the bound, and
the check after staging stays the final one.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv
from test_snapshot import _setup_fake_kirocrew

from kiro_crew import snapshot as snap
from kiro_crew import snapshot_build
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.links import make_dir_link


def _fill(folder: Path, count: int, stem: str = "o") -> None:
    folder.mkdir(parents=True)
    for i in range(count):
        (folder / f"{stem}{i}").write_text(stem)


def _refusal(stage: Path) -> snap._ArchiveTooLarge:
    with pytest.raises(snap._ArchiveTooLarge) as caught:
        snap._refuse_oversized_tree(stage)
    return caught.value


def test_the_refusal_names_the_biggest_folders_and_the_rebuildable_ones(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    _fill(stage / "workspace" / "t" / "build", 30)
    # A named workspace is a code checkout too; its install is named as rebuildable.
    _fill(stage / "workspace-site" / "app" / "node_modules", 12, "m")
    _fill(stage / "skills" / "s", 1)
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 20)

    refusal = _refusal(stage)

    message = str(refusal)
    assert refusal.kind == "entries"
    assert "more than 20 entries" in message, message
    assert "workspace/t (31)" in message, message
    assert "workspace-site/app/node_modules (12)" in message, message
    assert "rebuild" in message, message
    # Largest first: the build output outnumbers the install.
    assert message.index("workspace/t") < message.index("workspace-site/app"), message


def test_no_rebuildable_folder_is_claimed_where_there_is_none(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    _fill(stage / "workspace" / "t" / "build", 30)
    # Outside a workspace tree the name is the person's own data, not a package install.
    _fill(stage / "skills" / "node_modules", 2)
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 20)

    message = str(_refusal(stage))

    assert "workspace/t" in message, message
    assert "rebuild" not in message, message


def test_the_snapshot_command_prints_the_folders(tmp_path, monkeypatch, capsys):
    home = tmp_path / "src"
    _setup_fake_kirocrew(home)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _fill(home / "workspace" / "t" / "build", 60)
    _fill(home / "workspace" / "t" / "app" / "node_modules", 30, "m")
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 40)
    out = tmp_path / "out"

    rc = snap.snapshot_main([str(out)] + unpinnable_argv())

    printed = capsys.readouterr().out
    assert rc == 1, printed
    assert "workspace/t (" in printed, printed
    assert "workspace/t/app/node_modules (30)" in printed, printed
    assert "safe" in printed, printed
    assert "--components" in printed and "--max-archive-gib" not in printed, printed
    assert not list(out.glob("kirocrew-snapshot-*")), printed


def test_the_refusal_comes_before_any_staging_copy(tmp_path, monkeypatch, capsys):
    home = tmp_path / "src"
    _setup_fake_kirocrew(home)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _fill(home / "workspace" / "t" / "app" / "node_modules", 60, "m")
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 40)
    copied: list[Path] = []
    real = snap._copytree_safe

    def _spy(src, dst, **kwargs):
        copied.append(src)
        return real(src, dst, **kwargs)

    monkeypatch.setattr(snap, "_copytree_safe", _spy)
    out = tmp_path / "out"

    rc = snap.snapshot_main([str(out)] + unpinnable_argv())

    printed = capsys.readouterr().out
    assert rc == 1, printed
    assert "more than 40 entries" in printed, printed
    assert "workspace/t/app/node_modules (60)" in printed, printed
    assert "--components" in printed and "--max-archive-gib" not in printed, printed
    assert copied == [], f"staging copied {copied} before the refusal"
    assert not list(out.glob("kirocrew-snapshot-*")), printed


def test_entries_staging_drops_do_not_push_a_selection_over_the_bound(tmp_path, monkeypatch):
    home = tmp_path / "src"
    _setup_fake_kirocrew(home)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    workspace = home / "workspace"
    # Each of these is left out by staging: SQLite sidecars and `hygiene_data` by
    # `_staging_ignore`, and both names of a hardlinked file by the copy's link screen.
    for i in range(20):
        (workspace / f"s{i}.db-wal").write_text("w")
        (workspace / "hygiene_data" / f"h{i}").write_text("h")
    _fill(workspace / "linked", 10, "a")
    for i in range(10):
        os.link(workspace / "linked" / f"a{i}", workspace / "linked" / f"b{i}")
    argv = ["--components", "workspace", *unpinnable_argv()]
    staged: list[int] = []
    real = snapshot_build._refuse_oversized_tree

    def _measure(stage: Path, *, max_bytes: int | None = None) -> None:
        staged.append(1 + sum(len(d) + len(f) for _, d, f in os.walk(stage)))
        real(stage, max_bytes=max_bytes)

    monkeypatch.setattr(snapshot_build, "_refuse_oversized_tree", _measure)
    assert snap.snapshot_main([str(tmp_path / "first")] + argv) == 0
    walked = 1 + sum(
        1 + sum(len(d) + len(f) for _, d, f in os.walk(home / tree))
        for tree in snap.COMPONENTS["workspace"].trees
    )
    # The bound sits at what staging carries, below what a raw walk of the tree finds.
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", staged[0])
    assert walked > staged[0], (walked, staged)

    out = tmp_path / "second"
    assert snap.snapshot_main([str(out)] + argv) == 0
    assert len(list(out.glob("kirocrew-*.tar.gz"))) == 1


def test_a_tree_behind_a_linked_folder_gets_the_root_refusal_not_the_count(
    tmp_path, monkeypatch, capsys
):
    home = tmp_path / "src"
    _setup_fake_kirocrew(home)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    # `workspace/memory` is not a link itself; the folder above it is.
    elsewhere = tmp_path / "elsewhere"
    rename_with_retry(home / "workspace", elsewhere)
    _fill(elsewhere / "memory" / "notes", 60)
    make_dir_link(home / "workspace", elsewhere)
    monkeypatch.setattr(snap, "_MAX_ARCHIVE_MEMBERS", 40)
    out = tmp_path / "out"

    rc = snap.snapshot_main([str(out), "--components", "memory", *unpinnable_argv()])

    printed = capsys.readouterr().out
    assert rc == 1, printed
    assert "more than 40 entries" not in printed, printed
    assert "does not resolve inside the data home" in printed, printed
    assert not list(out.glob("kirocrew-*")), printed

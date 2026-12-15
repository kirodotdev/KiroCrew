"""A snapshot's entry-count refusal names the folders that hold the entries.

The byte bound's refusal names the largest entry, and the import's size refusal names the
biggest folders. The entry bound named none, so a person whose workspace crossed it had to
hunt for the folder, and was not told that a package install or a tool cache among them is
safe to delete.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv
from test_snapshot import _setup_fake_kirocrew

from kiro_crew import snapshot as snap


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

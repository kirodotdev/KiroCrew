"""Two declared steering roots that overlap deliver each document once and say nothing false.

A folder chain can declare a directory and, further down, one of its subdirectories.
The outer root's walk already emits every file of the inner one, so the inner root's
walk meets documents the section holds. They are not "not examined" past the document
ceiling and need no second screen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import folder_steering
from kiro_crew.folder_steering import _MAX_FOLDER_STEERING_DOCUMENTS, collect_folder_steering

pytestmark = pytest.mark.skipif(
    not folder_steering.pinned_fs.supports_pinned_tree_walk(),
    reason="folder steering refuses to walk by name on this platform",
)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return home


def _tree(tmp_path: Path, top: int, nested: int) -> tuple[Path, Path]:
    outer = tmp_path / "org"
    inner = outer / "team"
    inner.mkdir(parents=True)
    for i in range(top):
        (outer / f"a{i:03d}.md").write_text(f"rule {i}\n", encoding="utf-8")
    for i in range(nested):
        (inner / f"t{i}.md").write_text(f"team rule {i}\n", encoding="utf-8")
    return outer, inner


def test_documents_the_outer_root_delivered_are_not_reported_unexamined(tmp_path):
    outer, inner = _tree(tmp_path, _MAX_FOLDER_STEERING_DOCUMENTS - 3, 3)
    docs = collect_folder_steering([str(outer), str(inner)], project=None, home=_home(tmp_path))
    assert len(docs) == _MAX_FOLDER_STEERING_DOCUMENTS
    assert docs.omissions == []


def test_only_files_past_the_ceiling_are_counted_once_per_root(tmp_path):
    outer, inner = _tree(tmp_path, _MAX_FOLDER_STEERING_DOCUMENTS - 3, 3)
    (outer / "zz_late.md").write_text("late\n", encoding="utf-8")
    (inner / "t9.md").write_text("late team\n", encoding="utf-8")
    docs = collect_folder_steering([str(outer), str(inner)], project=None, home=_home(tmp_path))
    counts = {Path(o.root).name: o.count for o in docs.omissions if o.kind == "documents"}
    assert counts == {"org": 2, "team": 2}


def test_a_nested_root_is_not_screened_again_for_documents_already_held(tmp_path, monkeypatch):
    outer, inner = _tree(tmp_path, 4, 3)
    screened: list[str] = []
    real = folder_steering.validate_file_path

    def counting(path: str):
        screened.append(path)
        return real(path)

    monkeypatch.setattr(folder_steering, "validate_file_path", counting)
    docs = collect_folder_steering([str(outer), str(inner)], project=None, home=_home(tmp_path))
    assert len(docs) == 7
    assert [Path(p).name for p in screened if p.endswith(".md")].count("t0.md") == 1

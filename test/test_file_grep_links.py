"""The python file-grep walk and the document walk do not enter a linked folder.

``os.walk`` leaves a symlinked folder alone but enters a Windows directory junction:
``os.path.islink`` is False for one. Both walks ask
``platform_compat.is_link_or_junction`` about each folder before they enter it, so a
junction inside the searched root does not lead the search out of it.
"""

from __future__ import annotations

import os
from pathlib import Path

from ooxml_fixtures import write_docx

from kiro_crew.dashboard.handlers import files as f
from kiro_crew.testing.links import make_dir_link

_PLAIN = ["plain.txt", "plain.docx"]


def _fill(folder: Path, stem: str) -> None:
    folder.mkdir()
    (folder / f"{stem}.txt").write_text("the WIDGET plan\n", encoding="utf-8")
    write_docx(str(folder / f"{stem}.docx"), "<w:p><w:r><w:t>the WIDGET plan</w:t></w:r></w:p>")


def _found(root: Path) -> list[str]:
    """What the text walk and then the document walk report, relative to *root*, in order."""
    deadline = f.time.monotonic() + 30
    text, truncated = f._grep_python(str(root), "WIDGET", deadline)
    docs, skipped, doc_truncated = f._grep_docs(str(root), "WIDGET", deadline, len(text))
    assert (truncated, skipped, doc_truncated) == (False, 0, False)
    return [Path(hit["file"]).relative_to(root).as_posix() for hit in text + docs]


def _answer_for(monkeypatch, folder: Path, answer) -> None:
    """Make the link check answer *answer(path)* for *folder*, and as itself for every other path."""
    real = f.platform_compat.is_link_or_junction
    monkeypatch.setattr(
        f.platform_compat,
        "is_link_or_junction",
        lambda path: answer(path) if os.fspath(path) == str(folder) else real(path),
    )


def test_a_folder_the_link_check_names_is_not_entered(tmp_path, monkeypatch):
    """The wiring, on every platform: what the link check calls a link, neither walk enters."""
    root = tmp_path / "root"
    _fill(root, "plain")
    _fill(root / "joined", "inside")
    # A control, so the test cannot pass by finding nothing under the folder at all.
    assert _found(root) == ["plain.txt", "joined/inside.txt", "plain.docx", "joined/inside.docx"]

    _answer_for(monkeypatch, root / "joined", lambda path: True)
    assert _found(root) == _PLAIN


def test_a_folder_linked_into_the_root_is_not_searched(tmp_path, monkeypatch):
    """A real link to a folder outside the root: a junction on Windows, a symlink elsewhere."""
    root = tmp_path / "root"
    _fill(root, "plain")
    _fill(tmp_path / "outside", "secret")
    make_dir_link(root / "joined", tmp_path / "outside")

    # A control: asked only ``os.path.islink`` about the folder, the walks enter a
    # junction and report the files outside the root. A symlinked folder they never enter.
    with monkeypatch.context() as islink_only:
        _answer_for(islink_only, root / "joined", os.path.islink)
        entered = ["plain.txt", "joined/secret.txt", "plain.docx", "joined/secret.docx"]
        assert _found(root) == (entered if f.platform_compat.IS_WINDOWS else _PLAIN)

    assert _found(root) == _PLAIN

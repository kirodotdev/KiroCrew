"""A linked artifact on a mapped network drive stays live on Windows.

A file on a mapped drive resolves to the share the drive is linked to, and the
descriptor-pinned read and write gates refuse that spelling. The live read and the
write-back hand the gates the drive letter's spelling instead
(``chat_folders_paths._share_as_drive``), so the link keeps working while the gate
itself is unchanged.

The create step's promote read is handed the same spelling. POSIX has no shares, so
the Windows parts are stood in for: the "share" is the file's
resolved path, which a wrapped ``validate_file_path`` refuses as the Windows screen
refuses a share, and the "drive" is a directory link to the project's parent, which
names the same file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from conftest import cap_project_root_walk
from kiro_crew import artifact_source, artifacts_source_link, hooks
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard import chat_folders_paths
from kiro_crew.dashboard.handlers.artifacts_parts.dashboard_package_gate import (
    _authoritative_promote_content,
    _promote_verdict,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="stands in for Windows on POSIX")


@pytest.fixture
def mapped(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    store = ArtifactStore(root=home / ".kiro" / "crew" / "artifacts")

    share = tmp_path / "share"
    proj = share / "repo"
    (proj / ".git").mkdir(parents=True)
    src = proj / "doc.md"
    src.write_text("# live text", encoding="utf-8")
    drive = tmp_path / "Z"
    drive.symlink_to(share, target_is_directory=True)
    share_spelling = str(src.resolve())
    drive_spelling = str(drive / "repo" / "doc.md")

    real_validate = hooks.validate_file_path

    def windows_screen(raw: str, *args, **kwargs):
        # The share spelling is what the Windows screen refuses.
        return None if raw == share_spelling else real_validate(raw, *args, **kwargs)

    monkeypatch.setattr(hooks, "validate_file_path", windows_screen)
    monkeypatch.setattr(artifacts_source_link, "_ON_WINDOWS", True)
    # tmp_path sits in the disposable system temp dir; narrow it so the project
    # links, and let nothing above tmp_path be a project.
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(scratch))
    monkeypatch.setattr(artifact_source, "_home", lambda: str(home))
    cap_project_root_walk(monkeypatch, tmp_path)
    monkeypatch.setattr(
        chat_folders_paths,
        "_share_as_drive",
        lambda raw: drive_spelling if raw == share_spelling else raw,
    )
    return store, proj, src


def test_a_live_read_on_a_mapped_drive_returns_the_file(mapped) -> None:
    store, proj, src = mapped
    assert store._try_read_source_path(str(src), str(proj)) == "# live text"


def test_a_write_back_on_a_mapped_drive_lands_in_the_file(mapped) -> None:
    store, proj, src = mapped
    assert store._try_write_source_path(str(src), "edited", str(proj)) is True
    assert src.read_text(encoding="utf-8") == "edited"


def test_a_share_no_drive_serves_is_still_refused(mapped, monkeypatch) -> None:
    store, proj, src = mapped
    monkeypatch.setattr(chat_folders_paths, "_share_as_drive", lambda raw: raw)
    assert store._try_read_source_path(str(src), str(proj)) is None
    assert store._try_write_source_path(str(src), "edited", str(proj)) is False
    assert src.read_text(encoding="utf-8") == "# live text"


@pytest.mark.asyncio
async def test_the_promote_read_on_a_mapped_drive_returns_the_file(mapped) -> None:
    _store, proj, src = mapped
    assert await _authoritative_promote_content(str(src.resolve()), str(proj)) == (
        "# live text",
        None,
    )


def test_off_windows_the_gates_get_the_path_as_given(mapped, monkeypatch) -> None:
    _store, _proj, src = mapped
    monkeypatch.setattr(artifacts_source_link, "_ON_WINDOWS", False)
    assert artifacts_source_link._gate_spelling(src.resolve()) == str(src.resolve())


@pytest.mark.asyncio
async def test_a_track_of_the_share_spelling_creates_a_link(mapped) -> None:
    """The file browser hands the create step the share spelling; it still links."""
    _store, proj, src = mapped
    path, root, copy_only, error = await _promote_verdict(None, str(src.resolve()))
    assert error is None and copy_only is False
    assert path == str(src.resolve())
    assert os.path.realpath(root) == os.path.realpath(proj)

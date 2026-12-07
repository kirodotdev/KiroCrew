"""The backend SDK's ``copy_file_nofollow`` (seam level 63).

What is pinned: the name is exported at level 63 and bound lazily; it is the gateway's own
``hooks.safe_copy_file_nolink`` looked up at call time, so nothing is a copy; an ordinary
file is copied into a new owner-only file in the folder the caller names, with its
extension, and the original is left alone; a link is followed and its real target is
what is judged and copied, as ``read_bytes_nofollow`` reads it; a sensitive source, one
reached through a link to a sensitive file or folder, and a hardlinked source are refused
with no file left behind; and an answer that is not a path is ``None``.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import hooks
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.testing.links import make_dir_link

_POSIX_MODES = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


def test_the_name_is_exported_at_seam_level_sixty_three() -> None:
    assert "copy_file_nofollow" in sdk.__all__ and "copy_file_nofollow" in dir(sdk)
    assert sdk._LAZY_EXPORTS["copy_file_nofollow"] == "files"
    assert sdk._EXPORT_LEVELS["copy_file_nofollow"] == 63 <= sdk.SDK_LEVEL
    assert callable(sdk.copy_file_nofollow)


def test_an_ordinary_file_is_copied_into_a_new_file_in_the_named_folder(tmp_path: Path) -> None:
    src = tmp_path / "in" / "clip.mp4"
    src.parent.mkdir()
    src.write_bytes(b"\x00\x1a media bytes")
    dest = tmp_path / "work"
    dest.mkdir()

    copied = sdk.copy_file_nofollow(str(src), str(dest))

    assert copied is not None
    out = Path(copied)
    assert out.parent == dest and out.suffix == ".mp4" and out != src
    assert out.read_bytes() == b"\x00\x1a media bytes"
    assert src.read_bytes() == b"\x00\x1a media bytes"


@_POSIX_MODES
def test_the_copy_is_owner_only(tmp_path: Path) -> None:
    src = tmp_path / "clip.wav"
    src.write_bytes(b"pcm")
    src.chmod(0o644)

    copied = sdk.copy_file_nofollow(str(src), str(tmp_path))

    assert copied is not None
    assert stat.S_IMODE(os.stat(copied).st_mode) == 0o600


def _secret_is_sensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    """``hooks.is_sensitive_path`` is the gate ``hooks.safe_copy_file_nolink`` reads."""
    monkeypatch.setattr(
        hooks,
        "is_sensitive_path",
        lambda p, base_dir=None: f"{os.sep}secret{os.sep}" in p,
    )


def test_a_sensitive_source_is_refused_and_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret" / "key.pem"
    secret.parent.mkdir()
    secret.write_bytes(b"k")
    dest = tmp_path / "work"
    dest.mkdir()
    _secret_is_sensitive(monkeypatch)

    assert sdk.copy_file_nofollow(str(secret), str(dest)) is None
    assert list(dest.iterdir()) == []


def test_a_folder_link_to_a_sensitive_folder_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    (secret_dir / "key.pem").write_bytes(b"k")
    make_dir_link(tmp_path / "alias", secret_dir)
    dest = tmp_path / "work"
    dest.mkdir()
    _secret_is_sensitive(monkeypatch)

    assert sdk.copy_file_nofollow(str(tmp_path / "alias" / "key.pem"), str(dest)) is None
    assert list(dest.iterdir()) == []


@requires_symlinks
def test_a_link_at_the_final_name_copies_its_real_target(tmp_path: Path) -> None:
    real = tmp_path / "real.wav"
    real.write_bytes(b"pcm")
    link = tmp_path / "link.mp4"
    link.symlink_to(real)
    dest = tmp_path / "work"
    dest.mkdir()

    copied = sdk.copy_file_nofollow(str(link), str(dest))

    assert copied is not None
    assert Path(copied).suffix == ".wav" and Path(copied).read_bytes() == b"pcm"


@requires_symlinks
def test_a_link_to_a_sensitive_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret" / "key.pem"
    secret.parent.mkdir()
    secret.write_bytes(b"k")
    link = tmp_path / "clip.mp4"
    link.symlink_to(secret)
    dest = tmp_path / "work"
    dest.mkdir()
    _secret_is_sensitive(monkeypatch)

    assert sdk.copy_file_nofollow(str(link), str(dest)) is None
    assert list(dest.iterdir()) == []


def test_a_hardlinked_source_is_refused(tmp_path: Path) -> None:
    src = tmp_path / "a.mp4"
    src.write_bytes(b"x")
    os.link(src, tmp_path / "b.mp4")
    dest = tmp_path / "work"
    dest.mkdir()

    assert sdk.copy_file_nofollow(str(src), str(dest)) is None
    assert list(dest.iterdir()) == []


def test_it_is_the_hooks_copy_looked_up_at_call_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[tuple[str, str]] = []

    def gate(path: str, dest_dir: str) -> str:
        asked.append((path, dest_dir))
        return str(tmp_path / "copy.mp4")

    monkeypatch.setattr(hooks, "safe_copy_file_nolink", gate)
    assert sdk.copy_file_nofollow("/in/clip.mp4", str(tmp_path)) == str(tmp_path / "copy.mp4")
    assert asked == [("/in/clip.mp4", str(tmp_path))]


@pytest.mark.parametrize("answer", [None, b"/x/copy.mp4", 0])
def test_an_answer_that_is_not_a_path_is_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: object
) -> None:
    monkeypatch.setattr(hooks, "safe_copy_file_nolink", lambda _p, _d: answer)
    assert sdk.copy_file_nofollow("/in/clip.mp4", str(tmp_path)) is None

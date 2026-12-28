"""The artifact store writes the same bytes on Windows as on POSIX."""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from kiro_crew import artifacts_disk, pinned_fs
from kiro_crew.artifacts import ArtifactStore

_REAL_OPEN = builtins.open


def _windows_open(file, mode="r", *args, newline=None, **kwargs):
    """``open`` as Windows runs it: a text write with ``newline`` unset turns
    every ``\\n`` into ``\\r\\n`` (``newline="\\r\\n"`` on any platform). Reads
    are universal-newline on both platforms, so they pass through."""
    if newline is None and "b" not in mode and any(flag in mode for flag in "wax+"):
        newline = "\r\n"
    return _REAL_OPEN(file, mode, *args, newline=newline, **kwargs)


def _store_files(root: Path) -> dict[str, bytes]:
    adir = root / "doc"
    names = ["current.html", *sorted(f"versions/{p.name}" for p in (adir / "versions").iterdir())]
    return {name: (adir / name).read_bytes() for name in names}


# The store writes through a pinned folder handle, or by name where it has none, as on Windows.
@pytest.mark.parametrize("by_name", [False, True], ids=["pinned", "by-name"])
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("# Notes\r\n\r\nfirst\r\nsecond\r\n", id="crlf"),
        pytest.param("# Notes\n\nfirst\nsecond\n", id="lf"),
        pytest.param("one\r\ntwo\nthree\rfour\r\n", id="mixed"),
    ],
)
def test_a_saved_document_keeps_its_line_endings_on_windows(tmp_path, monkeypatch, text, by_name):
    if by_name:
        monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    posix = ArtifactStore(root=tmp_path / "posix")
    posix.create(name="doc", content=text, slug="doc")
    posix_read = posix.get("doc").content
    posix.update("doc", snapshot=True)

    monkeypatch.setattr(artifacts_disk, "open", _windows_open, raising=False)
    windows = ArtifactStore(root=tmp_path / "windows")
    windows.create(name="doc", content=text, slug="doc")

    assert (tmp_path / "windows" / "doc" / "current.html").read_bytes() == text.encode("utf-8")
    read_back = windows.get("doc").content
    assert read_back == posix_read
    assert read_back.count("\n") == len(text.splitlines())
    windows.update("doc", snapshot=True)
    assert _store_files(tmp_path / "windows") == _store_files(tmp_path / "posix")
    # meta.json is written as several lines, through the same text write.
    assert b"\r" not in (tmp_path / "windows" / "doc" / "meta.json").read_bytes()


def test_a_linked_crlf_document_stays_clean_across_snapshots_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts_disk, "open", _windows_open, raising=False)
    monkeypatch.setattr("os.linesep", "\r\n")
    text = b"# Notes\r\n\r\nfirst\r\n"
    f = tmp_path / "notes.md"
    f.write_bytes(text)
    store = ArtifactStore(root=tmp_path / "store")
    store.create(
        name="linked", content=text.decode("utf-8"), kind="markdown", source_path=str(f), slug="doc"
    )
    assert store.get("doc").live_dirty is False
    for version in (2, 3):
        store.update("doc", snapshot=True)
        assert (store.get("doc").version, store.get("doc").live_dirty) == (version, False)
    assert set(_store_files(tmp_path / "store").values()) == {text}
    f.write_bytes(b"# Notes\r\n\r\nsecond\r\n")
    assert store.get("doc").live_dirty is True

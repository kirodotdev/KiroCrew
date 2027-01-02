"""An engine install is on disk before the version's name points at it.

A power cut before the kernel wrote the files back left a cut-off Node under a version
that reads as installed, so every chat failed and nothing fetched the engine again.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest
from test_kas_bundle import _install, source_dir  # noqa: F401 - fixture

from kiro_crew import platform_compat
from kiro_crew.acp import kas_bundle

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in Node is a shell script")


@pytest.fixture(autouse=True)
def _unread_glibc(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(kas_bundle, "_require_loadable_glibc", lambda *_a: None)


def test_every_file_is_synced_before_the_version_is_published(
    source_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    synced: set[int] = set()
    named: list[str] = []
    real_fsync, real_publish = os.fsync, platform_compat.publish_dir_noreplace
    missing: list[str] = []

    def _fsync(fd: int) -> None:
        real_fsync(fd)
        synced.add(os.fstat(fd).st_ino)
        if os.fstat(fd).st_ino == root.stat().st_ino:
            named[:] = [p.name for p in root.iterdir() if not p.name.startswith(".")]

    def _publish(src: Path, dst: Path) -> None:
        missing.extend(
            str(p)
            for p in (src, *src.rglob("*"))
            if not p.is_symlink() and p.stat().st_ino not in synced
        )
        real_publish(src, dst)

    root = tmp_path / "root"
    monkeypatch.setattr(os, "fsync", _fsync)
    monkeypatch.setattr(platform_compat, "publish_dir_noreplace", _publish)
    installed = _install(source_dir, root)
    assert installed.node_bin.is_file()
    assert missing == []
    # The last sync of the folder that names the versions came after the publish.
    assert named == [installed.root.name]


def test_a_disk_that_refuses_the_sync_keeps_the_installed_engine(
    source_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    root = tmp_path / "root"
    marker = _install(source_dir, root).root / "first"
    marker.write_text("kept", encoding="utf-8")
    real_fsync = os.fsync

    def _refuse(fd: int) -> None:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _refuse)
    with pytest.raises(kas_bundle.KasBundleError, match="could not be put on disk"):
        _install(source_dir, root, force=True)
    assert marker.read_text(encoding="utf-8") == "kept"
    assert [p.name for p in root.iterdir() if p.name.startswith(".staging-")] == []

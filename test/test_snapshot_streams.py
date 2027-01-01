"""The default snapshot streams its archive to disk through LocalDirectoryBackupTarget.

``test_the_default_snapshot_is_written_through_the_local_target`` fails on main, which
has no backup target. ``test_the_archive_reaches_disk_while_it_is_being_built`` fails for
a builder that compresses the archive into memory first, and for a writer that buffers
and writes on commit. The golden test pins the bytes to main's inline write.
"""

from __future__ import annotations

import hashlib
import random
import tarfile
from pathlib import Path

import snapshot_helpers
from test_snapshot import _make_snapshot, _setup_fake_kirocrew

from kiro_crew import snapshot_build

_no_gateway = snapshot_helpers._no_gateway

#: Seed for the incompressible payload, so a red replays with the same bytes.
_SEED = 20270101

#: Incompressible bytes, so gzip must flush them to its file before the archive ends.
_BIG = 2 * 1024 * 1024


def _home_with_a_big_file(tmp_path: Path, monkeypatch) -> Path:
    src = tmp_path / "src"
    _setup_fake_kirocrew(src)
    # Inside workspace/, so members sorted after it (workspace_dir) are archived later.
    (src / "workspace" / "big.bin").write_bytes(random.Random(_SEED).randbytes(_BIG))
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    return src


def test_the_archive_reaches_disk_while_it_is_being_built(tmp_path, monkeypatch):
    src = _home_with_a_big_file(tmp_path, monkeypatch)
    out = tmp_path / "out"
    seen: list[int] = []
    real_filter = snapshot_build._data_filter

    def _watching(*args):
        # Called for each member before it is written: how much of the archive is on
        # disk in the output directory at this point?
        seen.append(sum(p.stat().st_size for p in out.glob("*.tar.gz.tmp")))
        return real_filter(*args)

    monkeypatch.setattr(snapshot_build, "_data_filter", _watching)
    tarball = _make_snapshot(src, out)

    assert tarball.stat().st_size > _BIG
    # Most of the big file is on disk before the archive is finished.
    assert max(seen) > _BIG // 2, f"largest on-disk temp seen during tar.add: {max(seen)}"


def test_the_default_snapshot_is_written_through_the_local_target(tmp_path, monkeypatch):
    from kiro_crew.backup_target_local import LocalDirectoryBackupTarget

    src = _home_with_a_big_file(tmp_path, monkeypatch)
    out = tmp_path / "out"
    opened: list[str] = []
    real_open_write = LocalDirectoryBackupTarget.open_write

    def _recording(self, name):
        opened.append(name)
        return real_open_write(self, name)

    monkeypatch.setattr(LocalDirectoryBackupTarget, "open_write", _recording)
    tarball = _make_snapshot(src, out)

    assert opened == [tarball.name]


def _gzip_sha_without_mtime(path: Path) -> str:
    data = bytearray(path.read_bytes())
    data[4:8] = b"\0\0\0\0"  # gzip MTIME: the second the write started
    return hashlib.sha256(data).hexdigest()


def test_the_published_archive_has_the_bytes_the_direct_write_made(tmp_path, monkeypatch):
    """Golden parity with main: alongside the real write, the tree is archived again with
    main's own code (exclusive temp, tarfile over the raw handle) and the bytes match."""
    src = _home_with_a_big_file(tmp_path, monkeypatch)
    out = tmp_path / "out"
    ref_dir = tmp_path / "ref"
    ref_dir.mkdir()
    refs: list[Path] = []
    real_open = tarfile.open

    def _open(*args, **kwargs):
        tar = real_open(*args, **kwargs)
        if not str(kwargs.get("mode", "")).startswith("w"):
            return tar
        fobj = kwargs["fileobj"]
        real_add = tar.add

        def _add(name, arcname=None, *rest, filter=None):
            if refs or rest:  # tar.add recursing into the tree: not the top-level call
                return real_add(name, arcname, *rest, filter=filter)
            ref = ref_dir / Path(fobj.name).name
            raw = open(ref, "xb")
            with raw, real_open(fileobj=raw, mode="w:gz") as main_tar:
                main_tar.add(name, arcname=arcname, filter=filter)
            refs.append(ref)
            return real_add(name, arcname, filter=filter)

        tar.add = _add
        return tar

    monkeypatch.setattr(tarfile, "open", _open)
    tarball = _make_snapshot(src, out)

    assert len(refs) == 1
    # The temp name is main's own formula.
    assert refs[0].name == tarball.with_suffix(".tar.gz.tmp").name
    assert _gzip_sha_without_mtime(tarball) == _gzip_sha_without_mtime(refs[0])
    assert not list(out.glob("*.tmp")), "the temp is renamed, never left behind"

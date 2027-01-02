"""An engine bundle's tar never keeps a link whose target names a drive or a root."""

from __future__ import annotations

import io
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.acp import kas_bundle


def _tar(path: Path, members: list[tuple[str, str | None, bytes]]) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, link, data in members:
            info = tarfile.TarInfo(name)
            if link is not None:
                info.type = tarfile.SYMTYPE
                info.linkname = link
                tf.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.parametrize("link", ["C:outside", "C:\\outside", "\\outside", "\\\\host\\share\\x"])
def test_a_drive_or_rooted_link_target_is_refused(tmp_path, link):
    archive = _tar(tmp_path / "b.tar.gz", [("pkg/evil", link, b"")])
    with pytest.raises(kas_bundle.KasBundleError):
        kas_bundle._extract_archive(archive, tmp_path / "out")
    assert not os.path.lexists(tmp_path / "out" / "pkg" / "evil")


@requires_symlinks
def test_a_relative_bin_link_still_extracts(tmp_path):
    archive = _tar(
        tmp_path / "b.tar.gz",
        [
            ("node_modules/pkg/bin.js", None, b"#!/usr/bin/env node\n"),
            ("node_modules/.bin/x", "../pkg/bin.js", b""),
        ],
    )
    out = tmp_path / "out"
    kas_bundle._extract_archive(archive, out)
    link = out / "node_modules" / ".bin" / "x"
    assert link.is_symlink() and Path(os.readlink(link)) == Path("../pkg/bin.js")
    if os.name == "posix":
        # Windows keeps the link's "/" spelling, which its own open does not follow;
        # what this test pins there is that the relative link is kept, not refused.
        assert link.read_bytes() == b"#!/usr/bin/env node\n"
        assert (out / "node_modules" / "pkg" / "bin.js").stat().st_mode & stat.S_IXUSR


def test_a_zip_bundle_still_extracts(tmp_path):
    archive = tmp_path / "b.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("node_modules/pkg/bin.js", "x")
    kas_bundle._extract_archive(archive, tmp_path / "out")
    assert (tmp_path / "out" / "node_modules" / "pkg" / "bin.js").read_text() == "x"

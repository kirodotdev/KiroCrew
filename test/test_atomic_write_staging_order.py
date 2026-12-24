"""``atomic_write`` sets who may read the staged file before any content is in it.

Three gaps in the staging step: a mode carried from the old file named whatever
group the folder handed the temp file, a carried POSIX ACL landed only after the
content (so its mask read as plain group permission meanwhile), and on macOS an
owner-only write kept a grant the folder hands down. Each refusal by the
filesystem must keep today's behaviour: the write still lands.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import macos_acl, platform_compat

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX groups and modes")


def _other_group() -> int | None:
    mine = os.getegid()
    return next((g for g in os.getgroups() if g != mine), None)


@posix_only
def test_a_carried_mode_keeps_the_source_files_group(tmp_path: Path) -> None:
    other = _other_group()
    if other is None:
        pytest.skip("needs a second group to chgrp to")
    target = tmp_path / "mcp.json"
    target.write_text("{}", encoding="utf-8")
    try:
        os.chown(target, -1, other)
    except OSError:
        pytest.skip("this host cannot chgrp to its second group")
    target.chmod(0o640)
    assert target.stat().st_gid == other

    src_fd = os.open(target, os.O_RDONLY)
    try:
        aw.atomic_write(
            target,
            '{"a": 1}',
            mode=stat.S_IMODE(os.fstat(src_fd).st_mode),
            preserve_access_control_from=src_fd,
        )
    finally:
        os.close(src_fd)

    assert target.read_text(encoding="utf-8") == '{"a": 1}'
    assert target.stat().st_gid == other
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@posix_only
def test_an_explicit_group_is_set_and_a_refused_chown_still_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "f.json"
    seen: list[int] = []
    real = os.fchown

    def spy(fd: int, uid: int, gid: int) -> None:
        seen.append(gid)
        raise PermissionError("not a member")

    monkeypatch.setattr(aw.os, "fchown", spy)
    aw.atomic_write(target, "x", mode=0o640, group=os.getegid())
    monkeypatch.setattr(aw.os, "fchown", real)

    assert seen == [os.getegid()]
    assert target.read_text(encoding="utf-8") == "x"


@posix_only
def test_the_source_group_is_set_before_the_mode_and_the_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real_chown, real_write = os.fchown, aw._write_all

    def chown(fd: int, uid: int, gid: int) -> None:
        order.append(f"group {gid}")
        real_chown(fd, uid, gid)

    def write(fd: int, data: bytes, path: Path) -> None:
        order.append("content")
        real_write(fd, data, path)

    monkeypatch.setattr(aw.os, "fchown", chown)
    monkeypatch.setattr(aw, "_write_all", write)
    target = tmp_path / "f.json"
    target.write_text("{}", encoding="utf-8")
    src_fd = os.open(target, os.O_RDONLY)
    try:
        aw.atomic_write(target, "new", mode=0o640, preserve_access_control_from=src_fd)
    finally:
        os.close(src_fd)

    assert order == [f"group {target.stat().st_gid}", "content"]


def test_carried_access_control_lands_before_the_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real_write = aw._write_all
    monkeypatch.setattr(
        aw, "_read_source_xattrs", lambda fd, path: [("system.posix_acl_access", b"acl")]
    )
    monkeypatch.setattr(aw, "_carry_xattrs", lambda fd, xattrs, path: order.append("acl"))

    def write(fd: int, data: bytes, path: Path) -> None:
        order.append("content")
        real_write(fd, data, path)

    monkeypatch.setattr(aw, "_write_all", write)
    target = tmp_path / "f.json"
    target.write_text("{}", encoding="utf-8")
    src_fd = os.open(target, os.O_RDONLY)
    try:
        aw.atomic_write(target, "new", mode=0o640, preserve_access_control_from=src_fd)
    finally:
        os.close(src_fd)

    assert order == ["acl", "content"]
    assert target.read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize(
    ("mode", "cleared"), [(0o600, True), (0o700, True), (0o640, False), (0o644, False)]
)
def test_an_owner_only_write_on_macos_drops_the_folders_inherited_acl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int, cleared: bool
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(macos_acl, "clear_extended_acl", lambda fd: calls.append(fd))

    aw.atomic_write(tmp_path / "spec.json", "x", mode=mode)

    assert bool(calls) is cleared


def test_a_volume_that_refuses_the_acl_clear_still_gets_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(fd: int) -> None:
        raise OSError(45, "Operation not supported")

    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(macos_acl, "clear_extended_acl", refuse)
    target = tmp_path / "spec.json"

    aw.atomic_write(target, "x", mode=0o600)

    assert target.read_text(encoding="utf-8") == "x"

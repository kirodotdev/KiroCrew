"""The launcher's pinned mounts at their edges: what the pin skips, follows and refuses.

``kiro_crew.sandbox_launcher_parts.pinned_mounts`` holds the launcher program's checked
mounts and the no-follow pin every hiding mount goes through. The suites that drive whole
stages reach the common paths; these pin the edges a stage reaches only on an odd host
shape, against real files under ``tmp_path``: a target that names no leaf, a name spelled
with trailing slashes, a relative link, a dangling link, a recorded kind the pass did not
know, a staging directory something already removed, a stage the container will not
detach, and a masked object that cannot be read back.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import CoveringLibc, RecordingLibc, identity, launch, refusal

from kiro_crew import sandbox_launcher_program as program

#: The pin holds a descriptor on a link itself (``O_PATH``), which only Linux has; the
#: namespace launcher runs nowhere else.
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

#: A descriptor number no test process holds open: far above any per-process limit in use.
_NEVER_OPEN_FD = 1 << 20


def test_a_target_naming_no_leaf_is_skipped_unless_it_is_required(tmp_path: Path) -> None:
    run = launch(tmp_path)
    assert program._pin_mount_path(run, b"/", program._any_kind) == (None, None)
    message = refusal(program._pin_mount_path, run, b"/", program._any_kind, True)
    assert message is not None and "it names no leaf to mask" in message


def test_trailing_slashes_name_the_same_leaf(tmp_path: Path) -> None:
    target = tmp_path / "masked"
    target.mkdir()
    run = launch(tmp_path)
    fd, path = program._pin_mount_path(run, (str(target) + "//").encode(), stat.S_ISDIR)
    assert fd is not None
    try:
        assert os.fstat(fd).st_ino == target.stat().st_ino
        assert path == ("/proc/self/fd/%d" % fd).encode()
    finally:
        os.close(fd)


def test_a_relative_link_is_followed_from_its_own_directory(tmp_path: Path) -> None:
    """A dotfile manager writes relative links; the target resolves against the held parent."""
    real = tmp_path / "real"
    real.mkdir()
    name = tmp_path / "name"
    name.symlink_to("real")
    run = launch(tmp_path)
    fd, _path = program._pin_mount_path(run, str(name).encode(), stat.S_ISDIR)
    assert fd is not None
    try:
        assert os.fstat(fd).st_ino == real.stat().st_ino
    finally:
        os.close(fd)
    assert run.pinned_occupants[str(name)][2] is True


def test_a_dangling_link_is_skipped_unless_it_is_required(tmp_path: Path) -> None:
    name = tmp_path / "name"
    name.symlink_to("gone")
    run = launch(tmp_path)
    target = str(name).encode()
    assert program._pin_mount_path(run, target, stat.S_ISDIR) == (None, None)
    message = refusal(program._pin_mount_path, run, target, stat.S_ISDIR, True)
    assert message is not None and "its link target is absent" in message


def test_a_recorded_kind_the_pass_did_not_know_reads_as_no_kind() -> None:
    assert program._kind_reached(1) == program._S_IFDIR
    assert program._kind_reached(2) == program._S_IFREG
    assert program._kind_reached(0) == program._kind_reached(3) == 0


def test_retiring_a_stage_something_already_removed_still_detaches_it(tmp_path: Path) -> None:
    libc = RecordingLibc()
    run = launch(tmp_path, libc=libc)
    stage = tmp_path / "stage-already-removed"
    retired = refusal(program._retire_stage_or_die, run, str(stage), "private window w", (0, 0))
    assert retired is None
    assert libc.detached == [str(stage)]


class _DetachRefused(CoveringLibc):
    """A :class:`CoveringLibc` that refuses every ``umount2`` with *umount_errno*.

    What a container policy that lets ``mount`` through and refuses ``umount2`` does. A
    bind over a name still covers it, so a stage can be covered where it cannot be
    detached.
    """

    def __init__(self, umount_errno: int = errno.EACCES, fail_at: int | None = None) -> None:
        super().__init__(fail_at)
        self.umount_errno = umount_errno

    def umount2(self, target, flags):  # noqa: ANN001, ANN201
        self.detached.append(os.fsdecode(target))
        ctypes.set_errno(self.umount_errno)
        return -1


def _read_as_a_mount_root(monkeypatch: pytest.MonkeyPatch, stage: Path) -> None:
    """Make *stage* read as the root of its own mount, as the staging bind makes it.

    A test directory sits on its parent's mount, so without this the launcher reads the
    stage as no mount root at all and refuses to cover it.
    """
    root = identity(stage)

    def _mount_id_of(fd: int) -> bytes:
        st = os.fstat(fd)
        return b"stage" if (st.st_dev, st.st_ino) == root else b"below"

    monkeypatch.setattr(program, "_mount_id_of", _mount_id_of)


def _stage_with_a_leaf(tmp_path: Path) -> Path:
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "edits").write_text("draft")
    return stage


def test_a_stage_the_container_will_not_detach_is_covered_and_the_spawn_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    libc = _DetachRefused()
    run = launch(tmp_path, libc=libc)
    stage = _stage_with_a_leaf(tmp_path)
    stage_id = identity(stage)
    _read_as_a_mount_root(monkeypatch, stage)

    retired = refusal(
        program._retire_stage_or_die, run, str(stage), "private window w", identity(stage)
    )

    assert retired is None
    assert libc.detached == [str(stage)]
    # One bind, onto the stage through a descriptor, and the name now reaches the cover.
    assert [call.target_path for call in libc.calls] == [str(stage)]
    target = libc.calls[0].target
    assert isinstance(target, bytes) and target.startswith(b"/proc/self/fd/")
    assert os.listdir(stage) == []
    assert run.own_stand_ins[identity(stage)] == stage_id
    assert (
        "sandbox: WARNING -- could not detach the staging mount for private window w "
        "(errno 13); covered it instead" in capfd.readouterr().err
    )


def test_a_stage_that_will_neither_detach_nor_be_covered_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    libc = _DetachRefused(fail_at=1)
    run = launch(tmp_path, libc=libc)
    stage = _stage_with_a_leaf(tmp_path)
    _read_as_a_mount_root(monkeypatch, stage)

    message = refusal(
        program._retire_stage_or_die, run, str(stage), "private window w", identity(stage)
    )

    assert message is not None
    assert message.startswith(
        "sandbox: BLOCKED -- covering the staging mount for private window w (umount2 errno 13) "
        "failed: errno 1 (Operation not permitted)."
    )
    assert "sandbox: WARNING" not in capfd.readouterr().err


def test_a_stage_name_that_reaches_anything_but_the_stage_mount_is_not_covered(
    tmp_path: Path,
) -> None:
    """The window's own entry carries the stage's identity, but is no mount root.

    A same-uid process can rename it onto the stage's name when the stage sits on a
    host-shared root; a cover there would leave the stage reachable where it was moved.
    """
    window = tmp_path / "window"
    window.mkdir()
    window_id = identity(window)
    stage = tmp_path / "stage"
    os.rename(window, stage)
    other = tmp_path / "other"
    other.mkdir()
    for name in (stage, other):
        libc = _DetachRefused()
        run_dir = tmp_path / ("run-" + name.name)
        run_dir.mkdir()
        run = launch(run_dir, libc=libc)
        message = refusal(
            program._retire_stage_or_die, run, str(name), "private window w", window_id
        )
        assert message is not None and libc.calls == []
        assert "could not cover it: its name does not reach the staging mount." in message


def test_an_unreadable_mask_stage_the_container_will_not_detach_is_covered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    for fail_at, refused in ((None, False), (1, True)):
        run_dir = tmp_path / ("run-%s" % fail_at)
        run_dir.mkdir()
        stage = run_dir / "stage"
        stage.mkdir()
        (stage / "stand-in").write_bytes(b"")
        _read_as_a_mount_root(monkeypatch, stage)
        libc = _DetachRefused(fail_at=fail_at)
        run = launch(run_dir, libc=libc)
        file_fd = os.open(stage / "stand-in", os.O_RDONLY)
        stage_fd = os.open(stage, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
        sealed = (file_fd, stage_fd, str(stage))

        message = refusal(program._retire_unreadable_stage, run, sealed, "token_signing.key")

        err = capfd.readouterr().err
        if refused:
            assert message is not None and message.startswith(
                "sandbox: BLOCKED -- covering the private stage for the unreadable mask over "
                "token_signing.key (umount2 errno 13) failed: errno 1 (Operation not permitted)."
            )
            assert "sandbox: WARNING" not in err
        else:
            assert message is None
            assert os.listdir(stage) == []
            assert (
                "sandbox: WARNING -- could not detach the private stage for the unreadable "
                "mask over token_signing.key (errno 13); covered it instead" in err
            )


def test_a_masked_object_whose_identity_cannot_be_read_refuses(tmp_path: Path) -> None:
    run = launch(tmp_path)
    message = refusal(program._register_stand_in, run, (1, 2), _NEVER_OPEN_FD)
    assert message is not None and "cannot read the identity" in message
    assert run.own_stand_ins == {}

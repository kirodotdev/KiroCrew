"""The launcher builds the sandbox again when the host removes its stand-in stage mid-setup.

The stand-ins live on a private tmpfs mounted on a stage directory under a host root
(``/run/user/$UID``). When the host removes that directory while the masks are being
placed, the kernel detaches the stage mount from the launcher's namespace too, and every
later bind from a stand-in on it fails with ``EINVAL``. ``_mount_or_die`` tells that case
apart from a real mount failure, and ``main`` answers it with one fresh child; any other
failure, and a second removal, still refuse.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import RecordingLibc, _ProcWrites, launch, payload

from kiro_crew import sandbox_launcher_program as program

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)


def _staged(tmp_path: Path, libc: RecordingLibc) -> tuple[program.Launch, int]:
    """A launch holding a stage descriptor, as ``stage_stand_ins_privately`` leaves it."""
    run = launch(tmp_path, libc=libc)
    stage = tmp_path / "stage"
    stage.mkdir()
    fd = os.open(stage, os.O_PATH | os.O_DIRECTORY)
    run.stand_in_stage = (fd, str(stage), str(tmp_path))
    return run, fd


@pytest.mark.parametrize(
    ("fail_errno", "stage_listed", "removed"),
    [
        (errno.EINVAL, False, True),
        (errno.EINVAL, True, False),
        (errno.EPERM, False, False),
    ],
    ids=["einval-stage-gone", "einval-stage-mounted", "eperm-stage-gone"],
)
def test_only_an_einval_after_the_stage_left_the_namespace_asks_for_a_fresh_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_errno: int,
    stage_listed: bool,
    removed: bool,
) -> None:
    run, fd = _staged(tmp_path, RecordingLibc(fail_at=1, fail_errno=fail_errno))
    if not stage_listed:
        # The ID a detached mount keeps in fdinfo is absent from this namespace's table.
        monkeypatch.setattr(program, "_mount_id_of", lambda _fd: b"4294967295")
    try:
        if removed:
            with pytest.raises(program._StageRemoved, match="hiding credential directory /x"):
                program._mount_or_die(
                    run, b"/s", b"/x", program._MS_BIND, "hiding credential directory /x"
                )
        else:
            with pytest.raises(SystemExit, match="BLOCKED -- hiding credential directory /x"):
                program._mount_or_die(
                    run, b"/s", b"/x", program._MS_BIND, "hiding credential directory /x"
                )
    finally:
        os.close(fd)


def test_no_stage_means_no_removed_stage(tmp_path: Path) -> None:
    run = launch(tmp_path, libc=RecordingLibc(fail_at=1, fail_errno=errno.EINVAL))
    run.stand_in_stage = None
    with pytest.raises(SystemExit, match="errno 22"):
        program._mount_or_die(run, b"/s", b"/x", program._MS_BIND, "hiding /x")


def test_a_mounted_stage_is_listed_in_its_own_namespace(tmp_path: Path) -> None:
    run, fd = _staged(tmp_path, RecordingLibc())
    try:
        assert program._stand_in_stage_removed(run) is False
    finally:
        os.close(fd)


def _scripted_pipes(monkeypatch: pytest.MonkeyPatch, marked: set[int]) -> list[int]:
    """Real pipes, the ones numbered in *marked* already holding the child's byte.

    Returns a duplicate of every read end, so a test can read what a child wrote after
    the launcher closed its own ends.
    """
    real_pipe = os.pipe
    reads: list[int] = []

    def _pipe() -> tuple[int, int]:
        read_end, write_end = real_pipe()
        if len(reads) in marked:
            os.write(write_end, b"x")
        reads.append(os.dup(read_end))
        return read_end, write_end

    monkeypatch.setattr(program.os, "pipe", _pipe)
    return reads


def test_the_parent_forks_one_fresh_child_when_the_first_lost_its_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = _ProcWrites()
    # Pipes 0-2 are the first child's (unshare done, maps written, stage removed), 3-4 the
    # second's; the children's bytes are already sent.
    reads = _scripted_pipes(monkeypatch, {0, 2, 3})
    children = iter([101, 102])
    reaped: list[int] = []

    def _waitpid(pid: int, _options: int) -> tuple[int, int]:
        reaped.append(pid)
        return pid, 5 << 8

    monkeypatch.setenv("KIROCREW_HOST_PID", "0")
    monkeypatch.setattr(program.os, "fork", lambda: next(children))
    monkeypatch.setattr(program.os, "waitpid", _waitpid)
    monkeypatch.setattr(program, "open", proc, raising=False)
    try:
        with pytest.raises(SystemExit) as exited:
            program.main(payload(), libc=RecordingLibc(), argv=["/a"])
    finally:
        for fd in reads:
            os.close(fd)
    assert exited.value.code == 5
    assert reaped == [101, 102]
    assert [path for path, _text in proc.written] == [
        f"/proc/{pid}/{name}" for pid in (101, 102) for name in ("setgroups", "uid_map", "gid_map")
    ]
    assert len(reads) == 5  # the last child gets no stage-removed pipe


class _Exited(Exception):
    pass


def _run_child(
    monkeypatch: pytest.MonkeyPatch, forks: list[int], marked: set[int], stop: BaseException
) -> tuple[BaseException, bytes, list[int]]:
    """Run ``main`` down to a child that raises *stop*; return what ended it, the byte
    on the spawner's descriptor and the read ends of every pipe it made."""
    proc = _ProcWrites()
    read_end, write_end = os.pipe()
    os.set_inheritable(write_end, True)
    reads = _scripted_pipes(monkeypatch, marked)
    pids = iter(forks)

    def _enter(_launch: program.Launch, c2p_w: int, p2c_r: int) -> None:
        os.close(c2p_w)
        os.close(p2c_r)

    def _run(_launch: program.Launch, _argv: list[str]) -> None:
        raise stop

    def _exit(code: int) -> None:
        raise _Exited(code)

    monkeypatch.setenv("KIROCREW_HOST_PID", "0")
    monkeypatch.setenv(program.LAUNCH_REFUSED_FD_ENV, str(write_end))
    monkeypatch.setattr(program.os, "fork", lambda: next(pids))
    monkeypatch.setattr(program.os, "waitpid", lambda pid, _o: (pid, 1 << 8))
    monkeypatch.setattr(program.os, "_exit", _exit)
    monkeypatch.setattr(program, "open", proc, raising=False)
    monkeypatch.setattr(program, "enter_namespaces", _enter)
    monkeypatch.setattr(program, "run_child", _run)
    ended: BaseException | None = None
    try:
        program.main(payload(), libc=RecordingLibc(), argv=["/a"])
    except (SystemExit, _Exited) as exc:
        ended = exc
    finally:
        os.close(write_end)
    try:
        os.set_blocking(read_end, False)
        try:
            refused_byte = os.read(read_end, 2)
        except BlockingIOError:
            refused_byte = b""
    finally:
        os.close(read_end)
    assert ended is not None
    return ended, refused_byte, reads


def test_a_first_child_that_lost_its_stage_tells_the_parent_and_refuses_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ended, marked, reads = _run_child(
        monkeypatch, [0], {0}, program._StageRemoved("hiding credential directory /x")
    )
    try:
        told = os.read(reads[2], 1)
    finally:
        for fd in reads:
            os.close(fd)
    assert isinstance(ended, _Exited)
    assert told == b"x"
    assert marked == b""
    assert "WARNING -- hiding credential directory /x failed" in capsys.readouterr().err


def test_the_last_child_refuses_when_its_stage_is_removed_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The first fork is the parent's, whose child marked its stage removed (pipe 2); the
    # second is the last child's.
    ended, marked, reads = _run_child(
        monkeypatch, [101, 0], {0, 2, 3}, program._StageRemoved("hiding credential directory /x")
    )
    for fd in reads:
        os.close(fd)
    assert isinstance(ended, SystemExit)
    assert "BLOCKED -- hiding credential directory /x failed" in str(ended.code)
    assert "on each of 2 attempts" in str(ended.code)
    assert marked == b"x"

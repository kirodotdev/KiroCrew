"""A pod whose venv cannot be started refuses with a recorded terminal code.

``boot`` checks that the venv's ``kirocrew`` exists and is executable, but a venv whose
base interpreter was removed (a Python upgrade, a ``brew cleanup``) still has that
script: only the ``execve`` itself fails. Such a boot must end in a code
``RestartPreventExitStatus`` names, with a refusal note, or systemd re-runs the same
failure every ``RestartSec=5`` while ``pod status`` / ``pod ls`` name no reason.

The boot starts that file once, and kills it at once, before it writes anything, so a
refused boot leaves no sign-in record for a pod that never started. The refusal cases use
real files, so the system itself gives every answer.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)

from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import TERMINAL_BOOT_EXIT_CODES, PodConfig

_REAL_ACCESS = os.access


def _pod(root: Path, monkeypatch: pytest.MonkeyPatch, script: bytes) -> tuple[PodConfig, Path]:
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(root / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(root / "pods"))
    c = PodConfig.load()
    co = _ready_worktree(root, "x")
    rt.pin_checkout(c, "x", co)
    bin_path = prov.venv_bin(co)
    bin_path.write_bytes(script)
    bin_path.chmod(0o755)

    def access(path, mode, *args, **kwargs):  # noqa: ANN001, ANN202
        # The case is what the OS answers when it starts the file, not this earlier check.
        if Path(path) == bin_path and mode == os.X_OK:
            return True
        return _REAL_ACCESS(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", access)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    return c, bin_path


@pytest.fixture
def startable(tmp_path: Path) -> None:
    """For a test whose venv has to start: skip where the temp folder forbids execution."""
    script = tmp_path / "can-start"
    script.write_bytes(b"#!/bin/sh\n")
    script.chmod(0o755)
    try:
        subprocess.run([str(script)], check=True, timeout=60)
    except PermissionError:
        pytest.skip("the temp folder forbids execution (noexec)")


def _boot_refused(c: PodConfig, bin_path: Path) -> None:
    try:
        code = rt.boot(c, "x")
    except OSError as exc:
        pytest.fail(
            f"boot raised {type(exc).__name__}({exc}) out of `pod _run`: the process exits 1, "
            f"a code systemd restarts every 5s, and no refusal note is written "
            f"(refusal_reason={rt.refusal_reason(c, 'x')!r})"
        )
    assert code in TERMINAL_BOOT_EXIT_CODES, code
    reason = rt.refusal_reason(c, "x")
    assert reason is not None, "no refusal note: pod status / pod ls cannot say why"
    assert f"could not exec {bin_path}" in reason, reason
    notes = sorted(p.name for p in c.pods_dir.glob("*.refused"))
    assert notes == ["x.refused"], notes


@requires_posix_pod_lifecycle
@pytest.mark.parametrize(
    "case",
    [
        "interpreter-gone",
        "no-shebang",
        "interpreter-not-executable",
        "interpreter-is-a-folder",
        "interpreter-for-another-cpu",
        "interpreter-path-too-long",
        "interpreter-in-a-link-loop",
        "interpreter-below-a-file",
        "windows-line-ending",
        "broken-program",
        "fifo",
    ],
)
def test_an_unstartable_venv_is_refused_before_the_sign_in_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    interpreter = tmp_path / "python3"
    if case == "interpreter-not-executable":
        interpreter.write_text("", encoding="utf-8")
        interpreter.chmod(0o644)
    if case == "interpreter-is-a-folder":
        interpreter.mkdir()
    if case == "interpreter-for-another-cpu":
        # A complete ELF header whose machine number no host has.
        interpreter.write_bytes(
            b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00\xfe\xfe\x01\x00\x00\x00" + bytes(40)
        )
        interpreter.chmod(0o755)
    if case == "interpreter-path-too-long":
        # A working interpreter behind a first line longer than Linux (256) or macOS (512) reads.
        interpreter = tmp_path.joinpath(*["d" * 150] * 4, "python3")
        interpreter.parent.mkdir(parents=True)
        interpreter.symlink_to("/bin/sh")
    if case == "interpreter-in-a-link-loop":
        interpreter.symlink_to(interpreter)
    if case == "interpreter-below-a-file":
        interpreter.write_text("", encoding="utf-8")
        interpreter = interpreter / "python3"
    scripts = {
        "no-shebang": b"print()\n",
        "windows-line-ending": b"#!/bin/sh\r\n",
        "broken-program": b"\x7fELF\x02\x01\x01\x00",
    }
    script = scripts.get(case, b"#!%s -s\n" % os.fsencode(interpreter))
    c, bin_path = _pod(tmp_path, monkeypatch, script)
    if case == "fifo":
        bin_path.unlink()
        os.mkfifo(bin_path, 0o755)
    monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("the boot reached the exec"))
    _boot_refused(c, bin_path)
    assert not (c.home_dir("x") / pod_sign_in.RECORD_NAME).exists()


@requires_posix_pod_lifecycle
def test_a_passing_host_problem_in_the_check_is_left_to_the_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, bin_path = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")

    def no_memory(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise OSError(errno.ENOMEM, os.strerror(errno.ENOMEM))

    monkeypatch.setattr(prov.subprocess, "Popen", no_memory)
    assert prov.venv_exec_problem(bin_path) is None


@requires_posix_pod_lifecycle
@pytest.mark.usefixtures("startable")
def test_the_check_starts_the_file_the_boot_starts_with_no_environment_and_kills_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is worktree code, and the pod's own environment is not built yet."""
    _, bin_path = _pod(tmp_path, monkeypatch, b"#!/bin/sh\nexec sleep 600\n")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "synthetic-value-of-this-test")
    started: list[tuple[object, object, subprocess.Popen]] = []
    real_popen = subprocess.Popen

    def popen(argv, **kwargs):  # noqa: ANN001, ANN003, ANN202
        child = real_popen(argv, **kwargs)
        started.append((argv[0], kwargs.get("env"), child))
        return child

    monkeypatch.setattr(prov.subprocess, "Popen", popen)
    assert prov.venv_exec_problem(bin_path) is None
    [(program, env, child)] = started
    assert (program, env) == (str(bin_path), {})
    assert child.returncode == -signal.SIGKILL


@requires_posix_pod_lifecycle
@pytest.mark.usefixtures("startable")
@pytest.mark.parametrize("booted_before", [False, True])
def test_a_venv_that_breaks_after_the_check_is_refused_with_no_sign_in_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, booted_before: bool
) -> None:
    c, bin_path = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")
    record = c.home_dir("x") / pod_sign_in.RECORD_NAME
    if booted_before:
        monkeypatch.setattr(os, "execve", lambda *a: None)
        assert rt.boot(c, "x") == 0
        assert record.exists()
    written: list[bool] = []

    def gone(path: str, argv: list[str], env: dict[str, str]) -> None:
        written.append(record.exists())
        raise OSError(errno.ENOENT, os.strerror(errno.ENOENT), path)

    monkeypatch.setattr(os, "execve", gone)
    _boot_refused(c, bin_path)
    assert written == [True], "the exec failed after the boot wrote its record"
    assert not record.exists()


@requires_posix_pod_lifecycle
@pytest.mark.parametrize("exec_errno", [errno.ENOMEM, errno.EAGAIN], ids=["ENOMEM", "EAGAIN"])
@pytest.mark.usefixtures("startable")
def test_a_transient_exec_failure_still_escapes_for_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exec_errno: int
) -> None:
    """An errno the venv's state does not explain (ENOMEM, EAGAIN) is left to the
    service manager's retry: no note, the OSError escapes."""
    c, _ = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")

    def transient(path: str, argv: list[str], env: dict[str, str]) -> None:
        raise OSError(exec_errno, os.strerror(exec_errno))

    monkeypatch.setattr(os, "execve", transient)
    with pytest.raises(OSError) as info:
        rt.boot(c, "x")
    assert info.value.errno == exec_errno
    assert rt.refusal_reason(c, "x") is None


@requires_posix_pod_lifecycle
@pytest.mark.usefixtures("startable")
def test_a_working_venv_still_execs_once_with_no_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, bin_path = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")
    seen: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append((path, argv)))
    assert rt.boot(c, "x") == 0
    # Count only this pod's venv script: another os.execve caller in the worker
    # during the boot does not change the count.
    assert [path for path, _argv in seen if path == str(bin_path)] == [str(bin_path)]
    assert rt.refusal_reason(c, "x") is None

"""A pod whose venv cannot be exec'd refuses with a recorded terminal code.

``boot`` checks that the venv's ``kirocrew`` exists and is executable, but a
venv whose base interpreter was removed (a Python upgrade, a ``brew cleanup``)
still has that script: only the ``execve`` itself fails. Before the fix that
``OSError`` escaped ``boot`` (``except OSError: if not IS_WINDOWS: raise``), so
``kirocrew pod _run`` died with a traceback and exit 1 -- a code outside
``RestartPreventExitStatus`` -- with no refusal note, and systemd re-ran the same
failure every ``RestartSec=5`` while ``pod status`` / ``pod ls`` named no reason.

Every exec here is a ``monkeypatch`` of ``os.execve`` raising the errno under test,
and the venv check's ``os.access`` answers yes for the venv script alone, so no case
depends on the temp folder allowing execution (a noexec mount) or on how the kernel
parses a shebang path.
"""

from __future__ import annotations

import errno
import os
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
        # The venv script passes the boot's exists/X_OK check even on a noexec mount.
        if Path(path) == bin_path and mode == os.X_OK:
            return True
        return _REAL_ACCESS(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", access)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    return c, bin_path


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
    # No gateway started, so no sign-in mode is left for the lend to read.
    assert pod_sign_in.applied_mode(c.home_dir("x")) is None


@requires_posix_pod_lifecycle
@pytest.mark.parametrize(
    "exec_errno",
    [errno.ENOENT, errno.ENOEXEC, errno.EACCES],
    # ENOENT: the shebang's interpreter was removed. ENOEXEC: no shebang.
    # EACCES: the interpreter is there but not executable.
    ids=["interpreter-gone", "no-shebang", "interpreter-not-executable"],
)
def test_an_unexecutable_venv_is_a_recorded_terminal_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exec_errno: int
) -> None:
    c, bin_path = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")

    def failing_exec(path: str, argv: list[str], env: dict[str, str]) -> None:
        raise OSError(exec_errno, os.strerror(exec_errno), path)

    monkeypatch.setattr(os, "execve", failing_exec)
    _boot_refused(c, bin_path)


@requires_posix_pod_lifecycle
@pytest.mark.parametrize("exec_errno", [errno.ENOMEM, errno.EAGAIN], ids=["ENOMEM", "EAGAIN"])
def test_a_transient_exec_failure_still_escapes_for_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exec_errno: int
) -> None:
    """An errno the venv's state does not explain (ENOMEM, EAGAIN) is left to the
    service manager's retry, exactly as before the fix: no note, the OSError escapes."""
    c, _ = _pod(tmp_path, monkeypatch, b"#!/bin/sh\n")

    def transient(path: str, argv: list[str], env: dict[str, str]) -> None:
        raise OSError(exec_errno, os.strerror(exec_errno))

    monkeypatch.setattr(os, "execve", transient)
    with pytest.raises(OSError) as info:
        rt.boot(c, "x")
    assert info.value.errno == exec_errno
    assert rt.refusal_reason(c, "x") is None
    # The service manager's restart writes it again; until then no mode is left.
    assert pod_sign_in.applied_mode(c.home_dir("x")) is None


@requires_posix_pod_lifecycle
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
    assert pod_sign_in.applied_mode(c.home_dir("x")) is not None

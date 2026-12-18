"""``host_local.pid_identity_alive`` and ``host_local.current_process_identity``.

Ported from Kiro Crew's ``test_app_backend_sdk_liveness.py`` and the
``pid_identity_alive`` cases of ``test_crash_dump_store.py``. What is pinned: pid <= 0
(which ``kill`` reads as a process group) and a non-int are refused before anything is
probed; Windows never reaches ``os.kill(pid, 0)``, which terminates the target there; a
foreign pid table answers ``None``; a start identity of the same kind that differs means
the pid was reused, even for this process's own pid; one of another kind is "unknown";
and the exec-supervisor ancestor an in-place restart left behind is not alive.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import pytest
from kirocrew_client.host_local import current_process_identity, liveness, pid_identity_alive

from .host_local_modules import own_view
from .host_local_waits import default_timeout

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="/proc start identity")


@pytest.mark.parametrize(
    ("pid", "error"), [(0, ValueError), (-1, ValueError), (True, TypeError), ("1", TypeError)]
)
def test_a_bad_pid_is_refused_before_anything_is_probed(
    pid: Any, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        own_view(monkeypatch, liveness, "os"), "kill", lambda *a: pytest.fail("probed")
    )
    with pytest.raises(error):
        pid_identity_alive(pid, None, None)


@pytest.mark.parametrize("part", [1, b"x"])
def test_an_identity_part_that_is_not_a_str_is_refused(part: Any) -> None:
    with pytest.raises(TypeError):
        pid_identity_alive(os.getpid(), part, None)
    with pytest.raises(TypeError):
        pid_identity_alive(os.getpid(), None, part)


def test_this_process_is_alive_and_a_reaped_child_is_not() -> None:
    assert pid_identity_alive(os.getpid(), None, None) is True
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(default_timeout())
    assert pid_identity_alive(child.pid, None, None) is False


def test_a_pid_from_another_pid_table_is_unknown() -> None:
    assert pid_identity_alive(os.getpid(), "another-host/pid:[1]", None) is None
    domain, _start = current_process_identity()
    assert pid_identity_alive(os.getpid(), domain, None) is True


@linux_only
def test_a_reused_pid_reads_as_gone_even_when_it_is_ours() -> None:
    domain, start = current_process_identity()
    assert start is not None and start.isdigit()
    assert pid_identity_alive(os.getpid(), domain, start) is True
    assert pid_identity_alive(os.getpid(), domain, str(int(start) + 1)) is False


def test_a_start_identity_of_another_kind_is_unknown_not_different(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(liveness, "_process_start_id", lambda pid: "12345")
    assert pid_identity_alive(os.getpid(), None, "Mon Dec 14 10:00:00 2026") is True


def _no_kernel32(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("no kernel32 here")


def test_windows_never_calls_os_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    """``os.kill(pid, 0)`` TERMINATES the target on Windows. With no kernel32 to ask (a
    stub, on every host, so a real Windows probe never sees the made-up pid), the
    Windows probe answers "unknown", which reads as existing."""
    monkeypatch.setattr(liveness, "IS_POSIX", False)
    monkeypatch.setattr(
        own_view(monkeypatch, liveness, "ctypes"), "WinDLL", _no_kernel32, raising=False
    )
    monkeypatch.setattr(
        own_view(monkeypatch, liveness, "os"), "kill", lambda *a: pytest.fail("os.kill on Windows")
    )
    monkeypatch.setattr(liveness, "_is_exec_supervisor_of_this_process", lambda pid: False)
    assert liveness.pid_exists(4242) is True
    assert pid_identity_alive(4242, None, None) is True
    assert liveness._pid_liveness(2**40) == "unsignalable"


def _ancestry(monkeypatch: pytest.MonkeyPatch, chain: dict[int, tuple[int, str | None]]) -> None:
    """*chain*: pid -> (parent, image). This process's parent is the first key."""
    first = next(iter(chain))
    monkeypatch.setattr(own_view(monkeypatch, liveness, "os"), "getppid", lambda: first)
    monkeypatch.setattr(liveness, "_get_ppid", lambda pid: chain.get(pid, (-1, None))[0])
    monkeypatch.setattr(
        liveness, "_process_executable_path", lambda pid: chain.get(pid, (0, None))[1]
    )
    monkeypatch.setattr(liveness, "pid_exists", lambda pid: True)


def test_the_exec_supervisor_left_by_a_restart_is_not_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ancestry(monkeypatch, {500: (400, "/usr/bin/toolbox-exec"), 400: (1, "/sbin/init")})
    assert pid_identity_alive(500, None, None) is False


def test_a_python_ancestor_or_a_python_process_between_keeps_its_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ancestry(monkeypatch, {500: (400, "/usr/bin/python3.12"), 400: (1, "/usr/bin/launcher")})
    assert pid_identity_alive(500, None, None) is True
    assert pid_identity_alive(400, None, None) is True  # a Python process lies between


def test_an_unreadable_image_keeps_the_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    _ancestry(monkeypatch, {500: (1, None)})
    assert pid_identity_alive(500, None, None) is True

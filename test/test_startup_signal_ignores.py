"""A command a Python exec layer starts gets SIGPIPE and SIGXFSZ at their defaults.

CPython ignores both signals at startup, and an ignored signal stays ignored across
``exec``. The spawn shim and the namespace launcher are each a Python process that execs
the command, so each sets the two back to the default first: a shell pipeline's writer
then ends on SIGPIPE, as it does in the user's own shell, instead of looping on EPIPE.
Every other disposition the layer was handed reaches the command as it was, and an exec
that does not happen leaves both ignored again for the layer's own failure report.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from test_sandbox_launcher_program import launch, refusal

from kiro_crew import _spawn_exec_shim as shim
from kiro_crew import sandbox_launcher_program as program
from kiro_crew.sandbox import RLIMIT_PROFILE_TOOL, popen_limited, spawn_shim_argv
from kiro_crew.testing.wait import default_timeout

#: The two signals CPython ignores at startup, then SIGHUP, which ``nohup`` ignores on
#: purpose and which every layer must hand on as it was handed.
_WATCHED = ("SIGPIPE", "SIGXFSZ", "SIGHUP")
#: What the command must start with, while SIGHUP is ignored in the layer's parent.
_AT_EXEC = {"SIGPIPE": signal.SIG_DFL, "SIGXFSZ": signal.SIG_DFL, "SIGHUP": signal.SIG_IGN}
#: What the layer must be left with when its exec does not happen.
_AFTER_A_FAILED_EXEC = dict.fromkeys(_WATCHED, signal.SIG_IGN)


def _dispositions() -> dict[str, object]:
    return {name: signal.getsignal(getattr(signal, name)) for name in _WATCHED}


@pytest.fixture
def sighup_ignored():
    """SIGHUP ignored in this process, as ``nohup`` leaves it, for one test."""
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    yield
    signal.signal(signal.SIGHUP, previous)


@pytest.mark.skipif(os.name != "posix", reason="the spawn shim runs on POSIX only")
def test_the_shim_execs_with_the_startup_ignores_at_their_defaults(sighup_ignored) -> None:
    seen: list[dict[str, object]] = []

    def fake_execv(_path: bytes, _argv: list[bytes]) -> None:
        seen.append(_dispositions())
        raise OSError(errno.EACCES, "stop here")

    class ShimOs:  # the shim's own ``os`` binding; the real module stays untouched
        execv = staticmethod(fake_execv)

        def __getattr__(self, name: str) -> object:
            return getattr(os, name)

    with patch.object(shim, "os", ShimOs()):
        assert shim.main(["--", "/bin/true"]) == 127
    assert seen == [_AT_EXEC]
    assert _dispositions() == _AFTER_A_FAILED_EXEC


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
def test_the_launcher_execs_the_agent_with_the_startup_ignores_at_their_defaults(
    tmp_path: Path, sighup_ignored
) -> None:
    seen: list[dict[str, object]] = []

    def refuse(_file: str, _args: list[str]) -> None:
        seen.append(_dispositions())
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    run = launch(tmp_path)
    run.execvp = refuse
    line = refusal(program.exec_agent, run, ["/opt/tools/bin/gh"])
    assert line is not None and line.startswith("sandbox: FATAL — cannot exec")
    assert seen == [_AT_EXEC]
    assert _dispositions() == _AFTER_A_FAILED_EXEC


@pytest.mark.skipif(sys.platform != "linux", reason="reads the child's /proc/self/status")
@pytest.mark.xdist_group("spawn_exec_shim_real_child")
def test_a_limited_spawn_starts_with_only_the_startup_ignores_released(
    tmp_path: Path, sighup_ignored
) -> None:
    assert spawn_shim_argv(RLIMIT_PROFILE_TOOL), "no shim to start the command through"
    proc = popen_limited(
        [
            "/bin/sh",
            "-c",
            'while read -r k v; do if [ "$k" = SigIgn: ]; then echo "$k $v"; fi; done'
            " </proc/self/status",
        ],
        stdout=subprocess.PIPE,
        cwd=tmp_path,
    )
    out, _ = proc.communicate(timeout=default_timeout())
    mask = int(out.split()[1], 16)
    ignored = {name: bool(mask >> (getattr(signal, name) - 1) & 1) for name in _WATCHED}
    assert ignored == {"SIGPIPE": False, "SIGXFSZ": False, "SIGHUP": True}

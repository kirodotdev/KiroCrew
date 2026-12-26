"""``run_harness_child`` bounds a masked child from its start and still stops a hang.

A stand-in launcher (``mask_launcher_stand_in``) plays the Windows harness mask's
launcher on every platform.
"""

from __future__ import annotations

import subprocess

import mask_launcher_stand_in
import pytest

from kiro_crew import platform_compat, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.acp import mask_child_run

_CHILD_LIMIT_S = 2.0
_LABELLING_S = 4.0


@pytest.fixture
def masked_argv(monkeypatch, tmp_path):
    return mask_launcher_stand_in.install(monkeypatch, tmp_path)


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return mask_child_run.run_harness_child(
        argv,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_CHILD_LIMIT_S,  # flake-ok: the limit under test
    )


def test_the_stand_in_writes_the_launchers_own_started_line() -> None:
    assert mask_launcher_stand_in.STARTED_LINE == launcher.STARTED_LINE


def test_a_child_that_hangs_after_it_starts_is_still_stopped(monkeypatch, masked_argv) -> None:
    killed: list[int] = []
    kill = platform_compat.kill_popen_tree
    monkeypatch.setattr(
        platform_compat, "kill_popen_tree", lambda proc: (killed.append(proc.pid), kill(proc))
    )
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(masked_argv("hang", labelling=_LABELLING_S))
    assert len(killed) == 1
    assert _CHILD_LIMIT_S < excinfo.value.timeout < mask_child_run.WINDOWS_MASK_PREPARE_TIMEOUT_SECS
    assert (excinfo.value.output, excinfo.value.stderr) == ("", "child warning\n")
    assert excinfo.value.timeout == round(excinfo.value.timeout, 1)


def test_an_interrupted_wait_stops_the_tree_and_reraises(monkeypatch, masked_argv) -> None:
    class Interrupted(BaseException):
        pass

    class InterruptedLauncher(subprocess.Popen):
        polled = False

        def poll(self):
            if not InterruptedLauncher.polled:
                InterruptedLauncher.polled = True
                raise Interrupted
            return super().poll()

    killed: list[int] = []
    kill = platform_compat.kill_popen_tree
    monkeypatch.setattr(mask_child_run.subprocess, "Popen", InterruptedLauncher)
    monkeypatch.setattr(
        platform_compat, "kill_popen_tree", lambda proc: (killed.append(proc.pid), kill(proc))
    )
    with pytest.raises(Interrupted):
        _run(masked_argv("never-starts", labelling=0.0))
    assert len(killed) == 1


def test_a_reader_that_cannot_start_stops_the_tree(monkeypatch, masked_argv) -> None:
    class NoThread(RuntimeError):
        pass

    start = mask_child_run.threading.Thread.start

    def stderr_reader_fails(self):
        if getattr(self, "_target", None) is mask_child_run._read_stderr:
            raise NoThread
        start(self)

    killed: list[int] = []
    kill = platform_compat.kill_popen_tree
    monkeypatch.setattr(mask_child_run.threading.Thread, "start", stderr_reader_fails)
    monkeypatch.setattr(
        platform_compat, "kill_popen_tree", lambda proc: (killed.append(proc.pid), kill(proc))
    )
    with pytest.raises(NoThread):
        _run(masked_argv("never-starts", labelling=0.0))
    assert len(killed) == 1


def test_only_an_argv_mask_argv_builds_runs_the_launcher() -> None:
    prefix = sandbox_windows._launcher_prefix()
    assert sandbox_windows.launches_mask([*prefix, "plan.json", "opencode", "--version"])
    assert not sandbox_windows.launches_mask(prefix)
    assert not sandbox_windows.launches_mask(["opencode", "--version", *prefix])
    assert not sandbox_windows.launches_mask(["python", *prefix[1:], "plan.json", "opencode"])


def test_a_keeper_walk_after_the_child_exits_is_allowed_for(masked_argv) -> None:
    completed = _run(masked_argv("walks-again", output="1.19.6", labelling=_LABELLING_S))
    assert (completed.returncode, completed.stdout) == (0, "1.19.6")


def test_a_launcher_that_never_starts_the_child_is_bounded(monkeypatch, masked_argv) -> None:
    monkeypatch.setattr(
        mask_child_run, "WINDOWS_MASK_PREPARE_TIMEOUT_SECS", _LABELLING_S
    )  # flake-ok: the labelling bound under test
    killed: list[int] = []
    kill = platform_compat.kill_popen_tree
    monkeypatch.setattr(
        platform_compat, "kill_popen_tree", lambda proc: (killed.append(proc.pid), kill(proc))
    )
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(masked_argv("never-starts", labelling=0.0))
    assert excinfo.value.timeout == _LABELLING_S
    assert len(killed) == 1


def test_a_launcher_refusal_returns_its_exit_and_reason(masked_argv) -> None:
    completed = _run(masked_argv("refuse", labelling=0.0))
    assert completed.returncode == launcher.EXIT_REFUSED
    assert "could not be protected" in completed.stderr


def test_the_started_line_is_not_part_of_the_childs_stderr(masked_argv) -> None:
    completed = _run(masked_argv("version", output="1.19.6", labelling=0.0))
    assert completed.returncode == 0
    assert completed.stdout == "1.19.6"
    assert completed.stderr == "child warning\n"


def test_an_unmasked_child_runs_as_before(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "1.19.6", "")

    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", run)
    completed = mask_child_run.run_harness_child(
        ["opencode", "--version"],
        timeout=15.0,
        text=True,  # flake-ok: passed through, never waited on
    )
    assert completed.stdout == "1.19.6"
    assert seen == {
        "argv": ["opencode", "--version"],
        "capture_output": True,
        "timeout": 15.0,
        "text": True,
    }

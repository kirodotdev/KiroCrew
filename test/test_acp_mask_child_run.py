"""``run_harness_child`` bounds a masked child from its start and still stops a hang.

A stand-in launcher (``mask_launcher_stand_in``) plays the Windows harness mask's
launcher on every platform.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from collections import deque
from types import SimpleNamespace

import mask_launcher_stand_in
import pytest

from kiro_crew import platform_compat, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.acp import mask_child_run
from kiro_crew.acp.harness.version_check import stderr_detail, version_check_outcome
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CHILD_LIMIT_S = 2.0
_LABELLING_S = 4.0


@pytest.fixture
def launcher_double(monkeypatch, tmp_path):
    return mask_launcher_stand_in.install_double(monkeypatch, tmp_path)


@pytest.fixture
def masked_argv(launcher_double):
    return launcher_double[0]


@pytest.fixture
def killed(launcher_double):
    return launcher_double[1]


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


def test_every_case_bounds_the_labelling_below_the_test_timeout(masked_argv) -> None:
    assert mask_child_run.WINDOWS_MASK_PREPARE_TIMEOUT_SECS <= FALLBACK_TIMEOUT_SECS


def test_a_child_that_hangs_after_it_starts_is_still_stopped(masked_argv, killed) -> None:
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(masked_argv("hang", labelling=_LABELLING_S))
    assert len(killed) == 1
    assert _CHILD_LIMIT_S < excinfo.value.timeout < mask_child_run.WINDOWS_MASK_PREPARE_TIMEOUT_SECS
    assert (excinfo.value.output, excinfo.value.stderr) == ("", "child warning\n")
    assert excinfo.value.timeout == round(excinfo.value.timeout, 1)


def test_an_interrupted_wait_stops_the_tree_and_reraises(monkeypatch, masked_argv, killed) -> None:
    class Interrupted(BaseException):
        pass

    class InterruptedLauncher(mask_launcher_stand_in.FakeLauncher):
        polled = False

        def poll(self):
            if not InterruptedLauncher.polled:
                InterruptedLauncher.polled = True
                raise Interrupted
            return super().poll()

    monkeypatch.setattr(mask_child_run.subprocess, "Popen", InterruptedLauncher)
    with pytest.raises(Interrupted):
        _run(masked_argv("never-starts", labelling=0.0))
    assert len(killed) == 1


def test_a_reader_that_cannot_start_stops_the_tree(monkeypatch, masked_argv, killed) -> None:
    class NoThread(RuntimeError):
        pass

    start = mask_child_run.threading.Thread.start

    def stderr_reader_fails(self):
        if getattr(self, "_target", None) is mask_child_run._read_stderr:
            raise NoThread
        start(self)

    monkeypatch.setattr(mask_child_run.threading.Thread, "start", stderr_reader_fails)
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


def test_a_launcher_that_never_starts_the_child_is_bounded(
    monkeypatch, masked_argv, killed
) -> None:
    monkeypatch.setattr(
        mask_child_run, "WINDOWS_MASK_PREPARE_TIMEOUT_SECS", _LABELLING_S
    )  # flake-ok: the labelling bound under test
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


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_a_real_launcher_child_is_timed_from_its_started_line(monkeypatch, tmp_path) -> None:
    argv = mask_launcher_stand_in.install(monkeypatch, tmp_path)
    completed = _run(argv("walks-again", output="1.19.6", labelling=_LABELLING_S))
    assert (completed.returncode, completed.stdout) == (0, "1.19.6")
    assert completed.stderr == "child warning\n"


def test_stdout_past_its_bound_refuses_the_run(monkeypatch, masked_argv) -> None:
    monkeypatch.setattr(mask_child_run, "_STDOUT_MAX_CHARS", 64)
    monkeypatch.setattr(mask_child_run, "_STDERR_TAIL_CHARS", 64)
    monkeypatch.setattr(mask_child_run, "_READ_CHARS", 16)
    with pytest.raises(
        mask_child_run.ChildOutputRefused, match="more than 64 characters"
    ) as excinfo:
        _run(masked_argv("noisy", output="100", labelling=0.0))
    outcome = version_check_outcome("opencode", excinfo.value, 0.0)
    assert outcome == "the child wrote more than 64 characters to stdout"


def test_output_still_open_past_the_drain_wait_refuses_the_run(monkeypatch, masked_argv) -> None:
    launched: list[mask_launcher_stand_in.FakeLauncher] = []

    class HeldLauncher(mask_launcher_stand_in.FakeLauncher):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            launched.append(self)

    monkeypatch.setattr(mask_child_run.subprocess, "Popen", HeldLauncher)
    monkeypatch.setattr(mask_child_run, "_DRAIN_SECS", 0)
    try:
        with pytest.raises(mask_child_run.ChildOutputRefused, match="did not close") as excinfo:
            _run(masked_argv("holds-output", labelling=0.0))
    finally:
        for proc in launched:
            proc.release()
    outcome = version_check_outcome("opencode", excinfo.value, 0.0)
    assert outcome == "the child's output did not close after it exited"


def test_a_stderr_past_its_tail_is_withheld_whole(monkeypatch, masked_argv) -> None:
    monkeypatch.setattr(mask_child_run, "_STDERR_TAIL_CHARS", 64)
    completed = _run(masked_argv("noisy", output="100", labelling=0.0))
    assert completed.returncode == 0
    assert len(completed.stdout) == 100
    assert completed.stderr == mask_child_run.STDERR_DISCARDED


def test_an_eviction_while_the_tail_is_joined_still_withholds_it() -> None:
    discarded = threading.Event()

    class Evicting(deque):
        def __iter__(self):
            discarded.set()
            return super().__iter__()

    stderr = Evicting(["tail\n"])
    assert mask_child_run._stderr_text(stderr, discarded) == mask_child_run.STDERR_DISCARDED


def test_a_withheld_stderr_is_named_once_in_the_refusal_and_the_log(caplog) -> None:
    withheld = mask_child_run.STDERR_DISCARDED
    assert stderr_detail("exit 1", withheld) == f"exit 1: {withheld}"
    exc = subprocess.CalledProcessError(1, ["opencode"], stderr=withheld)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        assert version_check_outcome("opencode", exc, 0.0, record_stderr=True) == "exited 1"
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert logged.count(withheld) == 1, logged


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


class _Lines:
    def __init__(self, lines):
        self._lines = [f"{line}\n".encode() for line in lines]

    async def readline(self):
        return self._lines.pop(0) if self._lines else b""


@pytest.mark.asyncio
async def test_a_session_client_keeps_and_warns_nothing_for_the_started_line(caplog) -> None:
    from kiro_crew.acp.client import AcpClient

    client = AcpClient()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp"):
        await client._drain_stderr(_Lines([launcher.STARTED_LINE, "real error"]))
    assert list(client._stderr_lines) == ["real error"]
    logged = [r.getMessage() for r in caplog.records]
    assert any("real error" in line for line in logged), logged
    assert all(launcher.STARTED_LINE not in line for line in logged), logged


@pytest.mark.asyncio
async def test_a_session_runtime_keeps_nothing_for_the_started_line(caplog) -> None:
    from kiro_crew.acp.runtime import AcpRuntime

    runtime = AcpRuntime.__new__(AcpRuntime)
    runtime.recording_allowed = True
    runtime._stderr_lines = []
    runtime._saw_auth_failure = False
    runtime._saw_sandbox_init_failure = False
    runtime._saw_delegate_launch_failure = False
    runtime._initialized = False
    runtime._first_session_ready = False
    runtime._process = SimpleNamespace(stderr=_Lines([launcher.STARTED_LINE, "real error"]))
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.acp"):
        await runtime._drain_stderr()
    assert runtime._stderr_lines == ["real error"]
    logged = [r.getMessage() for r in caplog.records]
    assert any("real error" in line for line in logged), logged
    assert all(launcher.STARTED_LINE not in line for line in logged), logged


def test_the_strands_refusal_tail_leaves_out_the_started_line() -> None:
    from kiro_crew.acp.harness import strands_readback

    stderr = f"{launcher.STARTED_LINE}\nreal error\n".encode()
    assert strands_readback.stderr_tail(stderr) == "real error"

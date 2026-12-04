"""A start refused because the user systemd manager was exiting starts again once it is over.

With linger off, logind stops the account's ``user@<uid>.service`` at its last logout.
The manager kills the runtimes in its scopes, and while its exit runs it refuses
every new scope (``Failed to start transient scope unit: ... is destructive``). The
killed chat's recovery respawns inside that window. These tests pin that such a start
is retried once after the exit, that no other death is, and that both start drivers
take the same path. The wait's clock and sleep are injected; nothing here sleeps.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import runtime_spawn_launch as rt_launch
from kiro_crew.acp import scope_admission, user_manager_exit
from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeDead
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

_UNIT = "kirocrew-rt-0123456789abcdef.scope"
#: systemd-run's line on a manager whose exit is running (systemd 252, AL2023).
_DESTRUCTIVE = (
    "Failed to start transient scope unit: Transaction for "
    f"{_UNIT}/start is destructive (systemd-exit.service has 'start' job queued, "
    "but 'stop' is included in transaction)."
)
_REAL_WAIT = scope_admission.wait_for_admission


def _refused() -> AcpRuntimeDead:
    death = AcpRuntimeDead("the agent process exited during the scope admission wait")
    death.scope_start_refused = True
    return death


# --------------------------------------------------------------------------- #
# The refusal is recognised from systemd-run's own line, and only from it.
# --------------------------------------------------------------------------- #


def _runtime_with_exited_scope(tmp_path: Path, refused: bool) -> tuple[AcpRuntime, MagicMock]:
    rt = AcpRuntime(work_dir=tmp_path / "wd")
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._scope_unit = _UNIT
    rt._saw_scope_refused = refused
    return rt, proc


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [True, False])
async def test_an_exit_at_admission_carries_the_sinks_refusal_latch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    rt, proc = _runtime_with_exited_scope(tmp_path, refused)

    async def _gone(_pid: int) -> str:
        proc.returncode = 1
        raise FileNotFoundError("/proc/<pid>/cgroup")

    clock = ManualClock(monotonic_start=1000.0)

    async def _sleep(seconds: float) -> None:
        clock.sleep(seconds)
        await asyncio.sleep(0)

    monkeypatch.setattr(
        scope_admission,
        "wait_for_admission",
        functools.partial(_REAL_WAIT, read_cgroup=_gone, clock=clock.monotonic, sleep=_sleep),
    )

    with pytest.raises(AcpRuntimeDead) as raised:
        await finished(rt_launch._admit_scope(rt), "the scope admission")

    assert raised.value.scope_start_refused is refused


@pytest.mark.asyncio
@pytest.mark.parametrize("line, latched", [(_DESTRUCTIVE, True), ("kiro-cli: boom", False)])
async def test_the_runtime_sink_latches_the_refusal_for_a_session_that_keeps_no_stderr(
    line: str, latched: bool
) -> None:
    from types import SimpleNamespace

    from kiro_crew.acp import runtime_liveness

    reader = asyncio.StreamReader()
    reader.feed_data(f"noise\n{line}\n".encode())
    reader.feed_eof()
    runtime = SimpleNamespace(
        _process=SimpleNamespace(stderr=reader),
        recording_allowed=False,
        _acp_backend="",
        _stderr_lines=[],
        _first_session_ready=False,
        _saw_auth_failure=False,
        _saw_sandbox_init_failure=False,
        _saw_delegate_launch_failure=False,
        _saw_kas_engine_refusal=False,
        _saw_scope_refused=False,
    )
    await finished(runtime_liveness._drain_stderr(runtime), "the stderr drain")
    assert runtime._stderr_lines == [], "a restricted session keeps no stderr"
    assert runtime._saw_scope_refused is latched


@pytest.mark.asyncio
@pytest.mark.parametrize("line, latched", [(_DESTRUCTIVE, True), ("kiro-cli: boom", False)])
async def test_the_client_sink_latches_the_refusal_for_a_session_that_keeps_no_stderr(
    tmp_path: Path, line: str, latched: bool
) -> None:
    from kiro_crew.acp.client import AcpClient

    client = AcpClient(work_dir=tmp_path)
    client.memory_mode = "temporary"
    reader = asyncio.StreamReader()
    reader.feed_data(f"noise\n{line}\n".encode())
    reader.feed_eof()
    await finished(client._drain_stderr(reader), "the stderr drain")
    assert list(client._stderr_lines) == [], "a restricted session keeps no stderr"
    assert client._saw_scope_refused is latched


# --------------------------------------------------------------------------- #
# settle: turn linger on, then wait for an exiting manager, under a bound.
# --------------------------------------------------------------------------- #


async def _settle(states: list[str], bound_s: float = 30.0):
    """Run ``settle`` on a manual clock; *states* are the manager's words in turn."""
    clock = ManualClock(monotonic_start=50.0)
    calls: list[str] = []

    async def _sleep(seconds: float) -> None:
        clock.sleep(seconds)
        await asyncio.sleep(0)

    def _state() -> str:
        calls.append("state")
        return states.pop(0) if len(states) > 1 else states[0]

    def _expire() -> None:
        calls.append("expire")

    outcome = await finished(
        user_manager_exit.settle(
            state=_state,
            expire=_expire,
            clock=clock.monotonic,
            sleep=_sleep,
            bound_s=bound_s,
        ),
        "the settle",
    )
    return outcome, calls, clock


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["running", ""])
async def test_a_manager_that_is_not_stopping_is_not_waited_for(word: str) -> None:
    outcome, calls, clock = await _settle([word])
    assert outcome == user_manager_exit.NOT_EXITING
    assert calls == ["state", "expire"], "the probe re-reads the host after any refusal"
    assert clock.monotonic() == 50.0


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["", "running", "starting"])
async def test_a_stopping_manager_is_waited_for_until_it_stops_stopping(after: str) -> None:
    outcome, calls, clock = await _settle(["stopping", "stopping", "stopping", after])
    assert outcome == user_manager_exit.SETTLED
    assert calls.count("state") == 4
    assert calls[-1] == "expire", "the retry must not trust the dead manager's sockets"
    assert clock.monotonic() == pytest.approx(50.75)


@pytest.mark.asyncio
async def test_an_exit_that_outlasts_the_bound_ends_the_wait() -> None:
    outcome, calls, clock = await _settle(["stopping"], bound_s=2.0)
    assert outcome == user_manager_exit.BOUND
    assert calls[-1] == "expire"
    assert clock.monotonic() == pytest.approx(52.0)


# --------------------------------------------------------------------------- #
# AcpRuntime: the start that met the refusal starts once more.
# --------------------------------------------------------------------------- #


def _scripted_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *results: BaseException | None
) -> tuple[AcpRuntime, list[str]]:
    """A runtime whose ``_spawn_admitted`` raises or returns *results* in turn."""
    rt = AcpRuntime(work_dir=tmp_path / "wd")
    calls: list[str] = []
    queue = list(results)

    async def _spawn_admitted() -> None:
        calls.append("spawn")
        result = queue.pop(0)
        if result is not None:
            raise result

    async def _revive() -> bool:
        calls.append("revive")
        return True

    async def _settle() -> str:
        calls.append("settle")
        return user_manager_exit.SETTLED

    monkeypatch.setattr(rt, "_spawn_admitted", _spawn_admitted)
    monkeypatch.setattr(rt, "_revive_after_failed_start", _revive)
    monkeypatch.setattr(user_manager_exit, "settle", _settle)
    return rt, calls


@pytest.mark.asyncio
async def test_a_refused_scope_starts_again_after_the_manager_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), None)

    await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn", "settle", "revive", "spawn"]


@pytest.mark.asyncio
async def test_a_second_refusal_is_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), _refused())

    with pytest.raises(AcpRuntimeDead):
        await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn", "settle", "revive", "spawn"]


@pytest.mark.asyncio
async def test_any_other_death_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, AcpRuntimeDead("crashed"), None)

    with pytest.raises(AcpRuntimeDead, match="crashed"):
        await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn"]


@pytest.mark.asyncio
async def test_a_start_that_cannot_be_revived_keeps_its_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), None)

    async def _not_revived() -> bool:
        calls.append("revive")
        return False

    monkeypatch.setattr(rt, "_revive_after_failed_start", _not_revived)

    with pytest.raises(AcpRuntimeDead):
        await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn", "settle", "revive"]


@pytest.mark.asyncio
async def test_a_remote_workspace_handle_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), None)
    rt._remote_workspace = object()

    with pytest.raises(AcpRuntimeDead):
        await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn"], "its failed start closed the relay; the next handle retries"


def test_a_refused_scope_is_not_an_engine_failure() -> None:
    from kiro_crew.acp.runtime_spawn_entry import _engine_start_failure

    assert _engine_start_failure(AcpRuntimeDead("crashed")) is True
    assert _engine_start_failure(_refused()) is False


def test_the_death_is_not_refused_by_default() -> None:
    assert AcpRuntimeDead("x").scope_start_refused is False


# --------------------------------------------------------------------------- #
# The default readers settle uses: the manager's word and the probe expiry.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "outcome, word",
    [
        (subprocess.CompletedProcess([], 1, "stopping\n", ""), "stopping"),
        (subprocess.CompletedProcess([], 1, None, "Failed to connect to bus"), ""),
        (subprocess.TimeoutExpired(["systemctl"], 5), ""),
        (OSError("no such file"), ""),
    ],
)
def test_the_managers_word_is_its_stdout_or_nothing(
    monkeypatch: pytest.MonkeyPatch, outcome: object, word: str
) -> None:
    from kiro_crew import platform_compat

    argvs: list[list[str]] = []

    def _run(argv: list[str], **_kw: object) -> object:
        argvs.append(argv)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(user_manager_exit.subprocess, "run", _run)
    assert user_manager_exit.manager_state() == word
    assert argvs == [["/usr/bin/systemctl", "--user", "is-system-running"]]


def test_no_trusted_systemctl_reads_as_no_word(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda _name: None)
    assert user_manager_exit.manager_state() == ""


def test_the_default_expiry_reaches_the_cgroup_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import sandbox_cgroup

    calls: list[str] = []
    monkeypatch.setattr(sandbox_cgroup, "expire_cgroup_scope_probe", lambda: calls.append("x"))
    user_manager_exit._expire_probe()
    assert calls == ["x"]

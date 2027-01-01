"""A start refused because the user systemd manager was exiting starts again once it is over.

With linger off, logind stops the account's ``user@<uid>.service`` at its last logout.
The manager kills the runtimes in its scopes, and while its exit runs it refuses
every new scope, and for a moment after it no bus answers. The killed chat's
recovery respawns inside that window. These tests pin that such a start is retried
once after the exit, whatever systemd-run printed, that a scope refused by a manager
that is up is not, and that both start drivers take the same path. The wait's clock and sleep are injected; nothing here sleeps.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
from pathlib import Path
from typing import Any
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
# The refusal is recognised by the manager's state, never by systemd-run's words.
# --------------------------------------------------------------------------- #

#: What ``systemd-run --user --scope`` prints when it cannot make the scope, by how far
#: the manager's exit got. The first four were produced on AL2023 (systemd 252) at the
#: account's last logout; the rest are read from systemd's ``src/run/run.c`` and
#: ``src/shared/bus-wait-for-jobs.c`` (v219 for AL2, v245/v249/v252/v255 for Ubuntu
#: 20.04-24.04 and AL2023). None of them is read: the decision ignores stderr.
_SCOPE_FAILURE_LINES = {
    "destructive": _DESTRUCTIVE,
    "bus_refused": "Failed to connect to bus: Connection refused",
    "bus_gone": "Failed to connect to bus: No such file or directory",
    "bus_denied": "Failed to connect to bus: Permission denied",
    "bus_old_systemd": "Failed to create bus connection: No such file or directory",
    "bus_terminated": "Warning! D-Bus connection terminated.",
    "job_cancelled": f"Job for {_UNIT} canceled.",
    "wait_failed": "Failed to wait for response: Connection reset by peer",
    "policy": f"Failed to start transient scope unit: Unit {_UNIT} has a bad unit file setting.",
}
#: ``is-system-running``'s word at the exit, and whether no scope could be made then.
_MANAGER_WORDS = [
    ("stopping", True),
    ("", True),
    ("initializing", True),
    ("starting", True),
    ("offline", True),
    ("running", False),
    ("degraded", False),
]


def _runtime_with_exited_scope(tmp_path: Path, line: str) -> tuple[AcpRuntime, MagicMock]:
    rt = AcpRuntime(work_dir=tmp_path / "wd")
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._scope_unit = _UNIT
    rt._stderr_lines = [line]
    return rt, proc


@pytest.mark.asyncio
@pytest.mark.parametrize("word, refused", _MANAGER_WORDS)
@pytest.mark.parametrize(
    "line", list(_SCOPE_FAILURE_LINES.values()), ids=list(_SCOPE_FAILURE_LINES)
)
async def test_a_runtime_exit_at_admission_is_refused_exactly_when_the_manager_is_not_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, word: str, refused: bool
) -> None:
    rt, proc = _runtime_with_exited_scope(tmp_path, line)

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
    monkeypatch.setattr(user_manager_exit, "manager_state", lambda: word)

    with pytest.raises(AcpRuntimeDead) as raised:
        await finished(rt_launch._admit_scope(rt), "the scope admission")

    assert raised.value.scope_start_refused is refused
    assert raised.value.user_manager_starting is (word in ("initializing", "starting"))


@pytest.mark.asyncio
@pytest.mark.parametrize("word, refused", _MANAGER_WORDS)
@pytest.mark.parametrize(
    "line", list(_SCOPE_FAILURE_LINES.values()), ids=list(_SCOPE_FAILURE_LINES)
)
async def test_a_client_exit_at_admission_is_refused_exactly_when_the_manager_is_not_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, word: str, refused: bool
) -> None:
    from kiro_crew.acp import client_start
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.transport_errors import AcpProcessDied

    client = AcpClient(work_dir=tmp_path)
    client.memory_mode = "temporary"
    client._stderr_lines.append(line)
    proc = MagicMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    client._process = proc
    client._scope_unit = _UNIT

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
    monkeypatch.setattr(client, "_settle_stderr", AsyncMock())
    monkeypatch.setattr(user_manager_exit, "manager_state", lambda: word)

    with pytest.raises(AcpProcessDied) as raised:
        await finished(client_start._admit_scope(client), "the scope admission")

    assert raised.value.scope_start_refused is refused
    assert raised.value.user_manager_starting is (word in ("initializing", "starting"))


@pytest.mark.asyncio
async def test_the_manager_is_read_off_the_event_loop_once() -> None:
    reads: list[str] = []

    def _state() -> str:
        reads.append("read")
        return "stopping"

    death = AcpRuntimeDead("x")
    await finished(user_manager_exit.mark_refusal(death, _state), "the read")
    assert death.scope_start_refused is True
    assert reads == ["read"]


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
async def test_the_probe_expiry_runs_off_the_event_loop() -> None:
    import threading

    loop_thread = threading.current_thread()
    seen: list[threading.Thread] = []

    await finished(
        user_manager_exit.settle(
            state=lambda: "running",
            expire=lambda: seen.append(threading.current_thread()),
        ),
        "the settle",
    )

    assert seen and seen[0] is not loop_thread, "the expiry takes a lock a refresh holds"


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

    with pytest.raises(AcpRuntimeDead) as raised:
        await finished(rt.spawn(), "the spawn")

    assert calls == ["spawn", "settle", "revive", "spawn"]
    assert raised.value.scope_start_refused is True
    assert "loginctl enable-linger" in str(raised.value), "a dead end names the way forward"


@pytest.mark.asyncio
async def test_a_second_refusal_while_the_manager_starts_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _refused()
    second.user_manager_starting = True
    rt, _calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), second)

    with pytest.raises(AcpRuntimeDead) as raised:
        await finished(rt.spawn(), "the spawn")

    assert "user manager is still starting" in str(raised.value)
    assert "enable-linger" not in str(raised.value), "a starting manager did not log out"
    assert raised.value.scope_start_refused is True
    assert raised.value.user_manager_starting is True


@pytest.mark.asyncio
async def test_a_retry_that_dies_otherwise_keeps_its_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, calls = _scripted_runtime(tmp_path, monkeypatch, _refused(), AcpRuntimeDead("crashed"))

    with pytest.raises(AcpRuntimeDead, match="^crashed$"):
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


# --------------------------------------------------------------------------- #
# Shared Crew hard-limit mode: no start after a refused scope runs without a scope.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_hard_mode_refuses_before_waiting_or_reading_the_manager() -> None:
    from kiro_crew.shared_crew.containment import ContainmentUnavailable

    calls: list[str] = []
    with pytest.raises(ContainmentUnavailable) as raised:
        await finished(
            user_manager_exit.settle(
                state=lambda: calls.append("state") or "running",
                expire=lambda: calls.append("expire"),
                hard_refusal=lambda: "hard_limits: not retried",
            ),
            "the settle",
        )
    assert calls == [], "hard mode does not wait for, or re-check, the next manager"
    assert raised.value.reason == "hard_limits: not retried"


@pytest.mark.parametrize("hard", [True, False])
def test_hard_mode_never_retries_and_off_always_may(
    monkeypatch: pytest.MonkeyPatch, hard: bool
) -> None:
    from kiro_crew.shared_crew import containment

    monkeypatch.setattr(containment, "hard_limits_on", lambda: hard)
    assert (user_manager_exit.hard_mode_refusal_now() is not None) is hard


def test_a_config_that_cannot_be_read_counts_as_hard_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.config import sections
    from kiro_crew.shared_crew import containment

    def _broken() -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr(sections, "load_shared_crew_config", _broken)
    assert containment.hard_limits_on() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hard_on, next_manager",
    [(True, ""), (True, "running"), (False, ""), (False, "running")],
    ids=["hard-gone", "hard-logged-back-in", "off-gone", "off-logged-back-in"],
)
async def test_a_runtime_retry_after_a_refused_scope_obeys_hard_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hard_on: bool, next_manager: str
) -> None:
    from kiro_crew import sandbox_cgroup
    from kiro_crew.shared_crew.containment import ContainmentUnavailable

    rt = AcpRuntime(work_dir=tmp_path / "wd")
    results: list[BaseException | None] = [_refused(), None]
    spawns: list[str] = []

    async def _spawn_admitted() -> None:
        spawns.append("spawn")
        result = results.pop(0)
        if result is not None:
            raise result

    async def _revive() -> bool:
        return True

    monkeypatch.setattr(rt, "_spawn_admitted", _spawn_admitted)
    monkeypatch.setattr(rt, "_revive_after_failed_start", _revive)
    monkeypatch.setattr(user_manager_exit, "manager_state", lambda: next_manager)
    monkeypatch.setattr(sandbox_cgroup, "expire_cgroup_scope_probe", lambda: None)
    from kiro_crew.shared_crew import containment

    monkeypatch.setattr(containment, "hard_limits_on", lambda: hard_on)
    from kiro_crew import sandbox

    # A manager that is back can make a scope: only a no-retry rule refuses then.
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (next_manager == "running", ""))

    if hard_on:
        with pytest.raises(ContainmentUnavailable):
            await finished(rt.spawn(), "the spawn")
        assert spawns == ["spawn"], "no agent starts without its limits"
    else:
        await finished(rt.spawn(), "the spawn")
        assert spawns == ["spawn", "spawn"]

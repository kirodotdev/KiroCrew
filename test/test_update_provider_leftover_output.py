"""An update command that exits but leaves a process running is not held by it.

``CommandProvider.check`` and ``apply`` give the command an unlinked temporary file
for each of stdout and stderr, and wait for its exit
(``_wait_and_read``). So the exit status stays the verdict, and the process it left
behind is left running with an output it can still write to. Each test runs the real
command through the real provider; every command leads its own process group (the
provider starts it with ``start_new_session``), and the ``children`` fixture ends
each group at teardown.
"""

from __future__ import annotations

import asyncio
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from git_coord_child_helpers import ChildGroups

from kiro_crew.platform import update_provider
from kiro_crew.platform.update_provider import CommandProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the command provider lane is POSIX-only by design"
)


@pytest.fixture(autouse=True)
def children(_floor_monkeypatch, event_loop) -> Iterator[ChildGroups]:
    """Record every command the provider starts, and end its group at teardown."""
    started = ChildGroups()
    spawn = asyncio.create_subprocess_exec

    async def _recorded(*argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        return started.started(await spawn(*argv, **kwargs))

    _floor_monkeypatch.setattr(asyncio, "create_subprocess_exec", _recorded)
    try:
        yield started
    finally:
        started.end()
        if not event_loop.is_closed():
            event_loop.run_until_complete(finished(started.reap(), "the test's child groups"))


def _held(release: Path) -> str:
    """A leftover body that runs until the test creates *release*, which it never does.

    A release signal, not a fixed sleep, so a slow worker cannot see the leftover
    end on its own; the ``children`` fixture ends it at teardown.
    """
    return f"while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.05; done"


def _leaves(done: Path, body: str | None = None) -> str:
    """Shell text that leaves ``body`` running in the background, then creates *done*.

    *done* still missing when the call returns shows the call did not wait for it.
    A marker, not a pid probe: a reaped-late zombie answers ``kill(pid, 0)`` too.
    The default body is held until a release next to *done* that never comes.
    """
    if body is None:
        body = _held(done.with_suffix(".release"))
    # ``& true`` so the caller can go on with ``; ...`` (``&;`` is a syntax error).
    return f"( {body}; touch {shlex.quote(str(done))} ) & true"


@pytest.mark.asyncio
async def test_check_returns_at_the_exit_while_a_leftover_runs(tmp_path: Path) -> None:
    done = tmp_path / "done"
    provider = CommandProvider(check_command=f"echo 9.9.9; {_leaves(done)}; exit 0")

    result = await asyncio.wait_for(provider.check(), FALLBACK_TIMEOUT_SECS)

    assert (result.available, result.remote_version, result.error) == (True, "9.9.9", "")
    # The leftover outlives the call, so the call did not wait for it.
    assert not done.exists()


@pytest.mark.asyncio
async def test_apply_exit_0_is_a_success_while_a_leftover_runs(tmp_path: Path) -> None:
    """On main this waited for the leftover, and past the bound returned False."""
    done = tmp_path / "done"
    provider = CommandProvider(apply_command=f"{_leaves(done)}; exit 0")

    assert await asyncio.wait_for(provider.apply(), FALLBACK_TIMEOUT_SECS) is True

    assert not done.exists()


@pytest.mark.asyncio
async def test_a_leftover_that_writes_after_the_call_keeps_running(tmp_path: Path) -> None:
    """The leftover writes to the command's output after the call returned, and lives on.

    A pipe whose reader is gone ends a writer with ``SIGPIPE``; the file the provider
    hands out stays writable, so the write goes through and the job goes on.
    """
    go, wrote, done = tmp_path / "go", tmp_path / "wrote", tmp_path / "done"
    go_q, wrote_q = shlex.quote(str(go)), shlex.quote(str(wrote))
    # ``wrote`` comes after both writes, so a write ended by SIGPIPE never makes it.
    body = (
        f"while [ ! -e {go_q} ]; do sleep 0.05; done; "
        f"echo tick; echo tock >&2; touch {wrote_q}; {_held(tmp_path / 'release')}"
    )
    provider = CommandProvider(apply_command=f"{_leaves(done, body)}; exit 0")

    assert await asyncio.wait_for(provider.apply(), FALLBACK_TIMEOUT_SECS) is True
    go.touch()

    await async_wait_until(wrote.exists, describe=lambda: "the leftover's write")


@pytest.mark.asyncio
async def test_a_nonzero_exit_stays_the_verdict_with_a_leftover(tmp_path: Path) -> None:
    check_done, apply_done = tmp_path / "check.done", tmp_path / "apply.done"

    result = await asyncio.wait_for(
        CommandProvider(check_command=f"echo 9.9.9; {_leaves(check_done)}; exit 1").check(),
        FALLBACK_TIMEOUT_SECS,
    )
    applied = await asyncio.wait_for(
        CommandProvider(apply_command=f"{_leaves(apply_done)}; echo nope >&2; exit 3").apply(),
        FALLBACK_TIMEOUT_SECS,
    )

    assert (result.available, result.error) == (False, "")
    assert applied is False


@pytest.mark.asyncio
async def test_a_plain_command_is_read_as_before() -> None:
    result = await asyncio.wait_for(
        CommandProvider(check_command="echo 9.9.9").check(), FALLBACK_TIMEOUT_SECS
    )

    assert (result.available, result.remote_version) == (True, "9.9.9")
    applied = await asyncio.wait_for(
        CommandProvider(apply_command="echo done").apply(), FALLBACK_TIMEOUT_SECS
    )
    assert applied is True


@pytest.mark.asyncio
async def test_an_apply_that_itself_runs_past_the_bound_still_times_out(
    children: ChildGroups, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    # Zero: the expired path, reached without a real wait.
    _floor_monkeypatch.setattr(update_provider, "_APPLY_TIMEOUT_SECS", 0)
    caplog.set_level("ERROR", logger=update_provider.__name__)

    applied = await asyncio.wait_for(
        CommandProvider(apply_command="sleep 30").apply(), FALLBACK_TIMEOUT_SECS
    )

    assert applied is False
    assert any(
        r.name == update_provider.__name__ and "timed out" in r.getMessage() for r in caplog.records
    )
    # The installer was stopped and reaped, not left behind.
    assert [proc.returncode is not None for proc in children.procs] == [True]


@pytest.mark.asyncio
async def test_a_failed_apply_logs_its_stderr_not_its_stdout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("ERROR", logger=update_provider.__name__)

    applied = await asyncio.wait_for(
        CommandProvider(
            apply_command="echo installer-chatter; echo apply-broke >&2; exit 1"
        ).apply(),
        FALLBACK_TIMEOUT_SECS,
    )

    assert applied is False
    logged = [r.getMessage() for r in caplog.records if r.name == update_provider.__name__]
    assert any("apply-broke" in m for m in logged), logged
    assert not any("installer-chatter" in m for m in logged), logged


@pytest.mark.asyncio
async def test_a_real_flood_keeps_only_the_cap(tmp_path: Path) -> None:
    """A command that writes 4 MiB gets back the first ``_MAX_CAPTURED_OUTPUT`` bytes."""
    argv = update_provider._shell_exec_args("yes FLOOD | head -c 4194304")
    assert argv is not None
    with open(tmp_path / "out", "w+b") as out_f, open(tmp_path / "err", "w+b") as err_f:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=out_f, stderr=err_f, start_new_session=True
        )
        out, err = await update_provider._wait_and_read(
            proc, out_f, err_f, timeout=FALLBACK_TIMEOUT_SECS
        )
    assert len(out) == update_provider._MAX_CAPTURED_OUTPUT
    assert out.startswith(b"FLOOD\n")
    assert err == b""
    assert proc.returncode == 0


@pytest.mark.asyncio
async def test_a_child_that_never_exits_is_still_timed_out(tmp_path: Path) -> None:
    """The bound covers the exit; a regression fails by name instead of hanging."""

    class _NeverExits:
        returncode = None

        async def wait(self) -> int:
            await asyncio.Event().wait()
            return 0

    with open(tmp_path / "out", "w+b") as sink:
        task = asyncio.ensure_future(
            update_provider._wait_and_read(_NeverExits(), sink, sink, timeout=0)  # type: ignore[arg-type]
        )
        try:
            done, _ = await asyncio.wait({task}, timeout=FALLBACK_TIMEOUT_SECS)
            assert done, "the bound did not cover proc.wait(): the read never returned"
            with pytest.raises(asyncio.TimeoutError):
                task.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

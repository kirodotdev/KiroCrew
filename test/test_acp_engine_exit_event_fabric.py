"""An engine's own exit wakes its watcher, with the Runtime Fabric on.

The watcher exists for the death that no end of file announces: a descendant holds the
dead engine's stdout open. asyncio tells the process's protocol of the exit in the same
call that sets ``returncode``, so nothing has to look for it, four times a second and for
each engine, while everybody rests. Here the interval of that look is an hour: a watcher
that still needed it would not end inside any of these tests.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeDead
from kiro_crew.testing.wait import async_wait_until, finished

_NEVER = 3600.0
_IDLES = "import sys; sys.stdout.write('up\\n'); sys.stdout.flush(); sys.stdin.read()"
#: The root names its forked child, which keeps the inherited stdout open until it is killed.
_LEAVES_A_CHILD_ON_STDOUT = (
    "import os, signal, sys\n"
    "child = os.fork()\n"
    "if child == 0:\n"
    "    signal.pause()\n"
    "sys.stderr.write(str(child) + '\\n')\n"
    "sys.stderr.flush()\n"
    "signal.pause()\n"
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def no_look(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        AcpRuntime, "_EXIT_WATCH_POLL_INTERVAL", _NEVER
    )  # flake-ok: a look no test waits for


async def _child(program: str, **kwargs: bool) -> asyncio.subprocess.Process:
    pipe = asyncio.subprocess.PIPE
    return await asyncio.create_subprocess_exec(
        sys.executable, "-c", program, stdin=pipe, stdout=pipe, stderr=pipe, **kwargs
    )


def _runtime(process: asyncio.subprocess.Process) -> AcpRuntime:
    runtime = AcpRuntime(work_dir="/tmp")
    runtime._process = process
    runtime._pid = process.pid
    runtime._initialized = True
    return runtime


async def _ended(process: asyncio.subprocess.Process) -> None:
    """Kill what is left of *process* and collect it."""
    if process.returncode is None:
        process.kill()
    await finished(process.communicate(), "the child's end")


@pytest.mark.asyncio
async def test_the_exit_itself_ends_the_watch(no_look: None) -> None:
    process = await _child(_IDLES)
    try:
        await finished(process.stdout.readline(), "the child's first line")
        runtime = _runtime(process)
        watch = asyncio.ensure_future(runtime._exit_watch_loop())
        await asyncio.sleep(0)
        assert not watch.done() and not runtime._dead
        process.kill()
        await finished(watch, "the watcher of a killed engine")
        assert runtime._dead
        assert process.returncode is not None
    finally:
        await _ended(process)
    assert process._transport.is_closing()  # asyncio was told too, and let go of the process


@pytest.mark.skipif(sys.platform == "win32", reason="forks a child that inherits stdout")
@pytest.mark.asyncio
async def test_a_descendant_that_holds_stdout_hides_no_death(no_look: None) -> None:
    process = await _child(_LEAVES_A_CHILD_ON_STDOUT, start_new_session=True)
    reader = None
    try:
        await finished(process.stderr.readline(), "the forked child's pid")
        runtime = _runtime(process)
        pending = asyncio.get_running_loop().create_future()
        runtime._pending_requests[1] = pending
        reader = asyncio.ensure_future(runtime._reader_loop())
        watch = asyncio.ensure_future(runtime._exit_watch_loop())
        await asyncio.sleep(0)
        os.kill(process.pid, signal.SIGKILL)
        await finished(watch, "the watcher of a killed engine")
        assert not reader.done()  # no end of file came: the child still holds the pipe
        assert isinstance(pending.exception(), AcpRuntimeDead)
    finally:
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        os.killpg(process.pid, signal.SIGKILL)
        await _ended(process)


@pytest.mark.asyncio
async def test_an_engine_that_exited_before_the_watch_began_is_dead_at_once(
    no_look: None,
) -> None:
    process = await _child("pass")
    await finished(process.communicate(), "the child's end")
    runtime = _runtime(process)
    await finished(runtime._exit_watch_loop(), "the watch of an engine that is gone")
    assert runtime._dead


@pytest.mark.asyncio
async def test_a_watch_that_is_called_off_leaves_the_process_as_it_was(no_look: None) -> None:
    process = await _child(_IDLES)
    try:
        await finished(process.stdout.readline(), "the child's first line")
        watch = asyncio.ensure_future(_runtime(process)._exit_watch_loop())
        await asyncio.sleep(0)
        assert "process_exited" in vars(process._protocol)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        assert "process_exited" not in vars(process._protocol)
        process.kill()
        await finished(process.wait(), "asyncio's own notice of the exit")
    finally:
        await _ended(process)


@pytest.mark.asyncio
async def test_a_process_that_asyncio_did_not_start_is_still_looked_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Adopted:
        pid = _UNALLOCATABLE_PID
        stdout = None
        looks = 0
        code: int | None = None

        @property
        def returncode(self) -> int | None:
            self.looks += 1
            return self.code

    monkeypatch.setattr(AcpRuntime, "_EXIT_WATCH_POLL_INTERVAL", 0)
    adopted = Adopted()
    runtime = _runtime(adopted)  # type: ignore[arg-type]
    watch = asyncio.ensure_future(runtime._exit_watch_loop())
    await async_wait_until(lambda: adopted.looks > 3)
    assert not watch.done()
    adopted.code = 1
    await finished(watch, "the watch of an adopted process")
    assert runtime._dead

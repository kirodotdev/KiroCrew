"""The sandboxed child handle on Windows: a Job only the handle holds (seam level 29).

The child starts suspended and joins a Job with ``KILL_ON_JOB_CLOSE`` before it runs
(``platform_compat.open_kill_on_close_job``): a stop terminates the Job, the child's
exit ends whatever it left in the Job, and the process that started it exiting ends
the whole tree, since the kernel closes the Job's last handle. Windows only; the grant
and the sandbox are stood in for in the module under test alone (D11).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import children
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until

pytestmark = [
    pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="the Windows Job path"),
    # Every case starts its own interpreter tree; one worker runs them in turn.
    pytest.mark.xdist_group(name="supervised_child_trees"),
]

_SRC = Path(__file__).resolve().parents[1] / "src"
APP = "child-app"

# Starts a helper, prints its pid, then waits on it (or exits with *code* at once).
_HELPER = """
import subprocess, sys
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
print(helper.pid, flush=True)
if {code!r}:
    sys.exit({code!r})
helper.wait()
"""


class _Rebound:
    """A stand-in for a module, bound in the module under test alone (D11)."""

    def __init__(self, real: object, **overrides: object) -> None:
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


async def _passthrough(argv, mode=None, *, env=None, **_options):
    return list(argv), dict(env or {}), None


@pytest.fixture(autouse=True)
def _granted_and_unwrapped(_floor_monkeypatch):
    _floor_monkeypatch.setattr(children, "host", _Rebound(host, denial_cause=lambda _name: None))
    _floor_monkeypatch.setattr(
        children, "sandbox", _Rebound(sandbox, sandboxed_spawn_argv_async=_passthrough)
    )
    yield
    assert not host._REGISTRY.live, "a test left a sandboxed child running"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


def _gone(pid: int) -> bool:
    return not platform_compat.pid_exists(pid)


def test_stop_terminates_the_childs_job_and_everything_in_it() -> None:
    async def scenario():
        child = await children.start_child(
            APP, [sys.executable, "-c", _HELPER.format(code=0)], source="app_context"
        )
        helper = int((await child.read_line()).text)
        assert not _gone(helper)
        code = await child.stop()
        return helper, code, child.stop_reason

    helper, code, reason = _run(scenario())
    assert reason == children.STOPPED and code is not None and code != 0
    wait_until(
        lambda: _gone(helper),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"{helper} still runs",
    )


def test_what_the_child_leaves_behind_is_ended_when_it_exits() -> None:
    async def scenario():
        child = await children.start_child(
            APP, [sys.executable, "-c", _HELPER.format(code=3)], source="app_context"
        )
        helper = int((await child.read_line()).text)
        lines = [line async for line in child]
        return helper, lines, await child.wait()

    helper, lines, code = _run(scenario())
    assert code == 3 and lines == []
    wait_until(
        lambda: _gone(helper),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"{helper} still runs",
    )


def test_a_child_that_closes_its_output_is_waited_for_not_killed(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    # No margin after the output ends: a handle that bounded that wait would end the
    # child's Job as soon as its pipes closed.
    _floor_monkeypatch.setattr(children, "_STOP_MARGIN_SECS", 0)
    alive, go = tmp_path / "alive", tmp_path / "go"
    script = (
        "import os, pathlib, sys, time\n"
        "print('closing', flush=True)\n"
        "os.close(1)\n"
        "os.close(2)\n"
        "time.sleep(0.5)\n"
        f"pathlib.Path({str(alive)!r}).write_text('yes')\n"
        f"while not pathlib.Path({str(go)!r}).exists():\n"
        "    time.sleep(0.05)\n"
        "sys.exit(4)\n"
    )

    async def scenario():
        child = await children.start_child(
            APP, [sys.executable, "-c", script], source="app_context"
        )
        first = await child.read_line()
        await async_wait_until(alive.exists, timeout=FALLBACK_TIMEOUT_SECS)
        running = child.returncode
        go.write_text("go")
        rest = [line async for line in child]
        return first, rest, running, await child.wait(), child.stop_reason

    first, rest, running, code, reason = _run(scenario())
    assert first.text == "closing" and rest == []
    assert running is None and code == 4 and reason == ""


_OWNER = """
import asyncio, os, sys
from kiro_crew import sandbox
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import children

class _Rebound:
    def __init__(self, real, **overrides):
        self._real = real
        self.__dict__.update(overrides)
    def __getattr__(self, name):
        return getattr(self._real, name)

async def _passthrough(argv, mode=None, *, env=None, **_options):
    return list(argv), dict(env or {{}}), None

children.host = _Rebound(host, denial_cause=lambda _name: None)
children.sandbox = _Rebound(sandbox, sandboxed_spawn_argv_async=_passthrough)

async def main():
    child = await children.start_child(
        {app!r}, [sys.executable, "-c", {helper!r}], source="app_backend"
    )
    helper = (await child.read_line()).text
    with open({pid_file!r} + ".tmp", "w") as out:
        out.write(helper)
    os.replace({pid_file!r} + ".tmp", {pid_file!r})
    await asyncio.sleep(120)

asyncio.run(main())
"""


def test_the_tree_ends_when_the_process_that_started_it_is_killed(tmp_path: Path) -> None:
    pid_file = tmp_path / "helper.pid"
    script = _OWNER.format(app=APP, helper=_HELPER.format(code=0), pid_file=str(pid_file))
    env = {**os.environ, "PYTHONPATH": str(_SRC), "KIROCREW_HOME": str(tmp_path / "home")}
    owner = subprocess.Popen([sys.executable, "-c", script], cwd=tmp_path, env=env)  # noqa: S603
    try:
        helper = int(
            wait_until(
                lambda: pid_file.is_file() and pid_file.read_text(), timeout=FALLBACK_TIMEOUT_SECS
            )
        )
        assert not _gone(helper)
        owner.kill()
        owner.wait(timeout=FALLBACK_TIMEOUT_SECS)
        wait_until(
            lambda: _gone(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} still runs",
        )
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=FALLBACK_TIMEOUT_SECS)

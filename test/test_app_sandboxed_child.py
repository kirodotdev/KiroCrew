"""The long-lived sandboxed child handle, against real processes (App Kit seam level 29).

``apps/backend_sdk/children.py``: the output reaches the app redacted, a line at a time
and bounded; a full queue holds the child back instead of dropping its output; a stop,
a timeout and the output cap each end the child's whole tree and nothing else; what the
child leaves behind when it exits is ended; and the tree ends when the process that
started it exits, a SIGKILL included. The grant and the sandbox are stood in for in
the module under test alone (D11): ``test_app_sandboxed_child_grant.py`` pins the
grant, and the chokepoint is ``run_sandboxed_async``'s, pinned with it.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import _process_group_supervisor, sandbox
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import children
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the Linux supervisor path"),
    pytest.mark.skipif(
        not _process_group_supervisor.can_reap(), reason="reaping needs Linux pidfd support"
    ),
    # Every case starts its own interpreter tree, since ending that tree is what it
    # checks; one worker runs them in turn rather than cold-starting them together.
    pytest.mark.xdist_group(name="supervised_child_trees"),
]

_SRC = Path(__file__).resolve().parents[1] / "src"
APP = "child-app"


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


def _python(script: str) -> list[str]:
    return [sys.executable, "-c", script]


async def _drain(child: children.SandboxedChild) -> list[children.ChildLine]:
    return [line async for line in child]


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


# A child that starts a helper in its own group, prints the helper's pid, then waits
# on it (or exits with *code* at once and leaves it behind).
_HELPER = """
import subprocess, sys
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
print(helper.pid, flush=True)
if {code!r}:
    sys.exit({code!r})
helper.wait()
"""


def test_the_output_reaches_the_app_redacted_a_line_at_a_time() -> None:
    token = github_classic()
    script = (
        "import sys\n"
        "print('hello')\n"
        f"print('key={token}')\n"
        "print('oops', file=sys.stderr)\n"
    )

    async def scenario():
        child = await children.start_child(APP, _python(script), source="app_context")
        lines = await _drain(child)
        return lines, await child.wait(), child.stop_reason

    lines, code, reason = _run(scenario())
    assert code == 0 and reason == ""
    stdout = [line.text for line in lines if line.stream == "stdout"]
    assert stdout[0] == "hello"
    assert token not in stdout[1] and "REDACTED" in stdout[1]
    assert [line.text for line in lines if line.stream == "stderr"] == ["oops"]
    assert not any(line.truncated for line in lines)


def test_a_long_line_is_cut_at_the_cap_and_the_next_line_is_whole() -> None:
    script = "print('x' * 100)\nprint('short')\n"

    async def scenario():
        child = await children.start_child(
            APP, _python(script), source="app_context", max_line_chars=10
        )
        return await _drain(child)

    first, second = _run(scenario())
    assert (first.text, first.truncated) == ("x" * 10, True)
    assert (second.text, second.truncated) == ("short", False)


def test_a_full_queue_holds_the_child_back_and_loses_nothing() -> None:
    script = "for i in range(2000):\n    print(i)\n"

    async def scenario():
        child = await children.start_child(
            APP, _python(script), source="app_context", max_buffered_lines=4
        )
        seen = []
        while (line := await child.read_line()) is not None:
            assert len(child._buffer._lines) <= 4
            seen.append(line.text)
        return seen, await child.wait()

    seen, code = _run(scenario())
    assert seen == [str(i) for i in range(2000)] and code == 0


def test_past_the_output_cap_the_child_is_stopped() -> None:
    script = "import sys\nwhile True:\n    sys.stdout.write('y' * 4096 + '\\n')\n"

    async def scenario():
        child = await children.start_child(
            APP, _python(script), source="app_context", max_output_bytes=256 * 1024
        )
        await _drain(child)
        return await child.wait(), child.stop_reason

    code, reason = _run(scenario())
    assert reason == children.OUTPUT_LIMIT
    assert code != 0


def test_stop_ends_the_whole_tree_and_only_it() -> None:
    async def scenario():
        child = await children.start_child(
            APP, _python(_HELPER.format(code=0)), source="app_context", stop_grace=0
        )
        helper = int((await child.read_line()).text)
        assert _alive(helper)
        # The owner's end of the control pipe passes to no later child of this
        # process, so none of them can hold this tree alive past its owner.
        assert not os.get_inheritable(child._control)
        code = await child.stop()
        return helper, code, child.stop_reason

    helper, code, reason = _run(scenario())
    assert reason == children.STOPPED
    # With no grace the supervisor's SIGKILL can land before the SIGTERM is handled.
    assert code in (128 + signal.SIGTERM, 128 + signal.SIGKILL)
    wait_until(
        lambda: not _alive(helper),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"{helper} alive",
    )


def test_a_timeout_stops_the_child() -> None:
    async def scenario():
        child = await children.start_child(
            APP, _python("import time; time.sleep(120)"), source="app_context", timeout=0
        )
        return await child.wait(), child.stop_reason

    code, reason = _run(scenario())
    assert reason == children.TIMED_OUT and code != 0


def test_what_the_child_leaves_behind_when_it_exits_is_ended() -> None:
    async def scenario():
        child = await children.start_child(
            APP, _python(_HELPER.format(code=3)), source="app_context", stop_grace=0
        )
        helper = int((await child.read_line()).text)
        await _drain(child)
        return helper, await child.wait()

    helper, code = _run(scenario())
    assert code == 3
    wait_until(
        lambda: not _alive(helper),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"{helper} alive",
    )


def test_a_relative_program_runs_from_its_working_directory(tmp_path: Path) -> None:
    # Unwrapped, as a backend already inside its sandbox runs it: ``./run.sh`` stays
    # relative to cwd, and it runs there, as it does under ``run_sandboxed_async``.
    script = tmp_path / "run.sh"
    script.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
    script.chmod(0o755)

    async def scenario():
        child = await children.start_child(APP, ["./run.sh"], source="app_context", cwd=tmp_path)
        return [line.text async for line in child], await child.wait()

    assert _run(scenario()) == (["ran"], 0)


def test_the_input_is_written_once_and_stderr_can_share_stdout() -> None:
    # Flushed first: a pipe's stdout is block-buffered, so an unflushed line would
    # reach the shared pipe after the unbuffered stderr line.
    script = (
        "import sys\n"
        "print(sys.stdin.read().upper(), flush=True)\n"
        "print('err', file=sys.stderr)\n"
    )

    async def scenario():
        child = await children.start_child(
            APP, _python(script), source="app_context", input=b"ping", merge_stderr=True
        )
        return await _drain(child)

    lines = _run(scenario())
    assert [(line.stream, line.text) for line in lines] == [("stdout", "PING"), ("stdout", "err")]


def test_the_app_teardown_stops_every_child_it_started() -> None:
    async def scenario():
        child = await children.start_child(
            APP, _python("import time; time.sleep(120)"), source="app_context", stop_grace=0
        )
        assert host.live_children(APP) == (child,)
        left = await host.stop_app_children(APP)
        return left, await child.wait(), child.stop_reason

    left, code, reason = _run(scenario())
    assert left == 0 and reason == host.TEARDOWN and code != 0
    assert host.live_children(APP) == ()


def test_a_teardown_during_a_launch_stops_the_child_it_produces(_floor_monkeypatch) -> None:
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    teardowns: list[asyncio.Task[int]] = []

    async def disable() -> int:
        # As a disable does: the stop fence spans the sweep of the app's children.
        async with app_stop_fence(APP):
            return await host.stop_app_children(APP)

    async def torn_down_meanwhile(argv, mode=None, *, env=None, **_options):
        # The app is disabled while its start is past the grant and still launching.
        teardowns.append(asyncio.ensure_future(disable()))
        await asyncio.sleep(0)
        return list(argv), dict(env or {}), None

    _floor_monkeypatch.setattr(
        children, "sandbox", _Rebound(sandbox, sandboxed_spawn_argv_async=torn_down_meanwhile)
    )

    async def scenario():
        child = await children.start_child(
            APP, _python("import time; time.sleep(120)"), source="app_context", stop_grace=0
        )
        (teardown,) = teardowns
        return await teardown, await child.wait(), child.stop_reason

    left, code, reason = _run(scenario())
    assert left == 0 and reason == host.TEARDOWN and code != 0


# The owner process: starts a child for APP with the grant and sandbox stood in for, as
# the fixture does, records the helper's pid, and waits to be killed.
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
        {app!r}, [sys.executable, "-c", {helper!r}], source="app_backend", stop_grace=0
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
        assert _alive(helper)
        owner.kill()
        owner.wait(timeout=FALLBACK_TIMEOUT_SECS)
        wait_until(
            lambda: not _alive(helper),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: f"{helper} alive",
        )
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=FALLBACK_TIMEOUT_SECS)


def test_the_handle_offers_no_pid_signal_or_port() -> None:
    public = {name for name in dir(children.SandboxedChild) if not name.startswith("_")}
    assert public == {"dropped_lines", "read_line", "returncode", "stop", "stop_reason", "wait"}

    async def scenario():
        child = await children.start_child(APP, _python("pass"), source="app_context")
        await child.wait()
        return child

    child = _run(scenario())
    assert not hasattr(child, "__dict__")
    for power in ("pid", "send_signal", "kill", "terminate", "ports", "port", "process"):
        assert not hasattr(child, power), power
    with pytest.raises(AttributeError):
        child.pid = UNALLOCATABLE_PID  # type: ignore[attr-defined]


def test_json_lines_survive_whole_for_a_stream_reader() -> None:
    record = {"type": "assistant", "text": "step done " * 600}
    script = f"import json\nprint(json.dumps({record!r}))\n"

    async def scenario():
        child = await children.start_child(APP, _python(script), source="app_context")
        return await _drain(child)

    (line,) = _run(scenario())
    assert json.loads(line.text) == record and not line.truncated

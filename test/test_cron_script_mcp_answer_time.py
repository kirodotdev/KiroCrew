"""A script's call to a local MCP server ends before the script's own time runs out.

The launcher hands ``ScriptContext`` the ``time.monotonic()`` reading by which a local
server must answer (``run_script_sandboxed``'s ``_local_call_window`` short of the
script's timeout). A call made after it is not sent; a call still unanswered at it
raises ``TimeoutError``, which the script's own ``except`` catches, and its server is
stopped with no grace. The clock the client reads is a ``ManualClock``, so an answered
call has all the time it needs and an unanswered one is given up after
``_GIVE_UP_SECS`` of real time; the stub server is real, so its stop is real.

Each real-server case starts its own stub, because each asserts that stub is stopped,
so the module runs on one worker and no two of its children cold-start at once.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from spawn_test_helpers import await_gone, kill_leftovers

import kiro_crew.cron_script as cron_script
from kiro_crew import cron_script_mcp
from kiro_crew.config.paths import data_home
from kiro_crew.cron_script import KeptMcpServers, McpToolClient, ScriptContext, run_script_sandboxed
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = pytest.mark.xdist_group(name="cron_script_mcp_answer_time")

#: Real time an unanswered call has left when it is made. The stub never answers it,
#: so the verdict does not depend on this length, only the test's duration does.
_GIVE_UP_SECS = 0.5

#: The launcher test's script timeout; the script itself returns at once.
_SCRIPT_TIMEOUT = 30

#: Answers ``initialize`` and ``ping`` unless started with ``silent``; never ``hang``.
_STUB_SERVER = """\
import json, os, sys
tmp = sys.argv[1] + ".tmp"
with open(tmp, "w") as handle:
    handle.write(str(os.getpid()))
os.replace(tmp, sys.argv[1])
silent = sys.argv[2:] == ["silent"]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or silent:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {}}
    elif msg["params"]["name"] == "ping":
        result = {"content": [{"type": "text", "text": "pong"}]}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    """Start the stub server unconfined; ``stub(*args)`` sets its mode, the result
    reads its pid. Teardown stops a stub left running whatever the test asserted."""
    script = tmp_path / "stub.py"
    script.write_text(_STUB_SERVER, encoding="utf-8")
    pidfile = tmp_path / "server.pid"
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, mode: (list(argv), None))
    monkeypatch.setattr(cron_script, "cgroup_scope_argv", lambda argv: list(argv))

    def start(*args: str):
        argv = (sys.executable, str(script), str(pidfile), *args)
        monkeypatch.setattr(cron_script, "_resolve_mcp_server", lambda _name: (argv, {}))
        return lambda: int(
            wait_until(lambda: pidfile.read_text(encoding="utf-8"), ignoring=(OSError,))
        )

    yield start
    if pidfile.exists():
        kill_leftovers([int(pidfile.read_text(encoding="utf-8"))])


@pytest.fixture
def clock(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, cron_script_mcp)
    return clock


def _job() -> SimpleNamespace:
    return SimpleNamespace(id="answer-time", message="")


def test_an_unanswered_call_raises_by_the_answer_time_and_stops_its_server(stub, clock):
    lost_run_secs = default_timeout()
    server_pid = stub()
    ctx = ScriptContext(job=_job(), _mcp_answer_by=clock.monotonic() + lost_run_secs)
    seen: list[object] = []

    def run() -> None:
        seen.append(ctx.call_tool("stub", "ping", {}))
        clock.advance(lost_run_secs - _GIVE_UP_SECS)
        try:
            ctx.call_tool("stub", "hang", {})
        except Exception as error:  # what a script's own handler catches
            seen.append(error)

    script = threading.Thread(target=run, daemon=True)
    try:
        script.start()
        script.join(lost_run_secs)
        assert not script.is_alive(), "the unanswered call held the script"
        assert seen[0] == "pong", "a call answered in time returns as before"
        assert isinstance(seen[1], TimeoutError), seen[1:]
        assert "'stub' did not answer 'tools/call'" in str(seen[1])
        assert await_gone(server_pid()), "the server of the unanswered call is still running"
    finally:
        ctx.close()


def test_a_server_that_never_finishes_its_handshake_is_given_up_and_stopped(
    stub, clock, monkeypatch
):
    server_pid = stub("silent")
    spawn = cron_script.popen_limited

    def spawn_and_await_the_stub(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        server_pid()  # the give-up time below starts once the stub is up
        return proc

    monkeypatch.setattr(cron_script, "popen_limited", spawn_and_await_the_stub)
    servers = KeptMcpServers(answer_by=clock.monotonic() + _GIVE_UP_SECS)
    try:
        with pytest.raises(TimeoutError, match="'stub' did not answer 'initialize'"):
            servers.call_tool("stub", "ping", {})
        assert await_gone(server_pid()), "the server of the given-up handshake is still running"
    finally:
        servers.close()


def test_a_call_made_after_the_answer_time_is_not_sent_and_its_stop_has_no_grace(monkeypatch):
    fake = SimpleNamespace(IS_WINDOWS=False, terminate_popen_tree_pinned=MagicMock())
    monkeypatch.setattr(cron_script, "platform_compat", fake)
    client = object.__new__(McpToolClient)
    client._server_name = "stub"
    client._req_id = 0
    client._answer_by = time.monotonic()
    client._proc = MagicMock(pid=UNALLOCATABLE_PID)
    client._sandbox_cleanup = None
    client._send = MagicMock()

    with pytest.raises(TimeoutError, match="'stub' was not sent 'tools/call'"):
        client.call_tool("late", {})
    client.close()

    client._send.assert_not_called()
    fake.terminate_popen_tree_pinned.assert_called_once_with(client._proc, grace_secs=0.0)


@pytest.mark.parametrize("timeout", [1, 30, 3600])
def test_the_call_window_ends_inside_the_script_timeout(timeout):
    window = cron_script._local_call_window(timeout)
    assert 0 < window < timeout


def test_the_launcher_hands_the_context_an_answer_time_inside_the_timeout(monkeypatch):
    """The script reads the time left from the context the launcher built."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + existing if existing else ""))
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, **_k: (list(argv), None))
    crons = data_home() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    script = crons / "remaining.py"
    script.write_text(
        "import time\n"
        "from kiro_crew.cron_script import Report\n"
        "def run(ctx):\n"
        "    raise Report(repr(ctx._mcp_answer_by - time.monotonic()))\n",
        encoding="utf-8",
    )
    window = cron_script._local_call_window(_SCRIPT_TIMEOUT)
    started = time.monotonic()
    result = run_script_sandboxed(
        f"{script}:run",
        "answer-time",
        "",
        timeout=_SCRIPT_TIMEOUT,  # flake-ok: the script returns at once; this sizes its window
    )
    elapsed = time.monotonic() - started

    assert result["status"] == "report", result
    remaining = float(result["message"])
    assert window - elapsed <= remaining <= window

"""A chat on a server runner fails its start with a reason instead of hanging.

A harness the runner does not have, a refusal from the server, or a runner that
never answers each end the chat's start request with a message the person sees.
Spec: ``docs/system-specs/modules/kirocrew-server.md``, "A chat on a runner pool".
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp.structured_error_data import SESSION_HOST_REFUSAL_DATA
from kiro_crew.connected_servers import runner_session
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.runner_session import PreparedRunnerSession, RunnerSessionRelay
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

KEY = "dashboard:runner-chat"


class _Writer:
    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        self.lines.extend(json.loads(line) for line in data.splitlines() if line.strip())

    async def drain(self) -> None:
        return None


def _relay() -> RunnerSessionRelay:
    prepared = PreparedRunnerSession(
        server_id="srv",
        server_name="Team server",
        url="https://server.example",
        lease_id="lease",
        session_key=KEY,
        pool_name="Static runners",
    )
    return RunnerSessionRelay(prepared, "claude")


def _sent(relay: RunnerSessionRelay, msg: dict[str, Any], at: float) -> dict[str, Any]:
    frame = relay._frame(msg)
    relay._pending[json.dumps(msg["id"])] = (frame, at)
    return frame


_INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}


@pytest.mark.asyncio
async def test_a_refusal_answers_the_waiting_start_request():
    relay, writer = _relay(), _Writer()
    _sent(relay, _INIT, 0.0)
    await relay._deliver(
        {"type": contract.TYPE_ERROR, "code": contract.CODE_NOT_RUNNING, "message": "not running"},
        writer,  # type: ignore[arg-type]
    )
    [answer] = writer.lines
    assert answer["id"] == 0
    assert answer["error"]["message"] == "Team server refused it: not running"
    assert relay._pending == {}


@pytest.mark.asyncio
async def test_a_chat_no_longer_shared_ends_the_waiting_turn_in_plain_words():
    relay, writer = _relay(), _Writer()
    _sent(relay, {"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": {}}, 0.0)
    frame = {
        "type": contract.TYPE_ERROR,
        "code": contract.CODE_NOT_SHARED,
        "message": contract.NOT_SHARED_MESSAGE,
    }
    await relay._deliver(frame, writer)  # type: ignore[arg-type]
    [answer] = writer.lines
    assert answer["id"] == 5
    assert answer["error"]["message"] == contract.NOT_SHARED_MESSAGE
    assert answer["error"]["data"] == SESSION_HOST_REFUSAL_DATA


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,wire_key,says",
    [
        (404, "fs-1", "no longer shared with you"),
        (404, "", "Team server no longer has the runner"),
        (401, "fs-1", "no longer accepts this computer's sign-in"),
    ],
)
async def test_a_message_on_a_channel_the_server_will_not_open_is_answered(
    monkeypatch, status, wire_key, says
):
    """The dial itself is refused: no channel ever opens to carry an error frame."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    dials = 0

    async def refuse(_request: web.Request) -> web.Response:
        nonlocal dials
        dials += 1
        return web.Response(status=status)

    app = web.Application()
    app.router.add_get(contract.CLIENT_PATH, refuse)
    # Longer than the test: only the person's message can cause the second dial.
    monkeypatch.setattr(runner_session, "REDIAL_MIN", 600.0)
    monkeypatch.setattr(runner_session, "_token", AsyncMock(return_value="t"))
    monkeypatch.setattr(runner_session, "_proxy", lambda _url: None)
    async with TestServer(app) as server:
        relay = _relay()
        relay.prepared.url = str(server.make_url("")).rstrip("/")
        relay.prepared.wire_key = wire_key
        reader, writer = asyncio.StreamReader(), _Writer()
        carried = asyncio.ensure_future(relay._carry(reader, writer))  # type: ignore[arg-type]
        try:
            for request_id in (1, 2):
                prompt = {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt"}
                reader.feed_data(json.dumps(prompt).encode() + b"\n")
                await async_wait_until(lambda: len(writer.lines) == request_id)
                assert writer.lines[-1]["id"] == request_id
                assert says in writer.lines[-1]["error"]["message"]
            assert relay._pending == {} and dials >= 2
            # The chat closes: the relay ends instead of dialing on.
            reader.feed_eof()
            await asyncio.wait_for(carried, FALLBACK_TIMEOUT_SECS)
        finally:
            carried.cancel()


@pytest.mark.asyncio
async def test_a_start_dropped_while_the_host_was_away_is_sent_again(monkeypatch):
    monkeypatch.setattr(runner_session, "HOST_ABSENT_RETRY_SECONDS", 0.0)
    relay, writer = _relay(), _Writer()
    frame = _sent(relay, _INIT, 0.0)
    outbox: asyncio.Queue[Any] = asyncio.Queue()
    await relay._deliver(
        {"type": contract.TYPE_ERROR, "code": contract.CODE_HOST_ABSENT, "message": "not yet"},
        writer,  # type: ignore[arg-type]
        outbox,
    )
    assert writer.lines == []
    assert outbox.get_nowait() is frame


@pytest.mark.asyncio
async def test_an_answer_ends_the_wait_and_a_second_copy_is_dropped():
    relay, writer = _relay(), _Writer()
    _sent(relay, _INIT, 0.0)
    answer = {
        "type": contract.TYPE_ACP,
        "session": relay.prepared.session_key_wire,
        "msg": {"jsonrpc": "2.0", "id": 0, "result": {}},
        "to": "k-1",
    }
    await relay._deliver(answer, writer)  # type: ignore[arg-type]
    await relay._deliver(answer, writer)  # type: ignore[arg-type]
    assert writer.lines == [{"jsonrpc": "2.0", "id": 0, "result": {}}]


@pytest.mark.asyncio
async def test_a_runner_that_never_answers_fails_the_start_with_a_reason(monkeypatch):
    monkeypatch.setattr(runner_session, "START_ANSWER_SECONDS", 0)
    relay, writer = _relay(), _Writer()
    _sent(relay, _INIT, 0.0)
    prompt = {"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": {}}
    _sent(relay, prompt, 0.0)
    watch = asyncio.ensure_future(relay._watch_start(writer))  # type: ignore[arg-type]
    try:
        await async_wait_until(lambda: writer.lines)
    finally:
        watch.cancel()
    [answer] = writer.lines
    assert answer["id"] == 0
    assert answer["error"]["data"] == SESSION_HOST_REFUSAL_DATA
    assert "did not start the claude agent" in answer["error"]["message"]
    assert "harness installed" in answer["error"]["message"]
    # A turn may run long; only the start is bounded.
    assert list(relay._pending) == ["5"]


@pytest.mark.asyncio
async def test_a_harness_missing_on_the_runner_answers_initialize_with_why(tmp_path: Path):
    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    folder = tmp_path / "lease"
    folder.mkdir()
    host = SessionHost(
        "lease",
        LeaseShell("lease", folder),
        "ws://unused",
        lambda: "t",
        argv_for=lambda _h: [str(tmp_path / "claude-agent-acp")],
    )
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    host._send = send  # type: ignore[method-assign]
    frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": _INIT}
    await host._on_frame(json.dumps({**frame, "client": "k-1", "member": "m-1"}))
    [answer] = [f for f in sent if f.get("type") == "acp"]
    assert answer["to"] == "k-1" and answer["msg"]["id"] == 0
    message = answer["msg"]["error"]["message"]
    assert message.startswith("The claude harness is not installed on this runner")
    assert answer["msg"]["error"]["data"] == SESSION_HOST_REFUSAL_DATA


@pytest.mark.asyncio
async def test_a_harness_that_dies_at_start_names_what_it_printed(tmp_path: Path):
    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    folder = tmp_path / "lease"
    folder.mkdir()
    script = tmp_path / "dies.py"
    script.write_text(
        "import sys\nsys.stderr.write('claude-agent-acp: bad flag\\n')\nsys.exit(2)\n",
        encoding="utf-8",
    )
    host = SessionHost(
        "lease",
        LeaseShell("lease", folder),
        "ws://unused",
        lambda: "t",
        argv_for=lambda _h: [sys.executable, "-I", str(script)],
    )
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    host._send = send  # type: ignore[method-assign]
    frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": _INIT}
    await asyncio.wait_for(
        host._on_frame(json.dumps({**frame, "client": "k-1", "member": "m-1"})), 30
    )
    [answer] = [f for f in sent if f.get("type") == "acp" and f.get("to") == "k-1"]
    message = answer["msg"]["error"]["message"]
    assert "did not start on this runner" in message
    assert "claude-agent-acp: bad flag" in message


@pytest.mark.asyncio
async def test_a_harness_its_container_cannot_find_reads_as_not_installed(tmp_path: Path):
    """``docker exec`` prints a missing program on STDOUT and exits 127."""
    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    folder = tmp_path / "lease"
    folder.mkdir()
    script = tmp_path / "exec.py"
    script.write_text(
        'import sys\nprint(\'OCI runtime exec failed: exec: "codex-acp": '
        "executable file not found in $PATH: unknown')\nsys.exit(127)\n",
        encoding="utf-8",
    )
    host = SessionHost(
        "lease",
        LeaseShell("lease", folder),
        "ws://unused",
        lambda: "t",
        argv_for=lambda _h: [sys.executable, "-I", str(script)],
    )
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    host._send = send  # type: ignore[method-assign]
    frame = {"type": "acp", "session": "s-1", "harness": "codex", "msg": _INIT}
    await asyncio.wait_for(
        host._on_frame(json.dumps({**frame, "client": "k-1", "member": "m-1"})), 30
    )
    [answer] = [f for f in sent if f.get("type") == "acp" and f.get("to") == "k-1"]
    message = answer["msg"]["error"]["message"]
    assert message.startswith("The codex harness is not installed on this runner: ")
    assert "executable file not found" in message


def test_the_runtime_shows_a_runner_refusal_as_its_sentence():
    from kiro_crew.acp.runtime_reader_loop import (
        AcpRuntimeError,
        _format_runtime_rpc_error,
        _runtime_rpc_exception,
    )
    from kiro_crew.acp.transport_errors import _format_acp_error

    error = {
        "code": -32000,
        "message": "The codex harness is not installed on this runner: codex-acp was not found",
        "data": SESSION_HOST_REFUSAL_DATA,
    }
    assert _format_runtime_rpc_error(error) == error["message"]
    raised = _runtime_rpc_exception(error)
    assert isinstance(raised, AcpRuntimeError) and str(raised) == error["message"]
    assert _format_acp_error(error) == error["message"]


def test_the_runner_reason_arrives_before_the_runtimes_bare_timeout():
    """The runtime gives ``initialize`` its own deadline; the relay's must end first,
    or the person reads "timed out" instead of why."""
    from kiro_crew.constants import INITIALIZE_TIMEOUT_SECS

    assert runner_session.START_ANSWER_SECONDS < INITIALIZE_TIMEOUT_SECS - 5


@pytest.mark.parametrize(
    "profiles,placement,server,expected",
    [
        (
            [{"id": "ps-0123456789ab_p-abc", "name": "Static runners", "server": "Team"}],
            {"label": "old label"},
            None,
            "Static runners on Team",
        ),
        ([], {"label": "Static runners on Team"}, None, "Static runners on Team"),
        ([], {}, {"name": "Team"}, "a runner on Team"),
        ([], {}, None, "ps-0123456789ab_p-abc"),
    ],
)
def test_a_server_chat_is_named_in_words_even_when_its_pool_is_not_listed(
    monkeypatch, profiles, placement, server, expected
):
    from kiro_crew.connected_servers import store
    from kiro_crew.dashboard.handlers import session_environments as handlers

    monkeypatch.setattr(store, "server", lambda _id: server)
    name = handlers._profile_name("ps-0123456789ab_p-abc", profiles, placement)
    assert name == expected


def test_a_coder_profile_keeps_its_own_name():
    from kiro_crew.dashboard.handlers import session_environments as handlers

    assert handlers._profile_name("dev", [{"id": "dev", "name": "Dev box"}], {}) == "Dev box"


@pytest.mark.parametrize(
    "found,expected",
    [
        (
            r"C:\Users\a\AppData\Roaming\npm\claude-agent-acp.CMD",
            ["cmd.exe", "/d", "/c", r"C:\Users\a\AppData\Roaming\npm\claude-agent-acp.CMD"],
        ),
        (r"C:\bin\kiro-cli.exe", [r"C:\bin\kiro-cli.exe", "acp"]),
        (None, ["kiro-cli", "acp"]),
    ],
)
def test_a_windows_process_lease_starts_an_npm_harness_shim(monkeypatch, found, expected):
    """npm installs a harness on Windows as a ``.cmd`` shim, which a bare-name launch
    does not find; the lease looks it up on its own PATH and starts it through cmd."""
    from kiro_crew.kirocrew_server.sandboxes import runner_lease_shell

    monkeypatch.setattr(runner_lease_shell.sys, "platform", "win32")
    monkeypatch.delenv("COMSPEC", raising=False)
    seen: list[Any] = []

    def which(name: str, path: Any = None) -> Any:
        seen.append((name, path))
        return found

    monkeypatch.setattr(runner_lease_shell.shutil, "which", which)
    name = "claude-agent-acp" if found and found.endswith(".CMD") else "kiro-cli"
    argv = [name] if name == "claude-agent-acp" else [name, "acp"]
    assert runner_lease_shell.windows_launchable(argv, r"C:\npm;C:\bin") == expected
    assert seen == [(name, r"C:\npm;C:\bin")]


def test_a_posix_lease_starts_the_argv_as_given(monkeypatch):
    from kiro_crew.kirocrew_server.sandboxes import runner_lease_shell

    monkeypatch.setattr(runner_lease_shell.sys, "platform", "linux")
    assert runner_lease_shell.windows_launchable(["claude-agent-acp"], "/x") == ["claude-agent-acp"]


def test_a_folder_lease_resolves_the_harness_on_its_own_path(monkeypatch, tmp_path):
    from kiro_crew.kirocrew_server.sandboxes import runner_lease_shell
    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell

    paths: list[Any] = []
    monkeypatch.setattr(
        runner_lease_shell, "windows_launchable", lambda argv, path: paths.append(path) or argv
    )
    monkeypatch.setenv("PATH", "/runner/bin")
    LeaseShell("l-abc", tmp_path).argv(["claude-agent-acp"])
    assert paths == ["/runner/bin"]

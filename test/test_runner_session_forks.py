"""A chat that starts in a copy of another chat's cloud sandbox, seen from the computer.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Forked sandboxes". The server's
half is ``test_kirocrew_server_cloud_forks.py``; this is what the gateway asks for, and
which side of a runner chat's tools a ``session_create`` with ``fork_sandbox`` acts on.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from typing import Any, Iterator

import pytest

from kiro_crew.connected_servers import (
    computer_tools,
    lease_secrets,
    pool_client,
    runner_session,
    store,
)
from kiro_crew.connected_servers.lease_secret_contract import LEASE_SECRET_HEADER
from kiro_crew.connected_servers.pool_client import ServerRefused
from kiro_crew.connected_servers.session_mcp_bridge import TOKEN_ENV
from kiro_crew.session_environment import SessionEnvironmentUnavailable

URL = "https://crews.example"
SERVER = "ps-0123456789ab"
CHOICE = f"{SERVER}_p-" + "a" * 16


class _Choices:
    def __init__(self, placement: dict[str, str]) -> None:
        self.row = placement

    def placement(self, _owner_key: str) -> dict[str, str]:
        return dict(self.row)

    def set(self, _key: str, _choice: str, _provider: str, *, placement: dict[str, str]) -> None:
        self.row = dict(placement)


class _Server:
    """The lease routes, at the client's one request function."""

    def __init__(self) -> None:
        self.asked: list[tuple[dict[str, Any], str]] = []
        self.states: list[str] = []
        self.leases: dict[str, dict[str, Any]] = {}
        self.refuse: tuple[int, dict[str, Any]] | None = None

    async def __call__(
        self, method: str, url: str, *, token: str = "", body: Any = None, headers: Any = None
    ) -> tuple[int, dict[str, Any]]:
        if method == "POST":
            self.asked.append((body, (headers or {}).get(LEASE_SECRET_HEADER, "")))
            if self.refuse:
                return self.refuse
            lease_id = f"l-copy-{len(self.asked)}"
            self.leases[lease_id] = {
                "id": lease_id,
                "state": self.states.pop(0),
                "forked_from": body.get("fork_from"),
                "detail": "no room",
            }
            return 201, {"lease": self.leases[lease_id], "exec_secret": "pcs_lx_copy"}
        return 200, {"lease": self.leases[url.rsplit("/", 1)[1]]}


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    found = _Server()

    async def token(_server_id: str) -> str:
        return "pcs_pat_x"

    monkeypatch.setattr(store, "server", lambda _id: {"id": SERVER, "url": URL, "name": "Corp"})
    monkeypatch.setattr(runner_session, "_token", token)
    monkeypatch.setattr(pool_client, "_request", found)
    lease_secrets.remember(URL, "l-parent", "pcs_lx_parent")
    return found


async def _prepare(choices: _Choices) -> runner_session.PreparedRunnerSession:
    return await runner_session.prepare_runner_session(choices, "chat", "chat", CHOICE)


@pytest.mark.asyncio
async def test_a_chat_asks_for_a_copy_with_its_sources_secret_until_it_has_one(
    server: _Server,
) -> None:
    choices = _Choices({"label": "Linux on Corp", "fork_from": "l-parent"})
    server.states = ["failed", "active", "active"]

    with pytest.raises(SessionEnvironmentUnavailable, match="no room"):
        await _prepare(choices)
    # The next message asks for the copy again, never for an empty sandbox.
    assert choices.row["fork_from"] == "l-parent"
    prepared = await _prepare(choices)
    assert prepared.lease_id == "l-copy-2" and prepared.lease_secret == "pcs_lx_copy"
    assert [(b["fork_from"], secret) for b, secret in server.asked] == [
        ("l-parent", "pcs_lx_parent")
    ] * 2
    assert choices.row == {
        "label": "Linux on Corp",
        "server": SERVER,
        "pool": "p-" + "a" * 16,
        "lease": "l-copy-2",
    }
    # Once it had its copy, a lease it lost is asked for like any other.
    server.leases["l-copy-2"]["state"] = "ended"
    await _prepare(choices)
    body, secret = server.asked[-1]
    assert "fork_from" not in body and secret == ""
    # Administrators read a lease's label, so nothing about the chat is sent as one.
    assert all("label" not in b for b, _ in server.asked)


@pytest.mark.asyncio
async def test_a_refused_copy_says_why_and_is_asked_for_again(server: _Server) -> None:
    choices = _Choices({"fork_from": "l-parent"})
    server.refuse = (409, {"error": {"code": "fork_limit", "message": "All are in use."}})
    with pytest.raises(SessionEnvironmentUnavailable, match="All are in use"):
        await _prepare(choices)
    assert choices.row == {"fork_from": "l-parent"}
    with pytest.raises(ServerRefused):
        await pool_client.request_lease(URL, "t", {"fork_from": "l-parent"})


# -- the tools of a chat that runs in a sandbox ----------------------------------------------

#: Stands in for ``kirocrew mcp-dashboard`` in the lease: says it was the one called.
_IN_LEASE = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    out = {"content": [{"type": "text", "text": "in the lease"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}), flush=True)
"""


class _Computer:
    """The person's computer at the end of the session host's bridge."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = f"tcp:127.0.0.1:{self.listener.getsockname()[1]}"
        self.hello: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.failed = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._talk, args=(sock,), daemon=True).start()

    def _talk(self, sock: socket.socket) -> None:
        with sock, sock.makefile("rb") as reader:
            self.hello.append(json.loads(reader.readline()))
            for line in reader:
                msg = json.loads(line)
                if "id" not in msg:
                    continue
                result: dict[str, Any] = {}
                if msg["method"] == "tools/call":
                    self.calls.append(msg["params"])
                    result = {"content": [{"type": "text", "text": "on the computer"}]}
                    if self.failed:
                        result["isError"] = True
                answer = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                sock.sendall(json.dumps(answer).encode() + b"\n")


@pytest.fixture
def computer() -> Iterator[_Computer]:
    found = _Computer()
    yield found
    found.listener.close()


def _call(address: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One ``tools/call`` to the lease's dashboard server, as the harness makes it."""
    argv = [sys.executable, "-m", "kiro_crew.connected_servers.computer_tools"]
    argv += ["--connect", address, "--session", "s-1", "--server", "kirocrew-dashboard=m-1"]
    msg = {"jsonrpc": "2.0", "id": 7, "method": "tools/call"}
    child = subprocess.Popen(
        [*argv, "--", sys.executable, "-c", _IN_LEASE],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, TOKEN_ENV: "t-1"},
    )
    try:
        assert child.stdin is not None and child.stdout is not None
        params = {"name": name, "arguments": arguments}
        child.stdin.write(json.dumps({**msg, "params": params}).encode() + b"\n")
        child.stdin.flush()
        answer = json.loads(child.stdout.readline())
        child.stdin.close()
        assert child.wait(30) == 0
        child.stdout.close()
    finally:
        child.kill()
        child.wait()
    assert answer["id"] == 7
    return answer["result"]


def _texts(result: dict[str, Any]) -> list[str]:
    return [part["text"] for part in result["content"]]


def test_a_copy_is_asked_for_on_the_persons_computer(computer: _Computer) -> None:
    asked = {"title": "tests", "fork_sandbox": True}
    result = _call(computer.address, "session_create", asked)
    assert _texts(result) == ["on the computer", computer_tools.FORK_NOTE]
    assert computer.calls == [{"name": "session_create", "arguments": asked}]
    assert computer.hello[0]["server"] == "m-1" and computer.hello[0]["token"] == "t-1"

    # A refusal comes back as it is: there is no session to reach.
    computer.failed = True
    result = _call(computer.address, "session_create", asked)
    assert result["isError"] is True and _texts(result) == ["on the computer"]


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("session_create", {"title": "tests"}),
        ("session_create", {"title": "tests", "fork_sandbox": False}),
        ("session_send", {"fork_sandbox": True}),
    ],
)
def test_every_other_session_call_stays_in_the_lease(
    computer: _Computer, name: str, arguments: dict[str, Any]
) -> None:
    assert _texts(_call(computer.address, name, arguments)) == ["in the lease"]
    assert computer.calls == []


def test_no_copy_is_started_while_the_computer_is_away() -> None:
    # Held but never listening, so nothing answers there.
    with socket.socket() as unheard:
        unheard.bind(("127.0.0.1", 0))
        address = f"tcp:127.0.0.1:{unheard.getsockname()[1]}"
        result = _call(address, "session_create", {"fork_sandbox": True})
        # An ordinary one works in the lease all the same.
        assert _texts(_call(address, "session_create", {})) == ["in the lease"]
    assert result["isError"] is True
    assert "person's computer, which is not connected now" in _texts(result)[0]

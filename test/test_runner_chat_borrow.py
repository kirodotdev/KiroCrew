"""An agent that is itself on a runner borrows another one, with its own files.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "An agent on a runner borrows
one". A real server, the runner the chat is on and the person's own desktop run in
process, and the call goes the whole way: the lease's half packs, the computer's tool
asks the gateway, and the files travel between the two leases. Stood in for: the session
channel that carries the call, and the chat's agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import threading
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import pytest
from aiohttp.test_utils import TestClient
from kirocrew_server_pool_helpers import World, enroll_token, pool_of, world
from test_connected_server_desktop_runner import SESSION, SID, _desktop, runs_here
from test_connected_server_runner_tools import _runner

from kiro_crew import session_environment
from kiro_crew.connected_servers import (
    chat_files,
    computer_tools,
    lease_borrow,
    pool_client,
)
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers import (
    store,
)
from kiro_crew.connected_servers.session_mcp_bridge import TOKEN_ENV
from kiro_crew.kirocrew_server.sandboxes.session_host import HOST_DIR
from kiro_crew.mcp_tools import runner_pools as tools

CHOICE = f"{SID}_p-" + "a" * 16


@pytest.fixture(autouse=True)
def _session_environments_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(session_environment.DEVELOPER_FLAG, "1")


class _Chat:
    """Ada's chat on ``cloud-1``, and her own computer connected to the same server."""

    def __init__(self, w: World, gateway: TestClient, lease: dict[str, Any], work: Path) -> None:
        self.w, self.gateway, self.lease, self.work = w, gateway, lease, work
        self.loop = asyncio.get_running_loop()
        #: Every ``runner_run`` body the gateway was sent.
        self.bodies: list[dict[str, Any]] = []

    def post(self, path: str, body: dict[str, Any], **_kw: Any) -> Any:
        """The computer's tool asking its gateway (``mcp_core._post``)."""
        self.bodies.append(body)

        async def ask() -> Any:
            headers = {"X-Session-Key": SESSION}
            async with self.gateway.post(path, json=body, headers=headers) as answer:
                return await answer.json()

        return asyncio.run_coroutine_threadsafe(ask(), self.loop).result(60)

    async def run(self, ask: Any = None, **arguments: Any) -> dict[str, Any]:
        """The agent's ``runner_run``: the answer it reads, or the refusal as ``error``."""

        def on_computer(given: dict[str, Any]) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": tools.runner_run("runner_run", given)}]}

        given = {"workdir": str(self.work), "pool": "Desktops", "keep": False, **arguments}
        result = await asyncio.to_thread(
            lease_borrow.borrow, ask or on_computer, given, str(self.work)
        )
        text = result["content"][0]["text"]
        try:
            return dict(json.loads(text))
        except ValueError:
            return {"error": text}

    async def leases(self) -> list[dict[str, Any]]:
        _s, body, _ = await self.w.ada.get("/api/v1/leases")
        return list(body["leases"])


@contextlib.asynccontextmanager
async def _chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Chat]:
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        async with _runner(w, tmp_path, token["secret"]) as agent:
            async with _desktop(w, tmp_path, monkeypatch, set()) as (gateway, runners):
                await runners.reconcile()
                [row] = store.servers()
                conn = store.connection(SID)
                assert conn is not None
                asked = {"kind": "workspace", "pools": [pool["id"]]}
                lease = await pool_client.request_lease(row["url"], conn.token, asked)
                while lease["state"] != "active":
                    await asyncio.sleep(0.05)  # flake-ok: asks the server again over HTTP
                    lease = await pool_client.get_lease(row["url"], conn.token, lease["id"])
                session_environment._choices().set(
                    SESSION,
                    CHOICE,
                    "connected_server_pool",
                    placement={"server": SID, "lease": lease["id"]},
                )
                chat = _Chat(w, gateway, lease, agent.workspaces.path(lease["id"]))
                monkeypatch.setattr(
                    tools.mcp_core, "require_strict_session_key", lambda _r: (SESSION, "")
                )
                monkeypatch.setattr(tools.mcp_core, "_post", chat.post)
                yield chat


@pytest.mark.asyncio
@runs_here
async def test_an_agent_on_a_runner_sends_its_files_to_the_persons_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _chat(tmp_path, monkeypatch) as chat:
        project = chat.work / "project"
        (project / "src").mkdir(parents=True)
        (project / "src" / "in.txt").write_text("made on the runner", encoding="utf-8")
        parents: list[Any] = []
        real = pool_client.request_lease

        async def asked(url: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
            parents.append(body.get("parent_id"))
            return await real(url, token, body)

        monkeypatch.setattr(pool_client, "request_lease", asked)
        answer = await chat.run(
            workdir=str(project),
            send=["src"],
            bring_back=["out"],
            command="mkdir out; tr a-z A-Z < src/in.txt > out/up.txt",
        )
        assert answer["status"] == "done" and answer["runner"]["name"] == "ada-pc", answer
        assert answer["files_sent"] == 1 and answer["files_brought_back"] == ["out/up.txt"]
        assert (project / "out" / "up.txt").read_text(encoding="utf-8") == "MADE ON THE RUNNER"
        # The files went between the leases: the call only names them.
        assert "archive" not in chat.bodies[0] and "collected" not in answer
        assert list((chat.work / contract.BORROW_DIR).iterdir()) == []
        # It ends with the chat that borrowed it, and here it was not kept at all.
        assert parents == [chat.lease["id"]]
        assert [lease["id"] for lease in await chat.leases()] == [chat.lease["id"]]


@pytest.mark.asyncio
@runs_here
async def test_nothing_but_plain_files_reaches_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archive is unpacked outside the desktop's sandbox, and an agent wrote it."""
    async with _chat(tmp_path, monkeypatch) as chat:
        outside = tmp_path / "outside"
        outside.mkdir()

        def tampered(given: dict[str, Any]) -> dict[str, Any]:
            path = chat.work / contract.borrow_sent(given[contract.CHAT_FILES]["id"])
            with tarfile.open(path, "w:gz") as tar:
                link = tarfile.TarInfo("link")
                link.type, link.linkname = tarfile.SYMTYPE, str(outside)
                tar.addfile(link)
            text = tools.runner_run("runner_run", given)
            return {"content": [{"type": "text", "text": text}]}

        (chat.work / "a.txt").write_text("a", encoding="utf-8")
        answer = await chat.run(tampered, send=["a.txt"], command="echo ran")
        assert (answer["status"], answer["code"]) == ("refused", "files_unavailable")
        assert "not a plain file" in answer["message"]
        # The desktop was given back, not left borrowed.
        assert [lease["id"] for lease in await chat.leases()] == [chat.lease["id"]]


@pytest.mark.asyncio
@runs_here
async def test_a_file_never_lands_through_a_link_a_step_left_on_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _chat(tmp_path, monkeypatch) as chat:
        mine = tmp_path / "mine.txt"
        mine.write_text("the person's", encoding="utf-8")
        answer = await chat.run(send=[], command=f"ln -s '{mine}' a.txt", keep=True)
        assert answer["exit_code"] == 0, answer
        (chat.work / "a.txt").write_text("the agent's", encoding="utf-8")
        answer = await chat.run(send=["a.txt"], command="echo ran")
        assert answer["status"] == "failed" and "could not be unpacked" in answer["detail"], answer
        assert mine.read_text(encoding="utf-8") == "the person's"


@pytest.mark.asyncio
@runs_here
async def test_a_chat_whose_files_may_not_be_sent_is_told_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _chat(tmp_path, monkeypatch) as chat:
        # A runner from before this: no files are named, and none are read here instead.
        text = await asyncio.to_thread(
            tools.runner_run, "runner_run", {"command": "true", "workdir": str(tmp_path)}
        )
        assert "Update the runner" in text and chat.bodies == []
        answer = await chat.run(
            lambda given: _text(tools.runner_run("runner_run", {**given, "chat_files": {}})),
            send=[],
            command="true",
        )
        assert "names no files of this chat" in answer["error"]
        # A shared folder holds other people's work.
        session_environment._choices().set(SESSION, CHOICE, "connected_server_folder")
        answer = await chat.run(send=[], command="true")
        assert "shared folder cannot borrow" in answer["error"]


def _text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def test_only_a_chat_on_a_server_runner_may_call_it_remotely() -> None:
    def refused(tool: str) -> str | None:
        return session_environment.refuse_local_only_tool(SESSION, "kirocrew-core", tool)

    choices = session_environment._choices()
    choices.set(SESSION, "dev")  # a Coder workspace: its files are not in any lease
    assert "remote workspace" in str(refused("runner_run"))
    with pytest.raises(chat_files.FilesUnavailable, match="cannot borrow"):
        chat_files.lease_of(SESSION)
    choices.set(SESSION, CHOICE, "connected_server_pool")
    assert refused("runner_run") is None and refused("file_send") is not None
    with pytest.raises(chat_files.FilesUnavailable, match="could not be found"):
        chat_files.lease_of(SESSION)
    choices.set(SESSION, None)
    assert chat_files.lease_of(SESSION) is None


def test_an_archive_is_checked_before_it_is_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    def made(name: str, kind: bytes = tarfile.REGTYPE, size: int = 1) -> bytes:
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as tar:
            info = tarfile.TarInfo(name)
            info.type, info.size, info.linkname = kind, size, "a"
            tar.addfile(info, io.BytesIO(b"x" * size))
        return raw.getvalue()

    chat_files.check_files(made("src/a.txt"))
    for name in ("/etc/x", "../x", "a/../../x", "..\\x"):
        with pytest.raises(chat_files.FilesUnavailable, match="outside the folder"):
            chat_files.check_files(made(name))
    for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
        with pytest.raises(chat_files.FilesUnavailable, match="not a plain file"):
            chat_files.check_files(made("a", kind, 0))
    with pytest.raises(chat_files.FilesUnavailable, match="could not be read"):
        chat_files.check_files(b"not an archive")
    monkeypatch.setattr(chat_files, "MAX_UNPACKED_BYTES", 4)
    with pytest.raises(chat_files.FilesUnavailable, match="too large"):
        chat_files.check_files(made("a", size=5))


def test_a_call_that_still_waits_for_a_runner_sends_the_files(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    asked = {"send": ["a.txt"]}
    assert tools.files_to_send(tmp_path, {**asked, "continue": "l-1"})[1] == 1
    # Its command runs already, with the files the first call sent.
    assert tools.files_to_send(tmp_path, {**asked, "continue": "l-1/x-1"}) == (b"", 0, [])


def test_what_the_session_host_keeps_is_never_sent(tmp_path: Path) -> None:
    assert contract.BORROW_DIR.startswith(HOST_DIR + "/")
    (tmp_path / HOST_DIR).mkdir()
    (tmp_path / HOST_DIR / "mcp.key").write_text("k", encoding="utf-8")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    _raw, sent, skipped = tools.pack(tmp_path, [".", f"{HOST_DIR}/mcp.key"])
    assert (sent, skipped) == (1, [])


# -- the lease's tool server --------------------------------------------------------------

#: Stands in for the lease's own core server; ``quit`` ends it.
_IN_LEASE = r"""
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg["params"]["name"] == "quit":
        sys.exit(3)
    text = "in the lease, beside " + os.environ.get("KIROCREW_TOOLS_BESIDE_COMPUTER", "")
    out = {"content": [{"type": "text", "text": text}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}), flush=True)
"""


class _Computer:
    """The person's computer at the end of the session host's bridge."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = f"tcp:127.0.0.1:{self.listener.getsockname()[1]}"
        self.calls: list[dict[str, Any]] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                sock, _ = self.listener.accept()
                threading.Thread(target=self._talk, args=(sock,), daemon=True).start()

    def _talk(self, sock: socket.socket) -> None:
        with sock, sock.makefile("rb") as reader:
            assert json.loads(reader.readline())["token"] == "t-1"
            for line in reader:
                msg = json.loads(line)
                if "id" not in msg:
                    continue
                if msg["method"] == "tools/call":
                    self.calls.append(msg["params"])
                result = _text(json.dumps({"status": "done"}))
                answer = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                sock.sendall(json.dumps(answer).encode() + b"\n")


@pytest.fixture
def computer() -> Iterator[_Computer]:
    found = _Computer()
    yield found
    found.listener.close()


@contextlib.contextmanager
def _server(address: str, home: Path, command: list[str]) -> Iterator[Any]:
    argv = [sys.executable, "-m", "kiro_crew.connected_servers.computer_tools"]
    argv += ["--connect", address, "--session", "s-1", "--home", str(home)]
    child = subprocess.Popen(
        [*argv, "--server", "kirocrew-core=m-1", *(["--", *command] if command else [])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, TOKEN_ENV: "t-1"},
        cwd=home,
    )
    try:
        yield child
    finally:
        child.kill()
        child.wait()
        for pipe in (child.stdin, child.stdout):
            assert pipe is not None
            with contextlib.suppress(OSError):
                pipe.close()


def _ask(child: Any, name: str, arguments: dict[str, Any]) -> str:
    params = {"name": name, "arguments": arguments}
    msg = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}
    child.stdin.write(json.dumps(msg).encode() + b"\n")
    child.stdin.flush()
    line = child.stdout.readline()
    return str(json.loads(line)["result"]["content"][0]["text"]) if line else ""


def _bridge(address: str) -> list[str]:
    argv = [sys.executable, "-m", computer_tools.BRIDGE_MODULE, "--connect", address]
    return [*argv, "--session", "s-1", "--server", "m-1"]


@pytest.mark.parametrize("where", ["lease", "computer", "computer-tools"])
def test_the_files_go_with_the_call_wherever_the_chats_tools_run(
    computer: _Computer, tmp_path: Path, where: str
) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    name, asked = "runner_run", {"command": "make", "send": ["a.txt"]}
    command = {
        "lease": [sys.executable, "-c", _IN_LEASE],
        "computer": _bridge(computer.address),
        "computer-tools": [],
    }[where]
    if not command:
        name = "computer_tool_call"
        asked = {"server": "kirocrew-core", "tool": "runner_run", "arguments": asked}
    with _server(computer.address, tmp_path, command) as child:
        answer = json.loads(_ask(child, name, asked))
        other = _ask(child, "memory_recall", {}) if command else ""
    assert answer == {"status": "done", "files_sent": 1}
    [sent] = [c["arguments"] for c in computer.calls if c["name"] == "runner_run"]
    assert sent["command"] == "make" and "send" not in sent
    assert sent[contract.CHAT_FILES]["sent"] is True
    # Every other call goes where it went before.
    assert (
        other
        == {
            "lease": "in the lease, beside 1",
            "computer": '{"status": "done"}',
            "computer-tools": "",
        }[where]
    )


def test_without_the_computer_the_agent_is_told_and_a_server_that_ends_is_seen(
    tmp_path: Path,
) -> None:
    # Held but never listening, so nothing answers there.
    with socket.socket() as unheard:
        unheard.bind(("127.0.0.1", 0))
        address = f"tcp:127.0.0.1:{unheard.getsockname()[1]}"
        with _server(address, tmp_path, [sys.executable, "-c", _IN_LEASE]) as child:
            for name in ("runner_targets", "runner_run"):
                assert "which is not connected now" in _ask(child, name, {"command": "true"})
            assert _ask(child, "quit", {}) == ""
            assert child.wait(30) == 3


def test_the_tools_are_listed_beside_the_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_tools.catalog import runner_pools as catalog

    monkeypatch.setattr("kiro_crew.connected_servers.flag.refusal", lambda cfg=None: "off")
    assert catalog.advertised() == []
    monkeypatch.setenv(computer_tools.ON_RUNNER_ENV, "1")
    assert {t["name"] for t in catalog.advertised()} == computer_tools.BORROW_TOOLS

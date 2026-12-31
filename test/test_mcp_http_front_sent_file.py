"""Over the front, a call that sends a file hands the shared server a copy of it.

A shared ``kirocrew-core`` opens no path a call names: it takes the sealed copy the chat's
stub made (``mcp_sent_file``). A chat on the front has no stub, so the front makes it, in a
sandbox made from what the chat's engine was wrapped with: what the chat cannot open is not
sent. The cases with a real sandbox need unprivileged user and mount namespaces.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import (
    grant_frame,
    registers_name_only,
    release,
    rpc_answer,
    start_front,
)

from kiro_crew import mcp_caller
from kiro_crew import mcp_mate_decision_cards as cards
from kiro_crew import mcp_sent_file, sandbox
from kiro_crew.browser_harness import upload_copy
from kiro_crew.hooks import safe_read_file_bytes
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_gateway import http_front, http_rule, http_sent_file, per_chat_copy, spill
from kiro_crew.testing.wait import default_timeout

TOKEN, NONCE = "c5" * 32, "7" * 32


class _Chat:
    """One chat's MCP session with *server* on the front."""

    def __init__(self, http: aiohttp.ClientSession, port: int, server: str) -> None:
        self._http = http
        self._url = f"http://127.0.0.1:{port}/mcp/{server}"

    async def post(self, body: dict[str, Any]) -> Any:
        async with self._http.post(self._url, json={"jsonrpc": "2.0", **body}) as resp:
            if sid := resp.headers.get("Mcp-Session-Id"):
                self._http.headers["Mcp-Session-Id"] = sid
            return await rpc_answer(resp) if resp.status == 200 else None

    async def call(self, req_id: int, tool: str, **args: Any) -> Any:
        params = {"name": tool, "arguments": args}
        return await self.post({"id": req_id, "method": "tools/call", "params": params})


@pytest.fixture(name="home")
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    return home


@pytest.fixture(name="calls")
def _calls(home: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The params of each tool call that reached the server."""
    registers_name_only(monkeypatch)
    return []


def _daemon(calls: list[dict[str, Any]]) -> Any:
    async def serve(reader: Any, writer: Any, identity: Any) -> None:
        await reader.readline()
        named = {"type": "registered", "sent_key": mcp_sent_file.key_for(NONCE)}
        writer.write(json.dumps(named).encode() + b"\n")
        await reader.readline()
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if msg.get("method") == "tools/call":
                calls.append(msg["params"])
            if "id" in msg:
                writer.write(json.dumps({"id": msg["id"], "result": {}}).encode() + b"\n")
                await writer.drain()

    return serve


def _engine(folder: Path, mode: str = "off", wrapped: bool = False, **wrap: Any) -> dict[str, Any]:
    """The launch in a grant: an engine in *folder*, wrapped with *wrap* at tier *mode*."""
    return {
        "wrap": {"mode": mode, **wrap},
        "background": False,
        "scoped": False,
        "wrapped": wrapped,
        "rlimit": "session-host",
        "env": {"HOME": os.environ["HOME"]},
        "work_dir": str(folder),
        "scope_owner": "c",
    }


async def _with_chat(
    calls: list[dict[str, Any]], run: Any, engine: Any, server: str = "kirocrew-core"
) -> None:
    port = await start_front(_daemon(calls))
    try:
        frame = grant_frame(TOKEN, "stub-1", "c", launch=engine, servers={server: []})
        prepared = {"engine": per_chat_copy.parse_launch(engine)}
        http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
        (grant,) = http_front._GRANTS.values()
        grant.rule = http_rule.NOT_IN_FORCE
        grant.rule_known.set()
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            chat = _Chat(http, port, server)
            await chat.post({"id": 1, "method": "initialize", "params": {}})
            await run(chat)
    finally:
        await http_front.stop()
        release()


def _server_reads(
    params: dict[str, Any],
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str = "file_send",
    where: str = "",
) -> Any:
    """What *tool* reads on the shared server for a call that came with *params*."""
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    mcp_caller.set_current_tenant_nonce(NONCE)
    mcp_caller.CURRENT_CALL_META.set(params.get("_meta"))
    try:
        return mcp_sent_file.read_chat_file(str(path), tool, where)
    finally:
        mcp_caller.CURRENT_CALL_META.set(None)
        mcp_caller.set_current_tenant_nonce("")


@pytest.mark.asyncio
async def test_the_server_gets_the_file_the_chat_sends(home, calls, tmp_path, monkeypatch):
    mine, gone = tmp_path / "report.txt", tmp_path / "gone.txt"
    mine.write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "file_send", path=str(mine))
        await chat.call(3, "file_send", path=str(gone))
        await chat.call(4, "wait", seconds=1)

    await _with_chat(calls, run, _engine(tmp_path))
    sent, missing, other = calls
    assert sent["arguments"] == {"path": str(mine)}
    assert _server_reads(sent, mine, monkeypatch) == b"the report"
    assert _server_reads(missing, gone, monkeypatch) is None
    assert mcp_sent_file.SENT_FILE_META_KEY not in other.get("_meta", {})
    assert list((home / "mcp_spill").iterdir()) == []


@pytest.mark.asyncio
async def test_the_gateway_gets_the_files_of_an_upload(home, calls, tmp_path):
    mine = tmp_path / "report.txt"
    mine.write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "browser", op="upload", args={"ref": "e4", "path": str(mine)})
        await chat.call(3, "browser", op="click", args={"ref": "e4"})

    await _with_chat(calls, run, _engine(tmp_path))
    sent, other = calls
    token, taken = sent["_meta"][mcp_sent_file.SENT_FILE_META_KEY], tmp_path / "taken"
    (group,) = upload_copy.read_list(token)["groups"]
    assert group["files"] == [[str(mine), ""]]
    upload_copy.read_files(token, [(taken, group["sizes"][0])])
    assert taken.read_bytes() == b"the report"
    assert mcp_sent_file.SENT_FILE_META_KEY not in other.get("_meta", {})


@pytest.mark.asyncio
async def test_a_copy_that_takes_too_long_is_told_as_that(calls, tmp_path, monkeypatch):
    monkeypatch.setattr(http_sent_file, "_COPY_TIMEOUT_SECS", 0)
    mine = tmp_path / "report.txt"
    mine.write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "file_send", path=str(mine))

    await _with_chat(calls, run, _engine(tmp_path))
    with pytest.raises(mcp_sent_file.NotCopiedError, match="took longer than"):
        _server_reads(calls[0], mine, monkeypatch)


@pytest.mark.asyncio
async def test_a_relative_path_is_a_file_in_the_chats_folder(calls, tmp_path, monkeypatch):
    """The front and the server each run in another folder."""
    assert {*http_sent_file._PATH_ARGUMENT, cards.OPEN} == set(mcp_sent_file.SENT_FILES)
    folder = tmp_path / "project"
    (folder / "out").mkdir(parents=True)
    (folder / "out" / "report.txt").write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "file_send", path="out/report.txt")
        await chat.call(3, "file_send", path="~/notes.txt")

    await _with_chat(calls, run, _engine(folder))
    sent, from_home = calls
    named = Path(sent["arguments"]["path"])
    assert named == folder / "out" / "report.txt"
    assert _server_reads(sent, named, monkeypatch) == b"the report"
    assert from_home["arguments"] == {"path": "~/notes.txt"}


@pytest.mark.asyncio
async def test_a_task_runs_spec_is_read_in_the_chats_folder(calls, tmp_path, monkeypatch):
    """Its text sent in place of a path names no file, so nothing is copied for it."""
    folder = tmp_path / "project"
    folder.mkdir()
    spec, inline = folder / "plan.md", f"{mcp_sent_file.INLINE_SPEC}- [ ] one step"
    spec.write_bytes(b"- [ ] one step")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "task_run", spec="plan.md")
        await chat.call(3, "task_run", spec=inline)

    await _with_chat(calls, run, _engine(folder))
    sent, whole = calls
    assert sent["arguments"] == {"spec": str(spec)}
    read = _server_reads(sent, spec, monkeypatch, "task_run")
    assert read == os.fsencode(os.path.realpath(spec)) + b"\0- [ ] one step"
    assert whole["arguments"] == {"spec": inline}
    assert mcp_sent_file.SENT_FILE_META_KEY not in whole.get("_meta", {})


@pytest.mark.asyncio
async def test_a_card_gets_the_pictures_the_chat_can_open(calls, tmp_path, monkeypatch):
    """A card with no picture file starts no copy."""
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"the picture")
    card = {"title": "Good?", "kind": "go", "answers": [{"id": "a", "label": "Use it"}]}
    pictured = {**card["answers"][0], "picture": str(shot)}

    async def run(chat: _Chat) -> None:
        await chat.call(2, cards.OPEN, **card, images=[{"path": str(shot)}])
        await chat.call(3, cards.OPEN, **{**card, "answers": [pictured]})
        await chat.call(4, cards.OPEN, **card)

    await _with_chat(calls, run, _engine(tmp_path), "kirocrew-mate")
    image, answer, plain = calls
    for sent, where in ((image, "images[0].path"), (answer, "answers[0].picture")):
        assert _server_reads(sent, shot, monkeypatch, cards.OPEN, where) == b"the picture"
    assert plain["arguments"] == card
    assert mcp_sent_file.SENT_FILE_META_KEY not in plain.get("_meta", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["its sandbox cannot be applied", "none in the grant"])
async def test_no_copy_is_made_outside_the_chats_sandbox(calls, tmp_path, monkeypatch, engine):
    mine = tmp_path / "report.txt"
    mine.write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "file_send", path=str(mine))

    unwrappable = _engine(tmp_path, wrapped=True) if engine.startswith("its") else None
    await _with_chat(calls, run, unwrappable)
    with pytest.raises(mcp_sent_file.NotCopiedError):
        _server_reads(calls[0], mine, monkeypatch)


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform != "linux" or not sandbox.userns_available(),
    reason="this host cannot build the Linux namespace sandbox",
)
@pytest.mark.parametrize("tier", ["standard", "strict"])
async def test_only_what_the_chat_can_open_is_sent(home, calls, tmp_path, monkeypatch, tier):
    monkeypatch.setenv("HOME", str(tmp_path / "person"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    hidden = tmp_path / "scratch"
    files = {
        "a temp file of its own": hidden / "mine" / "chart.txt",
        "a file of its owner": tmp_path / "person" / "notes.txt",
        "another chat's temp file": hidden / "other" / "chart.txt",
        "a credential folder": tmp_path / "person" / ".docker" / "context.txt",
    }
    for text, path in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        assert safe_read_file_bytes(str(path)) is not None, "gatewayd itself could open it"

    async def run(chat: _Chat) -> None:
        for req_id, path in enumerate(files.values(), 2):
            await chat.call(req_id, "file_send", path=str(path))

    engine = _engine(
        hidden / "mine",
        tier,
        wrapped=True,
        extra_hidden_dirs=[str(hidden)],
        extra_private_dirs=[str(hidden / "mine")],
    )
    try:
        await _with_chat(calls, run, engine)
    finally:
        sandbox.reset_backend()
    got = [_server_reads(sent, path, monkeypatch) for sent, path in zip(calls, files.values())]
    assert got == [b"a temp file of its own", b"a file of its owner", None, None]


@pytest.mark.asyncio
async def test_a_send_cancelled_while_its_file_is_copied_never_runs(calls, tmp_path, monkeypatch):
    copying, copied = asyncio.Event(), asyncio.Event()

    async def held(launch: Any, order: bytes) -> None:
        copying.set()
        await asyncio.wait_for(copied.wait(), default_timeout())

    monkeypatch.setattr(http_sent_file, "_copy_in_sandbox", held)

    async def run(chat: _Chat) -> None:
        send = asyncio.ensure_future(chat.call(2, "file_send", path=str(tmp_path / "a.txt")))
        await asyncio.wait_for(copying.wait(), default_timeout())
        await chat.post({"method": "notifications/cancelled", "params": {"requestId": 2}})
        copied.set()
        answer = await asyncio.wait_for(send, default_timeout())
        assert answer["error"]["message"] == "request cancelled"

    await _with_chat(calls, run, _engine(tmp_path))
    assert calls == []

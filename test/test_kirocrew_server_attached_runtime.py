"""A runner chat that goes on while the person's computer is off.

The chat's own Kiro Crew attaches to the conversation the session host holds
(:mod:`kiro_crew.kirocrew_server.sandboxes.session_attach`). A real session host runs
here with a real harness process, its server out of reach; the runtime is a socket
that speaks to the host as the attach bridge does.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional

import aiohttp
import pytest
import pytest_asyncio

from kiro_crew.acp.runner_gate import held_there
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.sandboxes import session_host, session_live_turn
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost
from kiro_crew.testing.wait import async_wait_until, await_until

#: ``ask`` asks for permission and says what it was told; ``die`` ends the harness;
#: ``wait`` runs until it is cancelled; ``kiro`` asks as a Kiro engine does, and ``gate``
#: as DeepSeek does with Kiro Crew's gate in it; ``past`` runs a call it never asked about.
_HARNESS = r"""
import json, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

def update(**fields):
    send({"method": "session/update", "params": {"sessionId": "acp-1", "update": fields}})

def say(text):
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})

def boundary(kind, **fields):
    update(sessionUpdate="session_info_update", _meta={"kiro": {"kind": kind, **fields}})

turn = None
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/close":
        send({"id": msg["id"], "result": {}})
    elif method in ("session/new", "session/load", "session/resume"):
        opened_by = method
        options = [{"id": "model", "currentValue": "auto"}]
        send({"id": msg["id"], "result": {"sessionId": "acp-1", "configOptions": options}})
    elif method == "session/prompt":
        turn, text = msg["id"], msg["params"]["prompt"]
        say("doing " + text + " in " + msg["params"].get("sessionId", ""))
        if text == "kiro":
            boundary("turn_start", userMessageTag="t")
            for call in ("done", "open"):
                update(sessionUpdate="tool_call", toolCallId=call, status="pending")
            update(sessionUpdate="tool_call_update", toolCallId="done", status="completed")
            ask = {"sessionId": "acp-1", "toolCall": {"toolCallId": "open"}, "options": []}
            send({"id": 900, "method": "session/request_permission", "params": ask})
            continue
        if text == "opened by":
            say(opened_by)
        if text in ("gate", "past"):
            update(sessionUpdate="tool_call", toolCallId="open", status="in_progress")
            if text == "past":
                update(sessionUpdate="tool_call_update", toolCallId="open", status="completed")
                continue
            allow = {"optionId": "yes", "kind": "allow_once"}
            deny = {"optionId": "no", "kind": "reject_once"}
            ask = {"sessionId": "acp-1", "toolCall": {"toolCallId": "open"}}
            ask["options"] = [allow, deny]
            send({"id": 901, "method": "session/request_permission", "params": ask})
            continue
        if text == "die":
            sys.exit("killed")
        if text == "ask":
            send({"id": 900, "method": "session/request_permission", "params": {"options": []}})
        elif text != "wait":
            send({"id": turn, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        send({"id": turn, "result": {"stopReason": "cancelled"}})
    elif method is None and msg.get("id") == 901:
        # Whatever it is told, the call goes on: only a yes makes that right.
        update(sessionUpdate="tool_call_update", toolCallId="open", status="completed")
        send({"id": turn, "result": {"stopReason": "end_turn"}})
    elif method is None and msg.get("id") == 900:
        say("told " + msg["result"]["outcome"])
        send({"id": turn, "result": {"stopReason": "end_turn"}})
"""


class _Runtime:
    """The lease gateway's runtime for the chat, attached to the host."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer
        self.seen: list[dict[str, Any]] = []

    async def say(self, msg: dict[str, Any]) -> None:
        self.writer.write(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")
        await self.writer.drain()

    async def ask(self, n: int, method: str, params: Optional[dict[str, Any]] = None) -> Any:
        await self.say({"id": n, "method": method, "params": params or {}})
        return await self.until(lambda m: m.get("id") == n and "method" not in m)

    async def prompt(self, n: int, text: str) -> None:
        params = {"sessionId": "mine", "prompt": text}
        await self.say({"id": n, "method": "session/prompt", "params": params})

    async def until(self, test: Any) -> dict[str, Any]:
        while True:
            line = await await_until(
                asyncio.ensure_future(self.reader.readline()), what="a line from the host"
            )
            assert line, "the host closed the runtime"
            self.seen.append(json.loads(line))
            if test(self.seen[-1]):
                return self.seen[-1]


class _Lease:
    """One lease's session host; what it sends each of the person's clients."""

    def __init__(self, host: SessionHost) -> None:
        self.host = host
        self.sent: list[dict[str, Any]] = []
        self.wakes = 0
        self.runtimes: list[_Runtime] = []

    async def attach(self, session: str = "s-1") -> _Runtime:
        _, _, port = self.host.mcp.address.rpartition(":")
        reader, writer = await asyncio.open_connection("127.0.0.1", int(port))
        hello = {
            "token": self.host.mcp.token,
            "session": session,
            "server": contract.ATTACH_SERVER,
        }
        writer.write(json.dumps(hello).encode() + b"\n")
        self.runtimes.append(_Runtime(reader, writer))
        return self.runtimes[-1]

    async def opened(self, session: str = "s-1") -> _Runtime:
        """An attached runtime that opened the conversation as a gateway's does."""
        made = await self.attach(session)
        assert (await made.ask(1, "initialize"))["result"]["protocolVersion"] == 1
        await made.ask(2, "session/load", {"sessionId": "mine"})
        return made

    async def frame(self, client: str, msg: dict[str, Any], **extra: Any) -> None:
        """A frame from one of Ada's clients, as the server passes it on."""
        about = {"title": "Plan", "mode": "ask", **extra.pop("about", {})}
        body = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg, **extra}
        await self.host._on_frame(
            json.dumps({**body, "client": client, "member": "ada", contract.FIELD_CREW: about})
        )

    async def left(self, client: str) -> None:
        await self.host._on_frame(json.dumps({"type": contract.TYPE_LEFT, "client": client}))

    def answers(self, n: int) -> list[dict[str, Any]]:
        return [
            f["msg"]
            for f in self.sent
            if f.get("type") == "acp" and f["msg"].get("id") == n and "method" not in f["msg"]
        ]


class _Wire:
    """The host leg, kept in memory: the server is where the person's clients are."""

    closed = False

    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self.sent = sent

    async def send_str(self, text: str) -> None:
        self.sent.append(json.loads(text))


@pytest_asyncio.fixture
async def lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Lease]:
    harness = tmp_path / "harness.py"
    harness.write_text(_HARNESS, encoding="utf-8")
    folder = tmp_path / "work"
    folder.mkdir()
    host = SessionHost(
        "l-1",
        LeaseShell("l-1", folder),
        "ws://127.0.0.1:9/",
        lambda: "pcr_test",
        argv_for=lambda _h: [sys.executable, "-I", str(harness)],
    )
    made = _Lease(host)

    async def adopt(wire: str, *_args: Any, wake: bool = False, **_kw: Any) -> dict[str, Any]:
        if wake:
            made.wakes += 1
            await made.opened(wire)
            await async_wait_until(lambda: len(host.local.clients) == len(made.runtimes))
        return {}

    async def dial(_http: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(host.crew, "adopt", adopt)
    monkeypatch.setattr(host.crew, "begin", lambda *_a: None)
    monkeypatch.setattr(host, "_dial_forever", dial)
    async with aiohttp.ClientSession() as http:
        host.start(http)
        await async_wait_until(lambda: host.mcp.address)
        host.ws = _Wire(made.sent)  # type: ignore[assignment]
        try:
            await made.frame("pc", {"id": 1, "method": "initialize"})
            await made.frame("pc", {"id": 2, "method": "session/new", "params": {}})
            assert made.answers(2)[0]["result"]["sessionId"] == "acp-1"
            yield made
        finally:
            for runtime in made.runtimes:
                runtime.writer.close()
            with contextlib.suppress(Exception):
                await host.stop()


@pytest.mark.asyncio
async def test_a_runtime_joins_the_conversation_and_never_starts_one(lease: _Lease) -> None:
    runtime = await lease.attach()
    new = await runtime.ask(1, "session/new", {"cwd": "/elsewhere"})
    assert new["result"]["sessionId"] == "acp-1"
    # The model is the person's to choose: answered with what it is, and not passed on.
    option = {"sessionId": "acp-1", "configId": "model", "value": "other"}
    kept = await runtime.ask(2, "session/set_config_option", option)
    assert kept["result"]["configOptions"] == [{"id": "model", "currentValue": "auto"}]
    refused = await runtime.ask(3, "fs/write_text_file", {"path": "x"})
    assert refused["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_a_runtime_for_a_chat_the_host_does_not_hold_is_closed(lease: _Lease) -> None:
    runtime = await lease.attach("s-gone")
    line = await await_until(asyncio.ensure_future(runtime.reader.readline()), what="the end")
    assert line == b"" and lease.host.local.clients == {}


@pytest.mark.asyncio
async def test_a_turn_it_starts_runs_on_the_same_conversation_and_reaches_the_person(
    lease: _Lease,
) -> None:
    runtime = await lease.opened()
    runtime.writer.write(b"not json\n[]\n")  # skipped, and the next line is read
    await runtime.prompt(3, "report")
    said = await runtime.until(lambda m: m.get("method") == "session/update")
    # The harness hears its own id for the conversation, the runtime the one it opened.
    assert said["params"]["update"]["content"]["text"] == "doing report in acp-1"
    assert said["params"]["sessionId"] == "mine"
    done = await runtime.until(lambda m: m.get("id") == 3)
    assert done["result"]["stopReason"] == "end_turn"
    texts = [json.dumps(f) for f in lease.sent if f.get("type") == "acp"]
    assert any("doing report" in t for t in texts)


@pytest.mark.asyncio
async def test_an_ask_with_the_computer_off_goes_to_the_chats_own_kiro_crew(
    lease: _Lease,
) -> None:
    await lease.frame("pc", {"id": 3, "method": "session/prompt", "params": {"prompt": "ask"}})
    await async_wait_until(lambda: lease.host.sessions["s-1"].asks)
    assert lease.wakes == 0  # Ada's own client has it
    await lease.left("pc")
    await async_wait_until(lambda: lease.runtimes)
    [runtime] = lease.runtimes
    ask = await runtime.until(lambda m: m.get("method") == "session/request_permission")
    assert lease.wakes == 1
    await runtime.say({"id": ask["id"], "result": {"outcome": "allowed"}})
    told = await runtime.until(lambda m: "told allowed" in json.dumps(m))
    assert told and lease.host.sessions["s-1"].asks == {}
    # It did not start this turn, so it is told that it ended.
    ended = await runtime.until(lambda m: "_claude/origin" in json.dumps(m))
    assert ended["params"]["sessionId"] == "mine"


_RULES = {"agent": "a", "agents": [{"id": "a"}]}


async def _kiro_asks(lease: _Lease, about: dict[str, Any]) -> Any:
    """A Kiro chat whose turn asks, and whose person then goes away; its session."""
    kiro: dict[str, Any] = {"session": "s-k", "harness": "kas"}
    await lease.frame("pc", {"id": 11, "method": "initialize"}, **kiro)
    await lease.frame("pc", {"id": 12, "method": "session/new", "params": {}}, **kiro)
    prompt = {"id": 13, "method": "session/prompt", "params": {"prompt": "kiro"}}
    await lease.frame("pc", prompt, **kiro, about=about)
    session = lease.host.sessions["s-k"]
    await async_wait_until(lambda: session.asks)
    return session


@pytest.mark.asyncio
async def test_a_kiro_ask_goes_to_the_lease_with_what_it_needs_to_judge_it(lease: _Lease) -> None:
    session = await _kiro_asks(lease, {contract.CREW_RULES: _RULES})
    await lease.left("pc")
    await async_wait_until(lambda: lease.runtimes)
    [runtime] = lease.runtimes
    ask = await runtime.until(lambda m: m.get("method") == "session/request_permission")
    # It attached mid-turn: the turn's start and the open call come first, once, and
    # the call that is over does not.
    updates = [m["params"]["update"] for m in runtime.seen if m.get("method") == "session/update"]
    assert [u["sessionUpdate"] for u in updates] == ["session_info_update", "tool_call"]
    assert updates[1]["toolCallId"] == "open"
    assert {m["params"]["sessionId"] for m in runtime.seen if "method" in m} == {"mine"}
    await runtime.say({"id": ask["id"], "result": {"outcome": "allowed"}})
    # The engine broke off with no turn_end of its own, so the host says that it ended.
    await runtime.until(lambda m: "_claude/origin" in json.dumps(m))
    assert session.asks == {} and session.live.frames() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("about", [{}, {contract.CREW_RULES: None}])
async def test_a_kiro_ask_its_computer_must_judge_waits_for_the_person(
    lease: _Lease, about: dict[str, Any]
) -> None:
    session = await _kiro_asks(lease, about)
    await lease.left("pc")
    await lease.host._pass_on_asks()
    assert not lease.host.local._waking and lease.wakes == 0 and session.asks


@pytest.mark.asyncio
async def test_a_kiro_ask_waits_when_the_turn_is_too_large_to_hand_over(
    lease: _Lease, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_live_turn, "MAX_CALLS", 1)
    session = await _kiro_asks(lease, {contract.CREW_RULES: _RULES})
    await lease.left("pc")
    await lease.host._pass_on_asks()
    assert lease.wakes == 0 and session.asks


_DSH: dict[str, Any] = {"session": "s-d", "harness": "deepseek"}


async def _deepseek(lease: _Lease, text: str, about: dict[str, Any]) -> Any:
    """A DeepSeek chat sent ``text``; its session."""
    await lease.frame("pc", {"id": 21, "method": "initialize"}, **_DSH)
    await lease.frame("pc", {"id": 22, "method": "session/new", "params": {}}, **_DSH)
    prompt = {"id": 23, "method": "session/prompt", "params": {"prompt": text}}
    await lease.frame("pc", prompt, **_DSH, about=about)
    return lease.host.sessions["s-d"]


def _chose(ask: dict[str, Any], option: str) -> dict[str, Any]:
    return {"id": ask["id"], "result": {"outcome": {"outcome": "selected", "optionId": option}}}


@pytest.mark.asyncio
async def test_a_deepseek_ask_goes_to_the_lease_and_its_call_completes(lease: _Lease) -> None:
    session = await _deepseek(lease, "gate", {contract.CREW_RULES: _RULES})
    # The computer leaves the record of asks to the host, which sees every client's.
    assert held_there(lease.answers(21)[0]["result"]["agentCapabilities"])
    await async_wait_until(lambda: session.asks)
    await lease.left("pc")
    await async_wait_until(lambda: lease.runtimes)
    [runtime] = lease.runtimes
    ask = await runtime.until(lambda m: m.get("method") == "session/request_permission")
    calls = [m["params"]["update"] for m in runtime.seen if m.get("method") == "session/update"]
    assert [u.get("toolCallId") for u in calls] == ["open"]  # the open call first, once
    await runtime.say(_chose(ask, "yes"))
    # DeepSeek never says that a turn ended, so the host does.
    await runtime.until(lambda m: "_claude/origin" in json.dumps(m))
    assert session.proc is not None and session.proc.returncode is None


@pytest.mark.asyncio
@pytest.mark.parametrize("about", [{}, {contract.CREW_RULES: None}])
async def test_a_deepseek_ask_its_computer_must_judge_waits(
    lease: _Lease, about: dict[str, Any]
) -> None:
    session = await _deepseek(lease, "gate", about)
    await async_wait_until(lambda: session.asks)
    await lease.left("pc")
    await lease.host._pass_on_asks()
    assert lease.wakes == 0 and session.asks


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["past", "gate"])
async def test_a_call_that_ran_without_a_yes_ends_the_harness(lease: _Lease, text: str) -> None:
    session = await _deepseek(lease, text, {})
    proc = session.proc
    if text == "gate":
        await async_wait_until(lambda: session.asks)
        [ask] = session.asks.values()
        await lease.frame("pc", _chose(ask, "no"), **_DSH)
    await async_wait_until(lambda: lease.answers(23))
    said = lease.answers(23)[0]["error"]["message"]
    assert "Kiro Crew's gate" in said and "so it was stopped" in said
    await async_wait_until(lambda: proc.returncode is not None)
    # The next message starts another, which takes the conversation back its own way.
    prompt = {"id": 24, "method": "session/prompt", "params": {"prompt": "opened by"}}
    await lease.frame("pc", prompt, **_DSH)
    await async_wait_until(lambda: lease.answers(24))
    assert "session/resume" in json.dumps(lease.sent)


@pytest.mark.asyncio
async def test_a_client_that_closes_its_side_leaves_the_running_turn_alone(lease: _Lease) -> None:
    session = await _deepseek(lease, "wait", {})
    close = {"method": "session/close", "params": {"sessionId": "acp-1"}}
    await lease.frame("pc", {"id": 25, **close}, **_DSH)
    assert lease.answers(25)[0]["result"] == {} and session.opened is not None
    await lease.frame("pc", {"method": "session/cancel", "params": {}}, **_DSH)
    await async_wait_until(lambda: session.turn is None)
    # Between turns the harness lets go of it, and takes it back for the next message.
    await lease.frame("pc", {"id": 26, **close}, **_DSH)
    await async_wait_until(lambda: lease.answers(26))
    assert session.opened is None
    prompt = {"id": 27, "method": "session/prompt", "params": {"prompt": "opened by"}}
    await lease.frame("pc", prompt, **_DSH)
    await async_wait_until(lambda: lease.answers(27))
    assert session.opened is not None and "session/resume" in json.dumps(lease.sent)


@pytest.mark.asyncio
async def test_a_runtime_that_resumes_joins_too(lease: _Lease) -> None:
    made = await lease.attach()
    await made.ask(1, "initialize")
    answer = await made.ask(2, "session/resume", {"sessionId": "mine"})
    assert answer["result"]["configOptions"]


def test_the_open_calls_of_a_turn_are_kept_and_no_more() -> None:
    def frame(**update: Any) -> dict[str, Any]:
        return {"method": "session/update", "params": {"update": update}}

    def boundary(kind: str, **meta: Any) -> dict[str, Any]:
        kiro = {"kind": kind, **meta}
        return frame(sessionUpdate="session_info_update", _meta={"kiro": kiro})

    live = session_live_turn.LiveTurn()
    start = boundary("turn_start")
    live.note(start)
    opened = frame(sessionUpdate="tool_call", toolCallId="a", rawInput={"command": "ls"})
    early = frame(sessionUpdate="tool_call_update", toolCallId="a", status="in_progress")
    live.note(opened)
    live.note(early)
    later = frame(sessionUpdate="tool_call_update", toolCallId="a", status="in_progress", n=1)
    live.note(later)
    again = frame(sessionUpdate="tool_call_update", toolCallId="a", status="in_progress")
    live.note(again)
    # A sub-agent's own boundary is not the turn's.
    live.note(boundary("turn_end", agentSubtaskId="sub-1"))
    live.note({"method": "session/update", "params": None})
    assert live.running and live.frames() == [start, opened, later, again]
    live.note(boundary("turn_end"))
    assert not live.running and live.frames() == [] and live.number == 1


@pytest.mark.asyncio
async def test_an_ask_goes_back_to_the_person_who_returns_before_it_is_answered(
    lease: _Lease, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nobody(*_args: Any, **_kw: Any) -> dict[str, Any]:
        return {}  # the lease's Kiro Crew does not run

    monkeypatch.setattr(lease.host.crew, "adopt", nobody)
    await lease.frame("pc", {"id": 3, "method": "session/prompt", "params": {"prompt": "ask"}})
    await async_wait_until(lambda: lease.host.sessions["s-1"].asks)
    await lease.left("pc")
    await async_wait_until(lambda: not lease.host.local._waking)
    lease.sent.clear()
    await lease.host._on_frame(json.dumps({"type": "hello", "client": "pc-2", "member": "ada"}))
    [ask] = lease.host.sessions["s-1"].asks
    [again] = [f for f in lease.sent if f.get("type") == "acp" and f["msg"].get("id") == ask]
    assert again["to"] == "pc-2"
    await lease.frame("pc-2", {"id": ask, "result": {"outcome": "allowed"}})
    await async_wait_until(lambda: lease.host.sessions["s-1"].turn is None)


@pytest.mark.asyncio
async def test_a_runtime_stops_its_own_turn_and_not_the_persons(lease: _Lease) -> None:
    runtime = await lease.opened()
    session = lease.host.sessions["s-1"]
    await lease.frame("pc", {"id": 3, "method": "session/prompt", "params": {"prompt": "wait"}})
    await runtime.prompt(4, "wait")
    await async_wait_until(lambda: session.queue)
    await runtime.say({"method": "session/cancel", "params": {"sessionId": "mine"}})
    await runtime.ask(5, "session/set_mode", {})  # so the cancel before it was read
    assert session.turn is not None and session.turn.client == "pc" and session.queue

    await lease.frame("pc", {"method": "session/cancel", "params": {}})
    await async_wait_until(lambda: session.turn is not None and session.turn.client != "pc")
    assert lease.answers(3)[0]["result"]["stopReason"] == "cancelled"
    await runtime.say({"method": "session/cancel", "params": {"sessionId": "mine"}})
    ended = await runtime.until(lambda m: m.get("id") == 4)
    assert ended["result"]["stopReason"] == "cancelled"


@pytest.mark.asyncio
async def test_a_runtime_that_ends_takes_its_waiting_turn_with_it(lease: _Lease) -> None:
    runtime = await lease.opened()
    session = lease.host.sessions["s-1"]
    await lease.frame("pc", {"id": 3, "method": "session/prompt", "params": {"prompt": "wait"}})
    await runtime.prompt(4, "report")
    await async_wait_until(lambda: session.queue)
    runtime.writer.close()
    await async_wait_until(lambda: not lease.host.local.clients)
    assert session.queue == [] and session.turn is not None and session.turn.client == "pc"


@pytest.mark.asyncio
async def test_an_agent_that_dies_under_its_turn_is_answered_and_starts_again(
    lease: _Lease,
) -> None:
    runtime = await lease.opened()
    await runtime.prompt(3, "die")
    failed = await runtime.until(lambda m: m.get("id") == 3)
    assert "stopped before it answered" in failed["error"]["message"]
    await runtime.prompt(4, "report")
    done = await runtime.until(lambda m: m.get("id") == 4)
    assert done["result"]["stopReason"] == "end_turn"


@pytest.mark.asyncio
async def test_a_harness_that_is_gone_is_said_to_the_runtime(lease: _Lease, tmp_path: Path) -> None:
    runtime = await lease.opened()
    await runtime.prompt(3, "die")
    await runtime.until(lambda m: m.get("id") == 3)
    lease.host.argv_for = lambda _h: [str(tmp_path / "no-such-harness")]
    await runtime.prompt(4, "report")
    refused = await runtime.until(lambda m: m.get("id") == 4)
    assert "not installed on this runner" in refused["error"]["message"]


@pytest.mark.asyncio
async def test_a_history_the_agent_damaged_neither_stops_the_host_nor_hides_the_rest(
    lease: _Lease, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The history is in the lease's folder, where the agent's own commands can write."""
    monkeypatch.setattr(session_host, "_RECORD_CAP", 4096)
    runtime = await lease.opened()
    await runtime.prompt(3, "report")
    await runtime.until(lambda m: m.get("id") == 3)
    seq = lease.host.seq
    path = lease.host.dir / session_host.HISTORY_FILE
    kept = path.read_bytes()
    path.write_bytes(b"\xff\n" + b"[" * 4000 + b"\n[]\n" + b"x" * 9000 + b"\n" + kept)
    assert lease.host._last_seq() == seq
    lease.sent.clear()
    hello = {"type": "hello", "client": "pc-2", "member": "ada", "since": 0}
    await lease.host._on_frame(json.dumps(hello))
    assert any("doing report" in json.dumps(f) for f in lease.sent)


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_read_now_keeps_every_other_chats_row(
    lease: _Lease, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows say which conversation each chat goes on with after a restart."""
    host = lease.host
    host._save_session("s-1", "acp-1")
    kept = (host.dir / session_host.SESSIONS_FILE).read_bytes()

    def denied(*_args: Any, **_kwargs: Any) -> str:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as broken:
        broken.setattr(Path, "read_text", denied)
        assert host._saved_sessions() == {}
        host._save_session("s-2", "acp-2")
    assert (host.dir / session_host.SESSIONS_FILE).read_bytes() == kept
    host._save_session("s-2", "acp-2")
    assert host._saved_sessions() == {"s-1": "acp-1", "s-2": "acp-2"}


@pytest.mark.asyncio
async def test_the_gateways_own_start_command_attaches_to_the_conversation(
    lease: _Lease, tmp_path: Path
) -> None:
    """The bridge the lease's gateway starts in place of a harness, as a real process."""
    from kiro_crew.acp.remote_engine import remote_engine_argv
    from kiro_crew.connected_servers import hosted_sessions

    mcp = lease.host.mcp
    hosted = hosted_sessions.HostedSession("dashboard:k", "s-1", mcp.address, mcp.token)
    runtime = SimpleNamespace()
    hosted_sessions.attach_hosted_engine(runtime, hosted)
    argv = await remote_engine_argv(runtime, ["never-run"], tmp_path)  # type: ignore[arg-type]
    assert "never-run" not in argv and mcp.token not in " ".join(argv)
    # Started again in the same private folder, it writes no second key.
    assert await remote_engine_argv(runtime, [], tmp_path) == argv  # type: ignore[arg-type]
    bridge = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, cwd=tmp_path
    )
    assert bridge.stdout is not None and bridge.stdin is not None
    made = _Runtime(bridge.stdout, bridge.stdin)  # type: ignore[arg-type]
    assert (await made.ask(1, "initialize"))["result"]["protocolVersion"] == 1
    await made.ask(2, "session/load", {"sessionId": "mine"})
    await made.prompt(3, "report")
    assert (await made.until(lambda m: m.get("id") == 3))["result"]["stopReason"] == "end_turn"
    bridge.stdin.close()
    await await_until(asyncio.ensure_future(bridge.wait()), what="the bridge to end")

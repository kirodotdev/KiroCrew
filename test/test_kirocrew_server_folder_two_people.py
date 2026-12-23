"""Two people taking turns in one shared folder chat: each copy gets its own turns only.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Shared folders". The server, the
runner's session host and each computer's relay are the real ones; the harness is a
stand-in that, like Claude Code, says the whole conversation again when it loads it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
import pytest_asyncio
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew.connected_servers import runner_session
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.runner_session import PreparedRunnerSession, RunnerSessionRelay
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost
from kiro_crew.testing.wait import async_wait_until

_HARNESS = r"""
import json, os, sys, time

saved, go = sys.argv[1], sys.argv[2]

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

def update(kind, **fields):
    send({"method": "session/update", "params": {"sessionId": "acp-1",
          "update": {"sessionUpdate": kind, **fields}}})

def say(text):
    update("agent_message_chunk", content={"type": "text", "text": text})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "acp-1", "modes": {}}})
        update("available_commands_update", availableCommands=[])
    elif method == "session/load":
        if os.path.exists(saved):
            for reply in open(saved, encoding="utf-8").read().split():
                say(reply)
        send({"id": msg["id"], "result": {"modes": {}}})
    elif method == "session/prompt":
        text = msg["params"]["prompt"][0]["text"]
        reply = "re:" + text
        if text.startswith("slow"):
            say("wait:")
            while not os.path.exists(go):
                time.sleep(0.01)
        say(reply)
        with open(saved, "a", encoding="utf-8") as f:
            f.write(reply + "\n")
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        if text == "background":
            say("later")
"""


class _Computer:
    """One person's gateway, from the pipe its runtime reads to the server."""

    def __init__(self, prepared: PreparedRunnerSession) -> None:
        self.relay = RunnerSessionRelay(prepared, "claude")
        self.reader = asyncio.StreamReader()
        #: What the runtime was sent, in order.
        self.lines: list[dict[str, Any]] = []
        self._id = 0
        self._carried = asyncio.ensure_future(
            self.relay._carry(self.reader, self)  # type: ignore[arg-type]
        )

    def write(self, data: bytes) -> None:
        self.lines.extend(json.loads(line) for line in data.splitlines())

    async def drain(self) -> None:
        return None

    def ask(self, method: str, **params: Any) -> int:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        self.reader.feed_data(json.dumps(msg).encode() + b"\n")
        return self._id

    async def answer(self, request: int) -> dict[str, Any]:
        def found() -> list[dict[str, Any]]:
            return [m for m in self.lines if m.get("id") == request and "method" not in m]

        return (await async_wait_until(found, describe=lambda: self.lines))[0]

    async def open(self) -> None:
        await self.answer(self.ask("initialize"))
        opened = await self.answer(self.ask("session/new"))
        assert opened["result"]["sessionId"] == "acp-1"

    def prompt(self, text: str) -> int:
        return self.ask("session/prompt", prompt=[{"type": "text", "text": text}])

    async def say(self, text: str) -> None:
        done = await self.answer(self.prompt(text))
        assert done["result"] == {"stopReason": "end_turn"}

    def updates(self, kind: str) -> list[dict[str, Any]]:
        found = [m["params"]["update"] for m in self.lines if m.get("method") == "session/update"]
        return [u for u in found if u["sessionUpdate"] == kind]

    def heard(self) -> list[str]:
        return [u["content"]["text"] for u in self.updates("agent_message_chunk")]

    async def close(self) -> None:
        self._carried.cancel()
        await asyncio.gather(self._carried, return_exceptions=True)


class _Chat:
    """A folder Ada shared with Bea, on its runner, and one chat in it."""

    def __init__(self, w: World, lease: str, key: str, host: SessionHost, go: Path) -> None:
        self.w, self.lease, self.key, self.host, self.go = w, lease, key, host, go
        self.computers: list[_Computer] = []

    def computer(self, who: str) -> _Computer:
        url = str(self.w.client.make_url("/")).rstrip("/")
        prepared = PreparedRunnerSession(
            server_id=who,
            server_name="Corp",
            url=url,
            lease_id=self.lease,
            session_key="dashboard:" + who,
            pool_name="Build",
            wire_key=self.key,
            join=True,
        )
        made = _Computer(prepared)
        self.computers.append(made)
        return made

    async def drop_legs(self, who: _Computer) -> None:
        """Cut ``who``'s connection, as a network that went away does, and see it back."""
        channel, name = self.w.leases.sessions, who.relay.name
        before = {c for c, n in self.host.readers.names.items() if n.endswith(name)}
        for client_id, client in list(channel._leases[self.lease].clients.items()):
            if client_id in before:
                await client.ws.close()
        await async_wait_until(
            lambda: any(
                n.endswith(name) and c not in before for c, n in self.host.readers.names.items()
            ),
        )


@pytest_asyncio.fixture
async def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Chat]:
    script, go = tmp_path / "harness.py", tmp_path / "go"
    script.write_text(_HARNESS, encoding="utf-8")
    work = tmp_path / "lease"
    work.mkdir()
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        enroll = await enroll_token(w, pool["id"])
        runner = await w.enroll(enroll["secret"], "linux-1", LINUX)
        bea = Browser(w.client)
        await bea.dev_login("bea@corp.example", "Bea")
        shares = [{"type": "email", "id": "bea@corp.example"}]
        asked = {"name": "Site", "pool_id": pool["id"], "shares": shares}
        _s, body, _ = await w.ada.post("/api/v1/folders", asked)
        folder = body["folder"]
        leases = (await w.poll(runner["runner_token"]))["work"]
        results = [{"id": i["id"], "ok": True} for i in leases]
        await w.runner_call("/runner/v1/report", runner["runner_token"], {"results": results})
        _s, body, _ = await w.ada.post(f"/api/v1/folders/{folder['id']}/sessions", {})
        key = body["session"]["id"]
        tokens = {}
        for who, browser in (("ada", w.ada), ("bea", bea)):
            # Their own sign-ins, so the harness starts again for each other's turn.
            await browser.request(
                "PUT",
                "/api/v1/me/harness-sign-ins/claude",
                json_body={"env": {"ANTHROPIC_API_KEY": "key-" + who}},
            )
            _s, body, _ = await browser.post("/api/v1/me/tokens", {"name": "pc"})
            tokens[who] = str(body["secret"])

        async def token(server_id: str) -> str:
            return tokens[server_id]

        monkeypatch.setattr(runner_session, "_token", token)
        monkeypatch.setattr(runner_session, "_proxy", lambda _url: None)
        monkeypatch.setattr(runner_session, "REDIAL_MIN", 0.01)
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=folder["lease_id"])))
        host = SessionHost(
            folder["lease_id"],
            LeaseShell(folder["lease_id"], work),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [
                sys.executable,
                "-I",
                str(script),
                str(tmp_path / "said"),
                str(go),
            ],
        )
        async with aiohttp.ClientSession() as http:
            host.start(http)
            made = _Chat(w, folder["lease_id"], key, host, go)
            try:
                await async_wait_until(lambda: host.ws is not None)
                yield made
            finally:
                for computer in made.computers:
                    await computer.close()
                await host.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("gateway", ["this one", "an older one"])
async def test_each_person_hears_only_the_replies_to_their_own_messages(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, gateway: str
) -> None:
    if gateway == "an older one":
        monkeypatch.setattr(RunnerSessionRelay, "_named", lambda _self, frame: frame)
    ada = chat.computer("ada")
    await ada.open()
    await ada.say("one")
    bea = chat.computer("bea")
    await bea.open()
    await bea.say("two")
    await ada.say("three")
    await bea.say("four")
    # Another's reply would open a turn that never ends here, and one said again as the
    # harness loads the conversation would be read as part of the next reply.
    assert ada.heard() == ["re:one", "re:three"]
    assert bea.heard() == ["re:two", "re:four"]
    # What the agent can do is everyone's to know, also for who joined later.
    assert bea.updates("available_commands_update")


@pytest.mark.asyncio
async def test_a_chat_opened_again_is_not_told_its_old_replies(chat: _Chat) -> None:
    first = chat.computer("bea")
    await first.open()
    await first.say("one")
    await first.close()
    again = chat.computer("bea")
    await again.open()
    await again.say("two")
    assert again.heard() == ["re:two"]


@pytest.mark.asyncio
async def test_a_message_sent_during_the_others_turn_runs_after_it(chat: _Chat) -> None:
    ada, bea = chat.computer("ada"), chat.computer("bea")
    await ada.open()
    await bea.open()
    first = ada.prompt("slow")
    await async_wait_until(ada.heard)
    second = bea.prompt("two")
    await async_wait_until(lambda: chat.host.sessions[chat.key].queue)
    chat.go.touch()
    await ada.answer(first)
    await bea.answer(second)
    assert ada.heard() == ["wait:", "re:slow"]
    assert bea.heard() == ["re:two"]


@pytest.mark.asyncio
async def test_a_runner_that_restarted_still_tells_the_two_apart(chat: _Chat) -> None:
    ada, bea = chat.computer("ada"), chat.computer("bea")
    await ada.open()
    await bea.open()
    await ada.say("one")
    # What a restarted host starts from: nobody has spoken to it yet.
    await chat.host._kill(chat.host.sessions[chat.key])
    chat.host.sessions.clear()
    await ada.say("two")
    await bea.say("three")
    assert ada.heard() == ["re:one", "re:two"]
    assert bea.heard() == ["re:three"]


@pytest.mark.asyncio
async def test_what_the_agent_says_after_a_turn_goes_to_who_asked(chat: _Chat) -> None:
    ada, bea = chat.computer("ada"), chat.computer("bea")
    await ada.open()
    await bea.open()
    await ada.say("background")
    await async_wait_until(lambda: "later" in ada.heard())
    await bea.say("two")
    assert ada.heard() == ["re:background", "later"]
    assert bea.heard() == ["re:two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["after", "while away", "with the runner cut off"])
async def test_a_connection_lost_in_a_turn_still_gets_all_of_it(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    ada, bea = chat.computer("ada"), chat.computer("bea")
    await ada.open()
    await bea.open()
    asked = ada.prompt("slow")
    await async_wait_until(ada.heard)
    if ends == "while away":
        # Ada's computer comes back only once the turn is over.
        over = asyncio.Event()
        host, token = chat.host, runner_session._token

        async def ready() -> str:
            await over.wait()
            return await token("ada")

        monkeypatch.setattr(runner_session, "_token", lambda _server: ready())
        dropping = asyncio.ensure_future(chat.drop_legs(ada))
        await async_wait_until(
            lambda: not any(
                n.endswith(ada.relay.name) and c in host.clients
                for c, n in host.readers.names.items()
            )
        )
        chat.go.touch()
        await async_wait_until(lambda: host.sessions[chat.key].turn is None)
        over.set()
        await dropping
    elif ends == "with the runner cut off":
        old = chat.host.ws
        assert old is not None
        await old.close()
        chat.go.touch()
    else:
        await chat.drop_legs(ada)
        chat.go.touch()
    assert (await ada.answer(asked))["result"] == {"stopReason": "end_turn"}
    assert ada.heard() == ["wait:", "re:slow"]
    assert bea.heard() == []


@pytest.mark.asyncio
async def test_a_reply_to_a_message_that_was_refused_opens_no_turn_later(chat: _Chat) -> None:
    bea = chat.computer("bea")
    await bea.open()
    asked = bea.prompt("slow")
    await async_wait_until(bea.heard)
    # Unshared while her turn runs, she is told so at once; then shared again.
    folder = chat.w.ctx.store.all_folders()[0].id
    path = f"/api/v1/folders/{folder}/shares"
    await chat.w.ada.request("PUT", path, json_body={"shares": []})
    assert (await bea.answer(asked))["error"]["message"] == contract.NOT_SHARED_MESSAGE
    shares = [{"type": "email", "id": "bea@corp.example"}]
    await chat.w.ada.request("PUT", path, json_body={"shares": shares})
    chat.go.touch()
    await async_wait_until(lambda: chat.host.sessions[chat.key].turn is None)
    await async_wait_until(lambda: chat.host.clients)
    await bea.say("two")
    assert bea.heard() == ["wait:", "re:two"]

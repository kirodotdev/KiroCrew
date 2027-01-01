"""End to end over real HTTP: two fake Bots and one person in one channel.

Starts the server as its own process (``python -m kirocrew_channel_bot_messaging``) on
a loopback port the OS picks and talks MCP Streamable HTTP to it, as Kiro Crew's channel
host does. Each fake Bot holds an action key (its model tools) and an events key
(the Events extension's ``events/poll`` and ``events/stream``); the person acts
through the UI key.

One server serves the whole module, in its own ``xdist_group``: each case names a
channel of its own, and a fake Bot starts its cursor after what came before.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from kirocrew_channel_bot_messaging.store import Store

pytestmark = pytest.mark.xdist_group("bot_messaging_server")

#: The ``src`` folder holding ``kirocrew_channel_bot_messaging``.
PKG = Path(__file__).resolve().parents[2] / "src"
#: ``nova`` is told it may post by no case but the one that checks that gate.
#: ``quill`` is the Bot the posture gate is asked about. ``lyra`` and ``vega``
#: are each a Bot's own chat with its scoped facade.
BOTS = ("momo", "rusty", "nova", "quill", "lyra", "vega")
KEYS = {
    "action": {f"act-{b}": b for b in BOTS},
    "events": {f"ev-{b}": b for b in BOTS},
    "ui": {"ui-key": "crew-api"},
}
#: A stand-in for ``python -m kiro_crew.channel_host posture --serve``: it allows
#: every conversation but those starting ``closed-``.
POSTURE_GATE = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    req = json.loads(line)\n"
    "    if 'args' in req:\n"
    "        # The text scrub (scrub_gate.py), standing in: SECRET is the credential.\n"
    "        args = json.loads(json.dumps(req['args']).replace('SECRET', '[redacted]'))\n"
    "        print(json.dumps({'ok': True, 'args': args}), flush=True)\n"
    "        continue\n"
    "    conv = req['ids'].get('allowed_channel_ids', '')\n"
    "    print(json.dumps({'ok': not conv.startswith('closed-')}), flush=True)\n"
)
BOT_TOOLS = {
    "list_conversations",
    "read_history",
    "send_message",
    "update_message",
    "add_reaction",
    "remove_reaction",
}
HARNESS_TOOLS = {"set_posting"}
TYPED_EVENTS = ("message.posted", "reaction.added", "member.changed")
MODERN = "2026-07-28"
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientCapabilities": {
        "extensions": {"io.modelcontextprotocol/events": {}}
    },
    "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "1"},
}


class ToolFailed(Exception):
    pass


class Mcp:
    """A minimal MCP client: initialize, then tools/list and tools/call."""

    def __init__(self, url: str, key: str):
        self.url = url
        self.headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self.http = httpx.Client(timeout=FALLBACK_TIMEOUT_SECS)
        self.n = 0
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "e2e", "version": "1"},
            },
        )
        self.headers["MCP-Protocol-Version"] = "2025-06-18"
        self.http.post(
            self.url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=self.headers,
        )

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        body = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}
        r = self.http.post(self.url, json=body, headers=self.headers)
        r.raise_for_status()
        if "mcp-session-id" in r.headers:
            self.headers["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        if r.headers.get("content-type", "").startswith("application/json"):
            return dict(r.json())
        for line in r.text.splitlines():
            if line.startswith("data:"):
                msg = json.loads(line[5:])
                if msg.get("id") == self.n:
                    return dict(msg)
        raise AssertionError(f"no answer to {method}: {r.text[:200]}")

    def modern_headers(self, method: str, params: dict[str, Any]) -> dict[str, str]:
        """A ``MODERN`` request's headers: no session, the routing headers set."""
        keep = ("Authorization", "Accept", "Content-Type")
        headers = {k: v for k, v in self.headers.items() if k in keep}
        headers.update({"MCP-Protocol-Version": MODERN, "Mcp-Method": method})
        if "name" in params:
            headers["Mcp-Name"] = str(params["name"])
        return headers

    def modern(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """One ``MODERN`` request (the Events extension's era); the JSON-RPC answer."""
        self.n += 1
        body = {
            "jsonrpc": "2.0",
            "id": self.n,
            "method": method,
            "params": {**params, "_meta": ENVELOPE},
        }
        r = self.http.post(self.url, json=body, headers=self.modern_headers(method, params))
        return dict(r.json())

    def wait_event(self, name: str, cursor: str, timeout_s: float) -> bool:
        """Whether an ``events/stream`` from *cursor* pushes an event within *timeout_s*."""
        self.n += 1
        params = {"name": name, "cursor": cursor, "heartbeatMs": 60_000}
        body = {
            "jsonrpc": "2.0",
            "id": self.n,
            "method": "events/stream",
            "params": {**params, "_meta": ENVELOPE},
        }
        end = time.monotonic() + timeout_s
        headers = self.modern_headers("events/stream", params)
        try:
            with self.http.stream(
                "POST", self.url, json=body, headers=headers, timeout=timeout_s
            ) as r:
                for line in r.iter_lines():
                    if '"notifications/events/event"' in line:
                        return True
                    if time.monotonic() > end:
                        return False
        except httpx.ReadTimeout:
            return False
        return False

    def tool_list(self) -> list[dict[str, Any]]:
        return list(self.request("tools/list", {})["result"]["tools"])

    def tools(self) -> set[str]:
        return {t["name"] for t in self.tool_list()}

    def invoke(self, tool: str, /, **args: Any) -> dict[str, Any]:
        r = self.request("tools/call", {"name": tool, "arguments": args})
        res = r.get("result") or {}
        text = (res.get("content") or [{}])[0].get("text", "")
        if "error" in r or res.get("isError"):
            raise ToolFailed(text or str(r.get("error")))
        return dict(res.get("structuredContent") or json.loads(text))


class FakeBot:
    """A Bot as the channel host runs it: model tools, plus an events client keeping a
    cursor per subscription. ``"*"`` subscribes to every typed name."""

    def __init__(self, url: str, name: str, poll_name: str = "*"):
        self.name = name
        self.tools = Mcp(url, f"act-{name}")
        self.events = Mcp(url, f"ev-{name}")
        # The host says the policy lets this bot post, as it does at each start.
        self.events.invoke("set_posting", allowed=True)
        self.cursors = {n: "0" for n in (TYPED_EVENTS if poll_name == "*" else (poll_name,))}
        # The server is shared: start after every event an earlier case left.
        while self.poll(0):
            pass

    def _drain(self) -> list[dict[str, Any]]:
        got: list[dict[str, Any]] = []
        for name, cursor in self.cursors.items():
            more = True
            while more:
                out = self.events.modern("events/poll", {"name": name, "cursor": cursor})
                result = out["result"]
                got += result["events"]
                cursor = self.cursors[name] = result["cursor"]
                more = result["hasMore"]
        # In the order they happened, across the subscriptions.
        return sorted(got, key=lambda e: int(e["eventId"].rsplit(":", 1)[1]))

    def poll(self, timeout_ms: int = 2_000) -> list[dict[str, Any]]:
        """What waits now; with *timeout_ms*, what comes within it, read as it is pushed."""
        got = self._drain()
        if got or timeout_ms <= 0:
            return got
        # The earliest cursor, so nothing posted after the drain is missed.
        first = min(self.cursors.values(), key=int)
        self.events.wait_event("message.received", first, timeout_ms / 1000)
        return self._drain()

    def poll_until(self, pred: Any, timeout_s: float = 10) -> list[dict[str, Any]]:
        got: list[dict[str, Any]] = []
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            got += self.poll(500)
            if pred(got):
                return got
        raise AssertionError(f"{self.name} never saw it; got {got}")


#: The line uvicorn logs once the server listens. For ``CHANNEL_PORT=0`` it names
#: the port the OS chose as it bound. uvicorn colours the address when its stdout
#: is a terminal, and on Windows the null device reports as one.
LISTENING = re.compile(rb"running on (?:\x1b\[[0-9;]*m)?http://127\.0\.0\.1:(\d+)")
#: Numbers each start's log file.
_STARTS = itertools.count()


def _start(state: Path) -> tuple[subprocess.Popen[bytes], str]:
    """The server on a port the OS picks as it binds (``CHANNEL_PORT=0``), read back
    from its log: no port number is free between a pick and the bind, so no other
    process can take it first."""
    gate = state / "posture_gate.py"
    gate.write_text(POSTURE_GATE, encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(PKG),
        "CHANNEL_PORT": "0",
        "CHANNEL_ACCOUNT": "test",
        "CHANNEL_STATE_DIR": str(state),
        "CHANNEL_ACTION_KEYS": json.dumps(KEYS["action"]),
        "CHANNEL_EVENT_KEYS": json.dumps(KEYS["events"]),
        "CHANNEL_UI_KEYS": json.dumps(KEYS["ui"]),
        "CHANNEL_POSTURE_GATE": json.dumps({"argv": [sys.executable, str(gate)], "env": {}}),
    }
    # Its log goes to a file, not a pipe nobody reads: every request logs a line,
    # and a full pipe (4 KiB on Windows) would stop the server mid-test. One file
    # per start: a second server on the same store must not truncate the first's.
    log = state / f"server-{next(_STARTS)}.log"
    # The test terminates it: spawned with no signal ignored, as under nohup.
    with unblocked_signals(), open(log, "wb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-m", "kirocrew_channel_bot_messaging"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=err,
        )

    def still_running() -> None:
        if proc.poll() is not None:
            raise AssertionError(log.read_text(encoding="utf-8", errors="replace") or "exited")

    def bound_port() -> int:
        found = LISTENING.search(log.read_bytes())
        if found:
            return int(found[1])
        still_running()
        return 0

    def answering(url: str) -> Mcp:
        still_running()
        return Mcp(url, "ui-key")

    try:
        port = wait_until(bound_port, describe=lambda: "server did not start")
        url = f"http://127.0.0.1:{port}/mcp"
        # Waits on the server answering, not on a fixed time.
        wait_until(
            lambda: answering(url),
            ignoring=(httpx.HTTPError,),
            describe=lambda: "server did not answer",
        )
    except BaseException:
        proc.kill()
        raise
    return proc, url


def _stop(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(10)


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Path]]:
    state = tmp_path_factory.mktemp("bot_messaging")
    proc, url = _start(state)
    try:
        yield url, state
    finally:
        _stop(proc)


def test_the_server_binds_a_port_the_os_picks_and_names_it(server: tuple[str, Path]) -> None:
    url, _ = server
    assert ":0/" not in url
    assert "post_as_person" in Mcp(url, "ui-key").tools()


def test_the_port_is_read_from_a_coloured_listening_line() -> None:
    line = b"\x1b[32mINFO\x1b[0m:     Uvicorn running on \x1b[1mhttp://127.0.0.1:38977\x1b[0m (Press CTRL+C to quit)"
    found = LISTENING.search(line)
    assert found is not None and found[1] == b"38977"


def _channel(url: str, conversation: str) -> Mcp:
    ui = Mcp(url, "ui-key")
    ui.invoke("create_channel", conversation=conversation, title="Team")
    for member, kind in (("momo", "bot"), ("rusty", "bot"), ("zezhen", "person")):
        ui.invoke("add_member", conversation=conversation, member=member, kind=kind)
    return ui


def _ids(bot: Mcp) -> list[str]:
    return [c["id"] for c in bot.invoke("list_conversations")["conversations"]]


def _named(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e for e in events if e["name"] == name]


def test_each_key_lists_only_its_own_tools(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "keys"
    assert Mcp(url, "act-momo").tools() == BOT_TOOLS
    assert Mcp(url, "ev-momo").tools() == HARNESS_TOOLS
    assert "post_as_person" in Mcp(url, "ui-key").tools()
    assert Mcp(url, "nobody").tools() == set()
    # Events are the Events extension's, never a tool.
    with pytest.raises(ToolFailed, match="no tool 'events_poll'"):
        Mcp(url, "ev-momo").invoke("events_poll")
    with pytest.raises(ToolFailed, match="does not take thread_id"):
        Mcp(url, "act-momo").invoke("send_message", conversation=C, text="x", thread_id="1")


def test_two_bots_and_a_person_talk_and_a_removed_bot_cannot_send(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    C = "talk"
    ui = _channel(url, C)
    momo, rusty = FakeBot(url, "momo"), FakeBot(url, "rusty")
    rows = momo.tools.invoke("list_conversations")["conversations"]
    assert {"id": C, "title": "Team", "member_count": 3, "home_of": ""} in rows
    # Drain the join events.
    momo.poll(0)
    rusty.poll(0)

    # The person speaks; both bots hear it.
    asked = ui.invoke("post_as_person", person="zezhen", conversation=C, text="who is here?")
    for bot in (momo, rusty):
        [ev] = _named(bot.poll_until(lambda g: _named(g, "message.posted")), "message.posted")
        assert ev["data"]["user_id"] == "zezhen" and ev["data"]["sender_kind"] == "person"
        assert ev["data"]["message_id"] == asked["message_id"]
        assert ev["data"]["text"] == "who is here?"

    # momo answers and reacts; rusty hears both, momo hears neither of its own.
    reply = momo.tools.invoke("send_message", conversation=C, text="momo here")
    momo.tools.invoke(
        "add_reaction", conversation=C, message_id=asked["message_id"], emoji=":eyes:"
    )
    got = rusty.poll_until(lambda g: _named(g, "message.posted") and _named(g, "reaction.added"))
    assert _named(got, "message.posted")[0]["data"]["user_id"] == "momo"
    assert _named(got, "message.posted")[0]["data"]["sender_kind"] == "bot"
    assert _named(got, "reaction.added")[0]["data"]["emoji"] == "eyes"
    assert momo.poll(300) == []

    # rusty answers momo; the person reacts to rusty; momo hears both.
    answer = rusty.tools.invoke("send_message", conversation=C, text="rusty too")
    ui.invoke(
        "react_as_person",
        person="zezhen",
        conversation=C,
        message_id=answer["message_id"],
        emoji="tada",
    )
    got = momo.poll_until(lambda g: _named(g, "message.posted") and _named(g, "reaction.added"))
    assert _named(got, "message.posted")[0]["data"]["message_id"] == answer["message_id"]
    assert _named(got, "reaction.added")[0]["data"]["user_id"] == "zezhen"

    # Everyone's view of the channel agrees.
    history = rusty.tools.invoke("read_history", conversation=C)["messages"]
    # before pages back: only what is older than that message, newest first.
    newest = int(history[0]["message_id"])
    older = rusty.tools.invoke("read_history", conversation=C, before=newest)["messages"]
    assert older == history[1:]
    assert [(m["user"], m["text"]) for m in history] == [
        ("rusty", "rusty too"),
        ("momo", "momo here"),
        ("zezhen", "who is here?"),
    ]
    assert history[0]["reactions"] == [{"name": "tada", "users": ["zezhen"], "count": 1}]
    momo.tools.invoke(
        "update_message", conversation=C, message_id=reply["message_id"], text="momo!"
    )
    with pytest.raises(ToolFailed, match="only your own"):
        rusty.tools.invoke(
            "update_message", conversation=C, message_id=reply["message_id"], text="x"
        )

    # The owner removes rusty: rusty is told, then every tool refuses it.
    ui.invoke("remove_member", conversation=C, member="rusty")
    got = rusty.poll_until(lambda g: _named(g, "member.changed"))
    assert _named(got, "member.changed")[0]["data"]["change"] == "removed"
    with pytest.raises(ToolFailed, match=f"rusty is not a member of {C}"):
        rusty.tools.invoke("send_message", conversation=C, text="still here?")
    with pytest.raises(ToolFailed, match="not a member"):
        rusty.tools.invoke("read_history", conversation=C)
    with pytest.raises(ToolFailed, match="not a member"):
        rusty.tools.invoke(
            "add_reaction", conversation=C, message_id=asked["message_id"], emoji="eyes"
        )
    assert C not in _ids(rusty.tools)

    # Nothing it tried was written, and it does not hear the channel now.
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="bye rusty")
    momo.poll_until(lambda g: any(e["data"].get("text") == "bye rusty" for e in g))
    assert _named(rusty.poll(300), "message.posted") == []
    status = ui.invoke("channel_status", conversation=C)
    assert [m["id"] for m in status["members"]] == ["momo", "zezhen"]
    assert "still here?" not in [m["text"] for m in status["messages"]]
    assert status["cursors"]["momo"] > 0


def test_a_long_poll_wakes_when_a_message_lands(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "long-poll"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo")
    momo.poll(0)
    out: list[list[dict[str, Any]]] = []
    # A 60 s poll: it returning within the join below means the message ended it,
    # not its timeout, whether the post lands before or during the wait.
    t = threading.Thread(target=lambda: out.append(momo.poll(60_000)))
    t.start()
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="ping")
    t.join(30)
    assert not t.is_alive()
    assert out and out[0][0]["data"]["text"] == "ping"


def test_the_shims_legacy_poll_gets_every_kind_under_one_name(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "legacy"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo", poll_name="message.received")
    momo.poll(0)
    msg = ui.invoke("post_as_person", person="zezhen", conversation=C, text="hi")
    ui.invoke(
        "react_as_person",
        person="zezhen",
        conversation=C,
        message_id=msg["message_id"],
        emoji="eyes",
    )
    got = momo.poll_until(lambda g: len(g) >= 2)
    assert {e["name"] for e in got} == {"message.received"}
    assert [e["data"]["kind"] for e in got] == ["message", "reaction"]


def test_a_bot_posts_only_once_the_host_says_so(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "gated"
    _channel(url, C)
    Mcp(url, "ui-key").invoke("add_member", conversation=C, member="nova", kind="bot")
    nova = Mcp(url, "act-nova")
    with pytest.raises(ToolFailed, match="policy does not let this bot"):
        nova.invoke("send_message", conversation=C, text="early")
    events = Mcp(url, "ev-nova")
    events.invoke("set_posting", allowed=True)
    assert nova.invoke("send_message", conversation=C, text="now")["message_id"]
    events.invoke("set_posting", allowed=False)
    with pytest.raises(ToolFailed, match="policy does not let this bot"):
        nova.invoke("list_conversations")
    with pytest.raises(ToolFailed, match="no tool 'set_posting'"):
        nova.invoke("set_posting", allowed=True)


def test_a_second_process_on_the_same_store_sees_and_writes_the_same_chat(
    server: tuple[str, Path],
) -> None:
    url, state = server
    C = "two-procs"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo")
    momo.poll(0)
    proc, url2 = _start(state)
    try:
        # A message written through the second process reaches a poll on the first.
        Mcp(url2, "ui-key").invoke(
            "post_as_person", person="zezhen", conversation=C, text="from two"
        )
        got = momo.poll_until(lambda g: _named(g, "message.posted"))
        assert got[0]["data"]["text"] == "from two"
        # A removal written through the first is enforced by the second.
        ui.invoke("remove_member", conversation=C, member="rusty")
        Mcp(url2, "ev-rusty").invoke("set_posting", allowed=True)
        with pytest.raises(ToolFailed, match="not a member"):
            Mcp(url2, "act-rusty").invoke("send_message", conversation=C, text="x")
    finally:
        _stop(proc)


def test_the_ui_tools_list_channels_unread_listen_modes_and_a_timeline(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    C = "ui-tools"
    ui = _channel(url, C)
    momo, rusty = FakeBot(url, "momo"), FakeBot(url, "rusty")
    momo.poll(0)
    rusty.poll(0)
    ui.invoke("set_listen_mode", conversation=C, bot="rusty", mode="mentions")
    with pytest.raises(ToolFailed, match="mode must be"):
        ui.invoke("set_listen_mode", conversation=C, bot="rusty", mode="loud")
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="hi all")
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="@rusty look")
    got = momo.poll_until(lambda g: len(_named(g, "message.posted")) == 2)
    assert [e["data"]["is_mention"] for e in _named(got, "message.posted")] == ["false", "false"]
    heard = _named(rusty.poll_until(lambda g: _named(g, "message.posted")), "message.posted")
    assert [(e["data"]["text"], e["data"]["is_mention"]) for e in heard] == [
        ("@rusty look", "true")
    ]

    momo.tools.invoke("send_message", conversation=C, text="from momo")

    def row() -> dict[str, Any]:
        [r] = [c for c in ui.invoke("list_channels", person="zezhen")["channels"] if c["id"] == C]
        return dict(r)

    assert row()["unread"] == 1 and row()["listen"] == {"momo": "all", "rusty": "mentions"}
    # Read up to the first message only: the newer one stays unread.
    first = ui.invoke("list_messages", conversation=C)["messages"]
    seen = [r for r in first if not r["system"]][0]["message_id"]
    ui.invoke("mark_read", person="zezhen", conversation=C, through=int(seen))
    assert row()["unread"] >= 1
    ui.invoke("mark_read", person="zezhen", conversation=C)
    assert row()["unread"] == 0

    rows = ui.invoke("list_messages", conversation=C)["messages"]
    assert [r["event"] for r in rows if r["system"]][:4] == ["channel.created"] + [
        "member.added"
    ] * 3
    assert rows[-1]["text"] == "from momo" and rows[-1]["system"] is False


def test_a_timeline_read_for_a_person_says_which_messages_that_person_has_not_read(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    C = "unread-rows"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo")
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="hi")
    momo.tools.invoke("send_message", conversation=C, text="one")
    momo.tools.invoke("send_message", conversation=C, text="two")

    def marks(**args: Any) -> list[tuple[str, bool]]:
        rows = ui.invoke("list_messages", conversation=C, person="zezhen", **args)["messages"]
        # A membership row is never unread: it says nothing.
        assert all("unread" not in r for r in rows if r["system"])
        return [(r["text"], r["unread"]) for r in rows if not r["system"]]

    def count() -> int:
        [r] = [c for c in ui.invoke("list_channels", person="zezhen")["channels"] if c["id"] == C]
        return int(r["unread"])

    # Nothing read yet: every message but the person's own is unread.
    assert marks() == [("hi", False), ("one", True), ("two", True)] and count() == 2
    # Read for no person: the rows say nothing about unread.
    plain = ui.invoke("list_messages", conversation=C)["messages"]
    assert all("unread" not in r for r in plain)
    one, two = (r["message_id"] for r in plain if r["text"] in ("one", "two"))
    ui.invoke("mark_read", person="zezhen", conversation=C, through=int(one))
    # The rows and the channel list's count agree when nothing lands between them.
    assert marks() == [("hi", False), ("one", False), ("two", True)] and count() == 1
    # A page above a row carries it too.
    assert marks(before=int(two)) == [("hi", False), ("one", False)]
    ui.invoke("mark_read", person="zezhen", conversation=C)
    assert marks() == [("hi", False), ("one", False), ("two", False)] and count() == 0


def test_adding_a_member_twice_succeeds_and_writes_once(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "add-twice"
    ui = _channel(url, C)
    # A second tab adding the same Bot finds it in: no error, no second row.
    assert ui.invoke("add_member", conversation=C, member="momo", kind="bot") == {"ok": True}
    with pytest.raises(ToolFailed, match="already a member"):
        ui.invoke("add_member", conversation=C, member="zezhen", kind="bot")
    rows = ui.invoke("list_messages", conversation=C)["messages"]
    assert [r["event"] for r in rows if r["system"]] == ["channel.created"] + ["member.added"] * 3


def test_the_posture_gate_keeps_a_bot_out_of_a_conversation_it_refuses(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    ui = Mcp(url, "ui-key")
    for conv in ("posture-open", "closed-room"):
        ui.invoke("create_channel", conversation=conv, title="Room")
        ui.invoke("add_member", conversation=conv, member="quill", kind="bot")
    quill = FakeBot(url, "quill")
    # A member of both, but the policy's posture allows only one.
    assert _ids(quill.tools) == ["posture-open"]
    assert quill.tools.invoke("send_message", conversation="posture-open", text="hi")["message_id"]
    with pytest.raises(ToolFailed, match="does not let this chat use closed-room"):
        quill.tools.invoke("send_message", conversation="closed-room", text="hi")
    with pytest.raises(ToolFailed, match="does not let this chat use closed-room"):
        quill.tools.invoke("read_history", conversation="closed-room")
    # Nothing was written there.
    status = ui.invoke("channel_status", conversation="closed-room")
    assert status["messages"] == []


def test_a_channel_is_made_with_its_roster_and_a_post_returns_its_message(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    ui = Mcp(url, "ui-key")
    roster = [{"member": "zezhen", "kind": "person"}, {"member": "momo", "kind": "bot"}]
    made = ui.invoke("create_channel", conversation="made-whole", members=roster)
    assert sorted(m["id"] for m in made["channel"]["members"]) == ["momo", "zezhen"]
    status = ui.invoke("channel_status", conversation="made-whole")
    assert sorted(m["id"] for m in status["members"]) == ["momo", "zezhen"]
    with pytest.raises(ToolFailed, match="exists"):
        ui.invoke("create_channel", conversation="made-whole", members=roster)
    posted = ui.invoke("post_as_person", person="zezhen", conversation="made-whole", text="hi")
    msg = posted["message"]
    assert (msg["message_id"], msg["user"], msg["text"]) == (posted["message_id"], "zezhen", "hi")
    assert isinstance(msg["ts"], float) and msg["system"] is False


def test_a_bot_reads_a_person_s_pasted_credential_scrubbed(server: tuple[str, Path]) -> None:
    # Stored as written, so the history a Bot reads goes through the gate's scrub,
    # as the delivered turn and the dashboard do.
    url, _ = server
    C = "pasted"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo")
    ui.invoke("post_as_person", person="zezhen", conversation=C, text="key SECRET-1")
    history = momo.tools.invoke("read_history", conversation=C)["messages"]
    assert [m["text"] for m in history] == ["key [redacted]-1"]


def test_a_message_past_the_limit_is_refused_not_cut(server: tuple[str, Path]) -> None:
    url, _ = server
    C = "too-long"
    ui = _channel(url, C)
    momo = FakeBot(url, "momo")
    long = "x" * 8_001
    with pytest.raises(ToolFailed, match="the most is 8000"):
        ui.invoke("post_as_person", person="zezhen", conversation=C, text=long)
    with pytest.raises(ToolFailed, match="the most is 8000"):
        momo.tools.invoke("send_message", conversation=C, text=long)
    sent = momo.tools.invoke("send_message", conversation=C, text="short")
    with pytest.raises(ToolFailed, match="the most is 8000"):
        momo.tools.invoke(
            "update_message", conversation=C, message_id=sent["message_id"], text=long
        )
    history = momo.tools.invoke("read_history", conversation=C)["messages"]
    assert [m["text"] for m in history] == ["short"]


def test_a_bots_home_channel_is_opened_once_and_its_bot_hears_it(server: tuple[str, Path]) -> None:
    url, _ = server
    ui = Mcp(url, "ui-key")
    people = [{"member": "zezhen", "name": ""}]
    opened = ui.invoke("open_home", bot="momo", people=people)
    assert opened["conversation"] == "home-momo"
    row = opened["channel"]
    assert row["home_of"] == "momo"
    assert {(m["id"], m["kind"]) for m in row["members"]} == {("momo", "bot"), ("zezhen", "person")}
    # Again, and a teammate the first time they reach it: one channel, one more person.
    ui.invoke("open_home", bot="momo", people=people)
    joined = ui.invoke("open_home", bot="momo", people=[{"member": "p-joe", "name": "Joe"}])
    assert joined["channel"]["names"] == {"p-joe": "Joe"}
    # A person joins themselves: the join names them, never the UI key's owner label.
    rows = ui.invoke("list_messages", conversation="home-momo")["messages"]
    [join] = [r for r in rows if r["system"] and r["member"] == "p-joe"]
    assert join["user"] == "p-joe"
    assert len(joined["channel"]["members"]) == 3
    with pytest.raises(ToolFailed, match="no channel home-rusty"):
        ui.invoke("open_home", bot="rusty", people=people, create=False)
    # Its one Bot is its Bot: no member is added the channel way, no listen mode.
    with pytest.raises(ToolFailed, match="home channel"):
        ui.invoke("add_member", conversation="home-momo", member="rusty", kind="bot")
    with pytest.raises(ToolFailed, match="home channel"):
        ui.invoke("set_listen_mode", conversation="home-momo", bot="momo", mode="mentions")
    with pytest.raises(ToolFailed, match="cannot start with"):
        ui.invoke("create_channel", conversation="home-x", title="")
    # A Bot that left (deleted, then made again under its slug) is put back by an
    # open, never by a join.
    ui.invoke("remove_member", conversation="home-momo", member="momo")
    with pytest.raises(ToolFailed, match="no Bot in home-momo"):
        ui.invoke("post_as_person", person="zezhen", conversation="home-momo", text="anyone?")
    ui.invoke("open_home", bot="momo", people=people, create=False)
    members = ui.invoke("list_channels")["channels"]
    home = next(c for c in members if c["id"] == "home-momo")
    assert "momo" not in [m["id"] for m in home["members"]]
    reopened = ui.invoke("open_home", bot="momo", people=people)["channel"]
    assert ("momo", "bot") in {(m["id"], m["kind"]) for m in reopened["members"]}

    momo = FakeBot(url, "momo")
    assert "home-momo" in _ids(momo.tools)
    momo.poll(0)
    asked = ui.invoke("post_as_person", person="p-joe", conversation="home-momo", text="hi")
    [ev] = _named(momo.poll_until(lambda g: _named(g, "message.posted")), "message.posted")
    assert ev["data"]["home_of"] == "momo" and ev["data"]["user_id"] == "p-joe"
    # The Bot answers in its home channel.
    reply = momo.tools.invoke("send_message", conversation="home-momo", text="hello")
    top = momo.tools.invoke("read_history", conversation="home-momo")["messages"]
    assert [m["message_id"] for m in top] == [reply["message_id"], asked["message_id"]]


def test_a_channel_that_only_carries_the_home_prefix_stays_ordinary(
    server: tuple[str, Path],
) -> None:
    url, state = server
    # Made before home channels, when any valid id was taken: no stored ``home_of``.
    legacy = Store(state / "bot_messaging.db")
    try:
        legacy.append("home-legacy", "channel.created", "ui", {"title": "", "private": False})
        legacy.append("home-legacy", "member.added", "ui", {"member": "momo", "kind": "bot"})
    finally:
        legacy.close()
    ui = Mcp(url, "ui-key")
    assert ui.invoke("set_listen_mode", conversation="home-legacy", bot="momo", mode="mentions")
    with pytest.raises(ToolFailed, match="home channel"):
        ui.invoke("open_home", bot="legacy", people=[], create=False)


def test_a_bots_own_chat_reaches_its_stored_home_channel_alone(server: tuple[str, Path]) -> None:
    url, state = server
    # A channel that only carries the name, the Bot in it: no stored ``home_of``.
    legacy = Store(state / "bot_messaging.db")
    try:
        legacy.append("home-lyra", "channel.created", "ui", {"title": "", "private": False})
        legacy.append("home-lyra", "member.added", "ui", {"member": "lyra", "kind": "bot"})
    finally:
        legacy.close()
    ui = Mcp(url, "ui-key")
    ui.invoke("create_channel", conversation="lyra-other", title="")
    ui.invoke("add_member", conversation="lyra-other", member="lyra", kind="bot")
    FakeBot(url, "lyra")  # the host lets it post
    scoped = Mcp(url, "act-lyra")
    scoped.headers["X-Bot-Messaging-Only"] = "home-lyra"
    # Not its home by the stored ``home_of``: listed as nothing, used as nothing.
    assert _ids(scoped) == []
    with pytest.raises(ToolFailed, match="home channel home-lyra"):
        scoped.invoke("read_history", conversation="home-lyra")


def test_a_scoped_chat_lists_and_uses_its_home_channel_only(server: tuple[str, Path]) -> None:
    url, _ = server
    ui = Mcp(url, "ui-key")
    ui.invoke("open_home", bot="vega", people=[{"member": "zezhen", "name": ""}])
    ui.invoke("create_channel", conversation="vega-other", title="")
    ui.invoke("add_member", conversation="vega-other", member="vega", kind="bot")
    bot = FakeBot(url, "vega")
    assert set(_ids(bot.tools)) == {"home-vega", "vega-other"}
    scoped = Mcp(url, "act-vega")
    scoped.headers["X-Bot-Messaging-Only"] = "home-vega"
    # A home opened before or after the chat started: the same facade answers it.
    assert _ids(scoped) == ["home-vega"]
    scoped.invoke("send_message", conversation="home-vega", text="hi")
    with pytest.raises(ToolFailed, match="home channel home-vega"):
        scoped.invoke("read_history", conversation="vega-other")


def test_a_bot_with_an_80_character_id_has_a_home_channel(server: tuple[str, Path]) -> None:
    url, _ = server
    bot = "b" * 80
    opened = Mcp(url, "ui-key").invoke(
        "open_home", bot=bot, people=[{"member": "zezhen", "name": ""}]
    )
    assert opened["conversation"] == "home-" + bot
    assert opened["channel"]["home_of"] == bot


def test_an_app_posts_as_itself_and_relays_an_outside_message_once(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    C = "app-room"
    ui = Mcp(url, "ui-key")
    mine = {"app": "bridge", "allowed": ["momo", "zezhen"]}
    roster = [{"member": "zezhen", "kind": "person"}, {"member": "momo", "kind": "bot"}]
    made = ui.invoke("create_channel", conversation=C, members=roster, **mine)
    assert made["channel"]["app"] == "bridge"
    momo = FakeBot(url, "momo")

    own = ui.invoke("post_as_app", conversation=C, text="from the app", **mine)
    assert own["message"]["user"] == "app:bridge"
    assert own["message"]["sender_kind"] == "app" and own["duplicate"] is False
    outside = {"text": "hello from afar", "sender_name": "Ana", "origin": "crew-b:launch:9"}
    relayed = ui.invoke("post_as_app", conversation=C, **outside, **mine)
    msg = relayed["message"]
    assert (msg["sender_kind"], msg["sender_name"], msg["origin"]) == (
        "external",
        "Ana",
        "crew-b:launch:9",
    )
    # The same origin again posts nothing and answers the first.
    again = ui.invoke("post_as_app", conversation=C, **outside, **mine)
    assert again["duplicate"] is True and again["message_id"] == relayed["message_id"]
    # Another app, and a channel not made for an app, are no channel of its own.
    with pytest.raises(ToolFailed, match="no channel"):
        ui.invoke("post_as_app", conversation=C, text="x", app="other", allowed=mine["allowed"])
    _channel(url, "owner-room")
    with pytest.raises(ToolFailed, match="no channel"):
        ui.invoke("post_as_app", conversation="owner-room", text="x", **mine)

    events = momo.poll_until(lambda got: len(_named(got, "message.posted")) >= 2)
    posted = _named(events, "message.posted")
    assert [e["data"]["text"] for e in posted] == ["from the app", "hello from afar"]
    first, relayed_event = (e["data"] for e in posted)
    assert (first["user_id"], first["sender_kind"]) == ("app:bridge", "app")
    assert "origin" not in first
    assert (relayed_event["sender_kind"], relayed_event["user_name"]) == ("external", "Ana")
    assert relayed_event["origin"] == "crew-b:launch:9"
    history = momo.tools.invoke("read_history", conversation=C)["messages"]
    assert [m.get("origin") for m in history] == ["crew-b:launch:9", None]
    rows = ui.invoke("list_messages", conversation=C, **mine)["messages"]
    assert [r["user"] for r in rows if not r["system"]] == ["app:bridge", "app:bridge"]


def test_an_app_acts_only_while_every_member_is_allowed_it_and_is_named_for_it(
    server: tuple[str, Path],
) -> None:
    url, _ = server
    C = "app-scoped"
    ui = Mcp(url, "ui-key")
    # A name as long as the installer takes.
    app = "b" * 128
    mine = {"app": app, "allowed": ["momo", "zezhen"]}
    roster = [{"member": "zezhen", "kind": "person"}, {"member": "momo", "kind": "bot"}]
    with pytest.raises(ToolFailed, match="only the members allowed"):
        ui.invoke("create_channel", conversation=C, members=[*roster, _bot("rusty")], **mine)
    ui.invoke("create_channel", conversation=C, members=roster, **mine)
    ui.invoke("set_listen_mode", conversation=C, bot="momo", mode="mentions", **mine)
    with pytest.raises(ToolFailed, match="no person or Bot"):
        ui.invoke("add_member", conversation=C, member="rusty", kind="bot", **mine)
    # The owner adds a Bot the app was not given: the channel is out of its scope at
    # once, for every call, inside the call's own transaction.
    ui.invoke("add_member", conversation=C, member="rusty", kind="bot")
    for tool, args in (
        ("post_as_app", {"text": "x"}),
        ("list_messages", {}),
        ("remove_member", {"member": "momo"}),
        ("set_listen_mode", {"bot": "momo", "mode": "all"}),
    ):
        with pytest.raises(ToolFailed, match="no channel"):
            ui.invoke(tool, conversation=C, **args, **mine)
    # Who did what: the app's own changes are the app's, the owner's the UI key's.
    timeline = ui.invoke("list_messages", conversation=C)["messages"]
    by = [(r["event"], r["member"], r["user"]) for r in timeline if r["system"]]
    assert by == [
        ("channel.created", "", "app:" + app),
        ("member.added", "zezhen", "app:" + app),
        ("member.added", "momo", "app:" + app),
        ("member.added", "rusty", "crew-api"),
    ]


def _bot(member: str) -> dict[str, str]:
    return {"member": member, "kind": "bot"}

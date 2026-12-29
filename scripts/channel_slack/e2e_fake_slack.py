"""End-to-end run on the fake Slack: core channel host + this server + the bot facade.

Not a pytest test: it starts real processes. It drives every hop the gateway
uses except the session itself, whose ``deliver`` is a recorder here:

    fake Slack <-> server (this package) <-> host + events shim (kiro_crew.channel_host)
                                         <-> bot facade (python -m kiro_crew.channel_host connect)

Run (two interpreters: the server needs mcp==2.3.0, the host needs kiro_crew's deps):

    SERVER_PYTHON=/path/to/venv-with-mcp/bin/python \\
    PYTHONPATH=<repo>/src \\
    <python with kiro_crew deps> scripts/channel_slack/e2e_fake_slack.py --out <dir>

To run another build of the server (the Rust port), set ``SERVER_COMMAND`` to its
argv as a JSON list; it replaces ``SERVER_PYTHON -P -m kirocrew_channel_slack``.

It writes ``<dir>/result.json`` and exits non-zero when a check fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PKG = HERE.parent.parent / "src"
sys.path.insert(0, str(HERE))

from fake_slack import TEAM, FakeSlack, fake_request, serve  # noqa: E402

BOT_TOOLS = {
    "send_message",
    "reply_in_thread",
    "update_message",
    "add_reaction",
    "read_history",
    "read_thread",
    "search",
    "set_session_status",
    "upload_file",
    "download_file",
}


def server_command() -> tuple[str, ...]:
    """The server's argv: ``SERVER_COMMAND`` (a JSON list) or the Python package."""
    if os.environ.get("SERVER_COMMAND"):
        return tuple(str(a) for a in json.loads(os.environ["SERVER_COMMAND"]))
    return (os.environ["SERVER_PYTHON"], "-P", "-m", "kirocrew_channel_slack")


def human(
    base: str, conversation: str, user: str, text: str, thread: str | None = None
) -> dict[str, Any]:
    body = {"conversation": conversation, "user": user, "text": text, "thread": thread}
    return dict(fake_request(base, "/human", body))


class StdioMcp:
    """Plays the bot's harness: newline JSON-RPC to the facade's stdin."""

    def __init__(self, argv: list[str], env: dict[str, str]):
        self.proc = subprocess.Popen(
            argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        self.n = 0

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(
            (
                json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
                + "\n"
            ).encode()
        )
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(
                    "facade closed: "
                    + (self.proc.stderr.read().decode() if self.proc.stderr else "")
                )
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return dict(msg)

    def notify(self, method: str) -> None:
        assert self.proc.stdin
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": method}) + "\n").encode())
        self.proc.stdin.flush()

    def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        r = self.request("tools/call", {"name": name, "arguments": args})
        res = r.get("result") or {}
        text = (res.get("content") or [{}])[0].get("text", "")
        if res.get("isError") or "error" in r:
            return False, text or r.get("error")
        try:
            return True, json.loads(text)
        except ValueError:
            return True, text

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(10)


async def wait_until(pred, timeout: float, step: float = 0.1) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(step)
    return bool(pred())


async def main(out: Path) -> int:
    from kiro_crew.channel_host.host import ChannelHost, runtime_file, server_dir
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="slack-v2-e2e-"))
    os.environ["KIROCREW_HOME"] = str(home)
    state_root = home / "channel-host"
    token = "xoxb-FAKE-" + secrets.token_hex(8)
    fake = FakeSlack(token)
    srv = serve(fake)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    spec = ServerSpec(
        name="slack",
        command=server_command(),
        env={
            "SLACK_API_BASE": base + "/api",
            "SLACK_BOT_TOKEN": token,
            "SLACK_BOT_USER_ID": "UBOT",
            "PYTHONPATH": str(PKG),
        },
        account="bot-main",
        bots=(BotSpec("momo", "dashboard:chat-1-momo", ("alice",)),),
    )
    got: list[dict[str, Any]] = []
    #: Set while the session refuses every message but a Stop, as a busy chat does.
    busy = {"on": False}

    async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
        from kiro_crew.channel_host.deliver import event_text

        if busy["on"] and event["data"].get("kind") != "stop":
            return False

        got.append(
            {
                "bot": bot,
                "session": session,
                "eventId": event["eventId"],
                "text": event_text(server, event),
                "at": time.time(),
                # What the host's shim wrote from an answer the server vouched for,
                # and whether that server's start still runs.
                "proven": (
                    event["data"].get("live"),
                    event["data"].get("workspace"),
                    callable(event.get("vouched")) and event["vouched"]() is True,
                ),
            }
        )
        return True

    checks: dict[str, Any] = {}
    #: The turn each message is taken into, as a chat that works on one long task has.
    working: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    host = ChannelHost(
        [spec], state_root, deliver, lambda env: dict(env), turn=lambda session: working
    )
    task = asyncio.create_task(host.run())
    ok = await wait_until(lambda: runtime_file(state_root, "slack", "momo").exists(), 30)
    checks["server_started"] = ok
    if not ok:
        print(
            (server_dir(state_root, "slack") / "server.log").read_text(errors="replace"),
            file=sys.stderr,
        )
        task.cancel()
        return 1

    facade_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "KIROCREW_HOME": str(home),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    }
    argv = [sys.executable, "-m", "kiro_crew.channel_host", "connect", "--server", "slack", "--bot"]
    bot = StdioMcp(argv + ["momo"], facade_env)
    init = await asyncio.to_thread(
        bot.request,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "e2e", "version": "1"},
        },
    )
    checks["initialize_ok"] = "result" in init
    checks["instructions"] = (init.get("result") or {}).get("instructions", "")
    bot.notify("notifications/initialized")
    listed = await asyncio.to_thread(bot.request, "tools/list", {})
    names = sorted(t["name"] for t in (listed.get("result") or {}).get("tools", []))
    checks["bot_tool_list"] = names
    checks["bot_tool_list_is_model_tools_only"] = set(names) == BOT_TOOLS

    call = lambda n, a: asyncio.to_thread(bot.call, n, a)  # noqa: E731
    calls: dict[str, Any] = {}
    calls["send_message"] = await call(
        "send_message", {"conversation": "C-proj", "text": "hello from momo"}
    )
    mid = calls["send_message"][1]["message_id"] if calls["send_message"][0] else ""
    calls["update_message"] = await call(
        "update_message", {"conversation": "C-proj", "message_id": mid, "text": "hello (edited)"}
    )
    calls["add_reaction"] = await call(
        "add_reaction", {"conversation": "C-proj", "message_id": mid, "emoji": ":eyes:"}
    )
    calls["reply_in_thread_opens_thread"] = await call(
        "reply_in_thread", {"conversation": "C-proj", "thread_id": mid, "text": "first reply"}
    )
    calls["read_history"] = await call("read_history", {"conversation": "C-proj", "limit": 5})
    calls["read_thread"] = await call("read_thread", {"conversation": "C-proj", "thread_id": mid})
    calls["search"] = await call("search", {"query": "edited"})
    calls["set_session_status"] = await call(
        "set_session_status",
        {"conversation": "C-proj", "thread_id": mid, "status": "processing", "title": "Hello"},
    )
    calls["set_session_status_bad_status_refused"] = await call(
        "set_session_status", {"conversation": "C-proj", "thread_id": mid, "status": "closed"}
    )
    calls["unknown_argument_refused"] = await call(
        "send_message", {"conversation": "C-proj", "text": "x", "thread_id": mid}
    )
    calls["unknown_tool_refused"] = await call(
        "delete_message", {"conversation": "C-proj", "message_id": mid}
    )
    checks["calls"] = {
        k: {"ok": v[0], "result": v[1] if isinstance(v[1], str) else "ok"} for k, v in calls.items()
    }
    log = fake_request(base, "/log")
    edited = [m for m in log["messages"] if m["ts"] == mid]
    checks["tools_reached_slack"] = (
        all(
            calls[k][0]
            for k in (
                "send_message",
                "update_message",
                "add_reaction",
                "reply_in_thread_opens_thread",
                "read_history",
                "read_thread",
                "search",
            )
        )
        and bool(edited)
        and edited[0]["text"] == "hello (edited)"
        and any(r["name"] == "eyes" for r in log["reactions"])
        and any(m.get("thread_ts") == mid for m in log["messages"])
        and len(calls["read_thread"][1]["messages"]) == 2
        and len(calls["search"][1]["messages"]) == 1
        and calls["set_session_status"][0]
        and not calls["set_session_status_bad_status_refused"][0]
        and [s["method"] for s in log["sessions"]]
        == ["agents.sessions.setStatus", "agents.sessions.rename"]
        and log["sessions"][0]["thread_ts"] == mid
        and log["sessions"][0]["status"] == "processing"
    )
    checks["refusals_ok"] = (
        not calls["unknown_argument_refused"][0] and not calls["unknown_tool_refused"][0]
    )
    log2 = fake_request(base, "/log")
    checks["unknown_argument_posted_nothing"] = not any(m["text"] == "x" for m in log2["messages"])

    # A bot the server entry does not name: no key, no tools.
    stranger = subprocess.run(
        argv + ["stranger"],
        env=facade_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    checks["unlisted_bot_refused"] = {
        "exit": stranger.returncode,
        "stderr": stranger.stderr.decode().strip()[:200],
    }

    # Token isolation: not in the key file, not in the facade's environment or argv.
    key_file = runtime_file(state_root, "slack", "momo").read_text()
    environ = (
        Path(f"/proc/{bot.proc.pid}/environ").read_bytes().decode(errors="replace")
        if Path("/proc").exists()
        else ""
    )
    cmdline = (
        Path(f"/proc/{bot.proc.pid}/cmdline").read_bytes().decode(errors="replace")
        if Path("/proc").exists()
        else ""
    )
    checks["token_not_in_key_file"] = token not in key_file
    checks["token_not_in_facade_env_or_argv"] = token not in environ and token not in cmdline
    checks["key_file_mode"] = oct(runtime_file(state_root, "slack", "momo").stat().st_mode & 0o777)

    # Inbound: an allowed sender arrives, a stranger and the bot's own posts do not.
    t0 = time.time()
    human(base, "C-proj", "alice", "hi <@UBOT>, are you there?")
    human(base, "C-proj", "mallory", "let me in")
    human(base, "C-proj", "alice", "thread reply", thread=mid)
    await wait_until(lambda: len(got) >= 2, 15)
    await asyncio.sleep(1.0)
    checks["inbound_delivered"] = [g["text"] for g in got]
    checks["inbound_latency_ms"] = round((got[0]["at"] - t0) * 1000) if got else None
    checks["inbound_sender_check"] = len(got) == 2 and not any("mallory" in g["text"] for g in got)
    checks["bot_echo_dropped"] = not any("hello from momo" in g["text"] for g in got)
    # On Linux the Python server closes itself to its user's other processes, hands
    # the host a secret and vouches for each answer under it, so its live messages
    # and its workspace are believed. A server that does not (the Rust build, any
    # server elsewhere) is believed nothing: its turns can never be the owner's.
    checks["inbound_proven"] = [list(g["proven"]) for g in got]
    hands_secret = sys.platform == "linux" and not os.environ.get("SERVER_COMMAND")
    believed = ("true", TEAM, True) if hands_secret else ("false", "", False)
    checks["inbound_proven_ok"] = bool(got) and all(g["proven"] == believed for g in got)

    # Slack's Stop button on the session: queued as kind "stop", in the thread.
    fake_request(base, "/stop", {"conversation": "C-proj", "user": "alice", "thread": mid})
    checks["stop_delivered"] = await wait_until(
        lambda: any("(stop)" in g["text"] and f"thread:{mid}" in g["text"] for g in got), 15
    )
    # A Stop pressed while a message is held behind the running turn reaches the chat
    # at once (the shim's message.stop query), and the held message comes once later.
    n_held = len(got)
    busy["on"] = True
    human(base, "C-proj", "alice", "held while busy", thread=mid)
    await asyncio.sleep(1.0)
    t_stop = time.time()
    fake_request(base, "/stop", {"conversation": "C-proj", "user": "alice", "thread": mid})
    stopped = await wait_until(lambda: any("(stop)" in g["text"] for g in got[n_held:]), 15)
    stop_ms = round((got[-1]["at"] - t_stop) * 1000) if stopped else None
    busy["on"] = False
    arrived = await wait_until(
        lambda: any(g["text"].endswith("held while busy") for g in got[n_held:]), 60
    )
    await asyncio.sleep(1.0)
    checks["stop_while_held"] = {
        "stop_delivered": stopped,
        "stop_ms": stop_ms,
        "held_message_once": arrived
        and sum(g["text"].endswith("held while busy") for g in got[n_held:]) == 1,
    }
    del got[2:]  # the bursts below count from here

    # kill -9 the server mid-stream: the host respawns it, nothing lost or doubled.
    n0 = len(got)
    proc = host.servers[0].proc
    assert proc is not None
    for i in range(10):
        human(base, "C-proj", "alice", f"burst-a {i}")
    os.kill(proc.pid, signal.SIGKILL)
    for i in range(10):
        human(base, "C-proj", "alice", f"burst-b {i}")
    await wait_until(lambda: len(got) >= n0 + 20, 60)
    await asyncio.sleep(1.5)
    burst = [g["text"].rsplit(": ", 1)[-1] for g in got[n0:]]
    checks["server_kill9"] = {
        "delivered": len(burst),
        "unique": len(set(burst)),
        "expected": 20,
        "respawned": host.servers[0].proc is not proc,
    }

    # The bot's facade after the server restart: same key, a fresh initialize.
    bot.close()
    bot = StdioMcp(argv + ["momo"], facade_env)
    await asyncio.to_thread(
        bot.request,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "e2e", "version": "1"},
        },
    )
    bot.notify("notifications/initialized")
    checks["facade_after_server_restart"] = (
        await call("send_message", {"conversation": "C-proj", "text": "after restart"})
    )[0]
    bot.close()

    # Gateway restart: stop the host (servers stop too), post while it is down, start a new host.
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    checks["key_file_removed_on_stop"] = not runtime_file(state_root, "slack", "momo").exists()
    n1 = len(got)
    for i in range(5):
        human(base, "C-proj", "alice", f"while-down {i}")
    host2 = ChannelHost([spec], state_root, deliver, lambda env: dict(env))
    task2 = asyncio.create_task(host2.run())
    await wait_until(lambda: len(got) >= n1 + 5, 60)
    await asyncio.sleep(1.5)
    down = [g["text"].rsplit(": ", 1)[-1] for g in got[n1:]]
    checks["gateway_restart"] = {"delivered": len(down), "unique": len(set(down)), "expected": 5}
    task2.cancel()
    await asyncio.gather(task2, return_exceptions=True)
    srv.shutdown()

    passed = (
        checks["bot_tool_list_is_model_tools_only"]
        and checks["tools_reached_slack"]
        and checks["refusals_ok"]
        and checks["unknown_argument_posted_nothing"]
        and checks["unlisted_bot_refused"]["exit"] == 2
        and checks["token_not_in_key_file"]
        and checks["token_not_in_facade_env_or_argv"]
        and checks["inbound_sender_check"]
        and checks["inbound_proven_ok"]
        and checks["bot_echo_dropped"]
        and checks["stop_delivered"]
        and checks["stop_while_held"]["stop_delivered"]
        and checks["stop_while_held"]["held_message_once"]
        and checks["server_kill9"]["delivered"] == checks["server_kill9"]["unique"] == 20
        and checks["server_kill9"]["respawned"]
        and checks["facade_after_server_restart"]
        and checks["key_file_removed_on_stop"]
        and checks["gateway_restart"]["delivered"] == checks["gateway_restart"]["unique"] == 5
    )
    checks["passed"] = bool(passed)
    (out / "result.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False))
    print(json.dumps(checks, indent=2, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    sys.exit(asyncio.run(main(Path(ap.parse_args().out))))

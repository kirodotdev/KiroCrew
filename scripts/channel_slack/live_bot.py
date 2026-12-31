"""A real, model-driven bot on Slack v2, outside the gateway. Never run by CI.

    Slack <-Socket Mode-> server (this package, SLACK_REPLY_ONLY=1)
          <- events shim (kiro_crew.channel_host) -> this process -> kiro-cli ACP session
    the model -> bot facade (python -m kiro_crew.channel_host connect) -> server -> Slack

The core channel host and its events shim run as in the gateway. The session is a
``kiro-cli acp`` session with a workspace agent (``.kiro/agents/slackbot.json`` in
``--bot-dir``) whose only tools are the Slack ones. An event that arrives while a
turn runs waits and goes in the next prompt (queued, not steered: steering is the
gateway's ``session_deliver``, which this process does not have).

Safety: the bot speaks only when spoken to. The server (SLACK_REPLY_ONLY=1) lets
it reply in the thread of a person's @mention, or anywhere in a DM a person opened
with it, and refuses any other post. ``--allow`` names who may talk to it (``*``:
anyone). No token reaches this process's children except the server, which reads
the env file.

    PYTHONPATH=<repo>/src \\
    <python with kiro_crew deps> scripts/channel_slack/live_bot.py \\
        --env-file <secrets>/slack.env --allow '*' \\
        --server-python <venv>/bin/python --bot-dir <dir with .kiro/agents/slackbot.json>

Stop it by PID (``kill <pid>``); it writes ``<bot-dir>/bot.pid`` and logs to stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

PKG = Path(__file__).resolve().parent.parent.parent / "src"


def log(kind: str, **fields: Any) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(json.dumps({"at": stamp, "kind": kind, **fields}, ensure_ascii=False), flush=True)


class Acp:
    """A minimal ACP client over stdio: one session, prompts in turn."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        self.n = 0
        self.waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.reply_text: list[str] = []

    async def send(self, obj: dict[str, Any]) -> None:
        assert self.proc.stdin
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.waiting[self.n] = fut
        await self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
        msg = await fut
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return dict(msg.get("result") or {})

    async def read_loop(self) -> None:
        assert self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                log("acp_closed", code=self.proc.returncode)
                for fut in self.waiting.values():
                    if not fut.done():
                        fut.set_result({"error": "acp closed"})
                return
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg and "method" not in msg:
                fut = self.waiting.pop(int(msg["id"]), None)
                if fut and not fut.done():
                    fut.set_result(msg)
            elif msg.get("method") == "session/update":
                self._update(msg["params"].get("update") or {})
            elif "id" in msg:
                await self._answer(msg)

    def _update(self, up: dict[str, Any]) -> None:
        kind = up.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self.reply_text.append(str((up.get("content") or {}).get("text") or ""))
        elif kind == "tool_call":
            log("tool_call", title=up.get("title"), raw=up.get("rawInput"))
        elif kind == "tool_call_update" and up.get("status") in ("completed", "failed"):
            out = up.get("rawOutput") or up.get("content")
            log("tool_done", status=up.get("status"), output=str(out)[:400])

    async def _answer(self, msg: dict[str, Any]) -> None:
        """Permission asks: allow a Slack tool once, refuse anything else."""
        if msg.get("method") == "session/request_permission":
            p = msg.get("params") or {}
            title = str((p.get("toolCall") or {}).get("title") or "")
            opts = p.get("options") or []
            slack = "slack" in title.lower() or any(
                t in title for t in ("reply_in_thread", "add_reaction", "update_message", "read_")
            )
            want = "allow_once" if slack else "reject_once"
            pick = next((o["optionId"] for o in opts if o.get("kind") == want), None)
            log("permission", title=title, decision=want)
            outcome = (
                {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}
            )
            await self.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
            return
        await self.send(
            {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not offered"}}
        )


async def main(a: argparse.Namespace) -> int:
    from kiro_crew.channel_host.deliver import event_text
    from kiro_crew.channel_host.host import ChannelHost
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    bot_dir = Path(a.bot_dir).resolve()
    home = bot_dir / "home"
    os.environ["KIROCREW_HOME"] = str(home)
    (bot_dir / "bot.pid").write_text(str(os.getpid()))
    inbox: asyncio.Queue[str] = asyncio.Queue()

    async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
        text = event_text(server, event)
        log("inbound", eventId=event["eventId"], text=text[:300])
        await inbox.put(text)
        return True

    spec = ServerSpec(
        name="slack",
        command=(a.server_python, "-P", "-m", "kirocrew_channel_slack"),
        env={
            "CHANNEL_REAL": "1",
            "SLACK_ENV_FILE": str(Path(a.env_file).resolve()),
            "SLACK_REPLY_ONLY": "1",
            "PYTHONPATH": str(PKG),
        },
        account="kirocrewv2",
        bots=(BotSpec("momo", "acp:slackbot", tuple(u.strip() for u in a.allow.split(","))),),
    )
    host = ChannelHost([spec], home / "channel-host", deliver, lambda env: dict(env))
    host_task = asyncio.create_task(host.run())
    from kiro_crew.channel_host.host import runtime_file

    for _ in range(600):
        if runtime_file(home / "channel-host", "slack", "momo").exists():
            break
        await asyncio.sleep(0.1)
    log("server_ready")

    env = {k: v for k, v in os.environ.items() if not k.startswith("SLACK_")}
    proc = await asyncio.create_subprocess_exec(
        "kiro-cli",
        "acp",
        "--agent-engine",
        "v2",
        "--agent",
        "slackbot",
        "--trust-tools",
        "@slack",
        cwd=str(bot_dir),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=open(bot_dir / "acp.stderr.log", "ab"),  # noqa: SIM115 - lives as long as the child
        limit=16 * 1024 * 1024,
    )
    acp = Acp(proc)
    reader = asyncio.create_task(acp.read_loop())
    await acp.request(
        "initialize",
        {
            "protocolVersion": 1,
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": {"name": "kirocrew-slack-v2-live-bot", "version": "0.1.0"},
        },
    )
    sess = await acp.request("session/new", {"cwd": str(bot_dir), "mcpServers": []})
    sid = sess["sessionId"]
    log("session", sessionId=sid, acp_pid=proc.pid)
    try:
        while True:
            batch = [await inbox.get()]
            while not inbox.empty():
                batch.append(inbox.get_nowait())
            acp.reply_text = []
            t0 = time.time()
            r = await acp.request(
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": "\n".join(batch)}]},
            )
            log(
                "turn_end",
                stopReason=r.get("stopReason"),
                seconds=round(time.time() - t0, 1),
                said="".join(acp.reply_text)[:400],
            )
            if reader.done():
                return 1
    finally:
        host_task.cancel()
        await asyncio.gather(host_task, return_exceptions=True)
        if proc.returncode is None:
            proc.terminate()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", required=True)
    ap.add_argument(
        "--allow", required=True, help='Slack user ids, comma-separated, or "*" for all'
    )
    ap.add_argument("--server-python", required=True)
    ap.add_argument("--bot-dir", required=True)
    sys.exit(asyncio.run(main(ap.parse_args())))

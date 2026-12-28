"""Live smoke run on real Slack: core channel host + this server (Socket Mode) + the bot facade.

Not a pytest test and never run by CI: it posts in a real workspace. Safety rules
(the owner's):

* It never starts a top-level post. Every post is a thread reply under one
  trigger: the newest message that @mentions the bot (or is a DM to it) from a
  person, found read-only in the conversations the bot is in. With
  ``SLACK_TEST_CHANNEL`` set, only that conversation is searched.
* It edits only its own replies and reacts only on the trigger.
* The sender allow list holds one id: the trigger's author (the owner). Only that
  id and conversation ids are printed. No token is printed.

The kill -9 bursts are the bot's own thread replies, which the inbox drops as
echoes, so 0 lost / 0 doubled is counted in the server's Socket Mode journal
(every envelope, before the sender check); delivery to the session is checked
on the owner's trigger, which must arrive exactly once across the restart.

    SERVER_PYTHON=/path/to/venv-with-mcp-and-slack_sdk/bin/python \\
    PYTHONPATH=<repo>/src \\
    <python with kiro_crew deps> scripts/channel_slack/live_slack_smoke.py \\
        --env-file <secrets>/slack.env --out <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PKG = HERE.parent.parent / "src"
sys.path.insert(0, str(HERE))

from e2e_fake_slack import StdioMcp, wait_until  # noqa: E402

#: A Slack Web API method name (``chat.postMessage``): the only part of the URL a caller picks.
_SLACK_METHOD = re.compile(r"[a-z]+(?:\.[A-Za-z]+)+")

#: The bot's tools on an app without assistant:write or a user token.
BOT_TOOLS = {
    "send_message",
    "reply_in_thread",
    "update_message",
    "add_reaction",
    "read_history",
    "read_thread",
    "upload_file",
    "download_file",
}
#: Listed only when the install holds assistant:write (an agent app).
SESSION_TOOL = "set_session_status"
#: How far back the trigger may be, and the server's start window.
LOOKBACK_S = 7200


def env_value(path: Path, name: str) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("'\"")
    return ""


def read_env_file(path: Path) -> dict[str, str]:
    """The two tokens; refuses a file anyone but its owner can read (as the server does)."""
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"{path} must be mode 0600")
    return {n: env_value(path, n) for n in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")}


class Slack:
    """The harness's own Web API use: reads, and thread replies under the trigger only."""

    def __init__(self, token: str):
        self._auth = {"Authorization": f"Bearer {token}"}
        self._last = 0.0
        self.trigger: tuple[str, str] | None = None

    def api(self, method: str, body: dict[str, Any], form: bool = False) -> dict[str, Any]:
        if form:
            data = urllib.parse.urlencode({k: str(v) for k, v in body.items()}).encode()
            ctype = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            ctype = "application/json; charset=utf-8"
        if not _SLACK_METHOD.fullmatch(method):
            raise ValueError(f"not a Slack Web API method: {method!r}")
        req = urllib.request.Request(
            f"https://slack.com/api/{method}",
            data=data,
            method="POST",
            headers={"Content-Type": ctype, **self._auth},
        )
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- fixed https://slack.com/api/ host, method checked by _SLACK_METHOD
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            return dict(json.loads(r.read()))

    def reply(self, text: str) -> str:
        """A thread reply under the trigger; the only post this harness makes itself."""
        assert self.trigger is not None, "no trigger: refusing to post"
        channel, ts = self.trigger
        wait = 1.2 - (time.monotonic() - self._last)  # chat.postMessage: ~1/s per channel
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        r = self.api("chat.postMessage", {"channel": channel, "thread_ts": ts, "text": text})
        if not r.get("ok"):
            raise RuntimeError(f"chat.postMessage: {r.get('error')}")
        return str(r["ts"])

    def find_trigger(self, bot: str, only: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Newest person message that mentions the bot or is a DM to it, and every
        conversation looked at (ids, names and any read error)."""
        r = self.api(
            "users.conversations",
            {"types": "public_channel,im", "exclude_archived": "true", "limit": 200},
            form=True,
        )
        convs = [c for c in r.get("channels") or [] if not only or c.get("id") == only]
        seen: list[dict[str, Any]] = []
        best: dict[str, Any] = {}
        for c in convs:
            row = {"id": c["id"], "name": c.get("name"), "is_im": bool(c.get("is_im"))}
            h = self.api(
                "conversations.history",
                {"channel": c["id"], "oldest": f"{time.time() - LOOKBACK_S:.6f}", "limit": 100},
                form=True,
            )
            if not h.get("ok"):
                row["history_error"] = h.get("error")
                seen.append(row)
                continue
            seen.append(row)
            for m in h.get("messages") or []:
                if m.get("bot_id") or m.get("user") in (None, bot) or m.get("subtype"):
                    continue
                if row["is_im"] or f"<@{bot}>" in str(m.get("text", "")):
                    if float(m["ts"]) > float(best.get("ts", 0)):
                        best = {"channel": c["id"], "ts": m["ts"], "user": m["user"]}
        return best, seen


def journal_rows(path: Path) -> list[dict[str, Any]]:
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


async def main(env_file: Path, out: Path) -> int:
    from kiro_crew.channel_host.host import ChannelHost, runtime_file, server_dir
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    tokens = read_env_file(env_file)  # also refuses a file others can read
    if not (tokens.get("SLACK_BOT_TOKEN") and tokens.get("SLACK_APP_TOKEN")):
        print("env file needs SLACK_BOT_TOKEN and SLACK_APP_TOKEN", file=sys.stderr)
        return 2
    slack = Slack(tokens["SLACK_BOT_TOKEN"])
    who = slack.api("auth.test", {})
    if not who.get("ok"):
        print(f"auth.test: {who.get('error')}", file=sys.stderr)
        return 2
    bot_uid = str(who["user_id"])
    trigger, seen = slack.find_trigger(bot_uid, env_value(env_file, "SLACK_TEST_CHANNEL"))
    checks: dict[str, Any] = {"bot_user_id": bot_uid, "conversations_seen": seen}
    if not trigger:
        checks["trigger"] = "none: @mention the bot (or DM it) and run again"
        print(json.dumps(checks, indent=2))
        return 3
    owner, channel, trig_ts = trigger["user"], trigger["channel"], trigger["ts"]
    slack.trigger = (channel, trig_ts)
    checks.update(owner_user_id=owner, trigger_channel=channel, trigger_ts=trig_ts)

    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="slack-v2-live-"))
    os.environ["KIROCREW_HOME"] = str(home)
    state_root = home / "channel-host"
    journal = server_dir(state_root, "slack") / "socket-journal.jsonl"
    log_path = server_dir(state_root, "slack") / "server.log"
    nonce = secrets.token_hex(3)
    checks["nonce"] = nonce
    spec = ServerSpec(
        name="slack",
        command=(os.environ["SERVER_PYTHON"], "-P", "-m", "kirocrew_channel_slack"),
        env={
            "CHANNEL_REAL": "1",
            "SLACK_ENV_FILE": str(env_file),
            # The owner's mention came before this server: read it back on start.
            "SLACK_SEED_SINCE_S": str(LOOKBACK_S),
            "PYTHONPATH": str(PKG),
        },
        account="bot-live",
        bots=(BotSpec("momo", "dashboard:chat-1-momo", (owner,)),),
    )
    got: list[dict[str, Any]] = []

    async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
        from kiro_crew.channel_host.deliver import event_text

        got.append(
            {"eventId": event["eventId"], "text": event_text(server, event), "at": time.time()}
        )
        return True

    def in_journal(tag: str) -> list[dict[str, Any]]:
        return [r for r in journal_rows(journal) if tag in str(r["message"].get("text", ""))]

    host = ChannelHost([spec], state_root, deliver, lambda env: dict(env))
    task = asyncio.create_task(host.run())
    ok = await wait_until(lambda: runtime_file(state_root, "slack", "momo").exists(), 60)
    checks["server_started"] = ok
    if not ok:
        task.cancel()
        print(log_path.read_text(errors="replace")[-2000:], file=sys.stderr)
        return 1

    facade_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "KIROCREW_HOME": str(home),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    }
    argv = [
        sys.executable,
        "-m",
        "kiro_crew.channel_host",
        "connect",
        "--server",
        "slack",
        "--bot",
        "momo",
    ]

    def open_bot() -> StdioMcp:
        b = StdioMcp(argv, facade_env)
        b.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "live", "version": "1"},
            },
        )
        b.notify("notifications/initialized")
        return b

    bot = await asyncio.to_thread(open_bot)
    listed = await asyncio.to_thread(bot.request, "tools/list", {})
    names = sorted(t["name"] for t in (listed.get("result") or {}).get("tools", []))
    has_session_tool = SESSION_TOOL in names
    checks["bot_tool_list"] = names
    checks["bot_tool_list_ok"] = set(names) - {SESSION_TOOL} == BOT_TOOLS
    call = lambda n, a: asyncio.to_thread(bot.call, n, a)  # noqa: E731

    # 1. Receive: the owner's mention, sent before the server started (start window).
    trig_event = f"slack:bot-live:message:{channel}:{trig_ts}"
    checks["receive"] = await wait_until(lambda: any(g["eventId"] == trig_event for g in got), 60)
    checks["receive_line"] = next((g["text"] for g in got if g["eventId"] == trig_event), "")

    # 2. Reply in its thread, 3. edit the reply, 4. react on the trigger.
    r = await call(
        "reply_in_thread",
        {"conversation": channel, "thread_id": trig_ts, "text": f"smoke-reply-{nonce} first"},
    )
    checks["reply_in_thread"] = r[0]
    reply_ts = r[1]["message_id"] if r[0] else ""
    checks["update_message"] = (
        await call(
            "update_message",
            {
                "conversation": channel,
                "message_id": reply_ts,
                "text": f"smoke-reply-{nonce} edited",
            },
        )
    )[0]
    checks["add_reaction"] = (
        await call(
            "add_reaction", {"conversation": channel, "message_id": trig_ts, "emoji": "eyes"}
        )
    )[0]
    thread = await call("read_thread", {"conversation": channel, "thread_id": trig_ts})
    texts = [m.get("text", "") for m in (thread[1].get("messages", []) if thread[0] else [])]
    checks["edit_visible_in_slack"] = f"smoke-reply-{nonce} edited" in texts
    checks["read_history"] = (await call("read_history", {"conversation": channel, "limit": 3}))[0]
    checks["thread_reply_in_journal"] = await wait_until(
        lambda: any(
            r["message"].get("thread") == trig_ts for r in in_journal(f"smoke-reply-{nonce}")
        ),
        20,
    )
    checks["reaction_in_journal"] = await wait_until(
        lambda: any(
            r["message"].get("kind") == "reaction" and r["message"].get("message_id") == trig_ts
            for r in journal_rows(journal)
        ),
        20,
    )
    checks["bot_echo_not_delivered"] = not any(f"smoke-reply-{nonce}" in g["text"] for g in got)
    # Refusals that post nothing (a guard failure here would still be a thread reply).
    checks["refusals"] = {
        "search_absent": not (await call("search", {"query": "x"}))[0],
        "unknown_argument": not (
            await call(
                "reply_in_thread",
                {"conversation": channel, "thread_id": trig_ts, "text": "x", "broadcast": True},
            )
        )[0],
    }
    if has_session_tool:
        st = await call(
            SESSION_TOOL, {"conversation": channel, "thread_id": trig_ts, "status": "active"}
        )
        checks["set_session_status"] = st[1] if not st[0] else "ok"
    else:
        checks["set_session_status_refused_without_scope"] = not (
            await call(
                SESSION_TOOL, {"conversation": channel, "thread_id": trig_ts, "status": "active"}
            )
        )[0]

    # 5. kill -9 the server between two bursts of thread replies: 0 lost, 0 doubled.
    proc = host.servers[0].proc
    assert proc is not None
    for i in range(5):
        await asyncio.to_thread(slack.reply, f"burst-{nonce} a{i}")
    await wait_until(lambda: len(in_journal(f"burst-{nonce}")) >= 5, 30)
    os.kill(proc.pid, signal.SIGKILL)
    killed_at = time.time()
    for i in range(5):
        await asyncio.to_thread(slack.reply, f"burst-{nonce} b{i}")
    await wait_until(lambda: len(in_journal(f"burst-{nonce}")) >= 10, 120)
    await asyncio.sleep(8)  # room for a late Slack retry to show up doubled
    rows = in_journal(f"burst-{nonce}")
    texts_b = [r["message"]["text"] for r in rows]
    checks["server_kill9"] = {
        "expected": 10,
        "journaled": len(rows),
        "unique_keys": len({r["key"] for r in rows}),
        "unique_texts": len(set(texts_b)),
        "via": sorted({f"{r['message']['text'].split()[-1]}:{r.get('via')}" for r in rows}),
        "respawned": host.servers[0].proc is not proc,
        "seconds_to_all": round(time.time() - killed_at, 1),
    }
    checks["trigger_delivered_once"] = sum(1 for g in got if g["eventId"] == trig_event) == 1

    # Token isolation.
    secret_values = [v for v in tokens.values() if v]
    rt = runtime_file(state_root, "slack", "momo")
    key_file = rt.read_text() if rt.exists() else ""
    server_log = log_path.read_text(errors="replace") if log_path.exists() else ""
    journal_text = journal.read_text(errors="replace") if journal.exists() else ""
    probe = subprocess.Popen(
        argv, env=facade_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    facade_environ = Path(f"/proc/{probe.pid}/environ").read_bytes().decode(errors="replace")
    probe.kill()
    probe.wait(10)
    srv_env = ""
    if host.servers[0].proc is not None:
        srv_env = (
            Path(f"/proc/{host.servers[0].proc.pid}/environ").read_bytes().decode(errors="replace")
        )
    checks["token_absent"] = {
        "key_file": not any(s in key_file for s in secret_values),
        "server_log": not any(s in server_log for s in secret_values),
        "journal": not any(s in journal_text for s in secret_values),
        "facade_env": not any(s in facade_environ for s in secret_values),
        "server_env": not any(s in srv_env for s in secret_values),
    }
    await asyncio.to_thread(bot.close)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    checks["delivered_lines"] = len(got)
    checks["conversations_in_journal"] = sorted(
        {str(r["message"].get("conversation")) for r in journal_rows(journal)}
    )
    k9 = checks["server_kill9"]
    passed = (
        checks["bot_tool_list_ok"]
        and checks["receive"]
        and checks["reply_in_thread"]
        and checks["update_message"]
        and checks["add_reaction"]
        and checks["edit_visible_in_slack"]
        and checks["read_history"]
        and checks["thread_reply_in_journal"]
        and checks["bot_echo_not_delivered"]
        and all(checks["refusals"].values())
        and (has_session_tool or checks["set_session_status_refused_without_scope"])
        and k9["journaled"] == k9["unique_keys"] == k9["unique_texts"] == 10
        and k9["respawned"]
        and checks["trigger_delivered_once"]
        and all(checks["token_absent"].values())
    )
    checks["passed"] = bool(passed)
    (out / "result.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False))
    (out / "server.log").write_text(server_log)
    print(json.dumps(checks, indent=2, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.env_file, a.out)))

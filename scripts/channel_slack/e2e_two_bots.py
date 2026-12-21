"""Two bots side by side on one fake Slack workspace: two apps, two servers, one host.

Not a pytest test: it starts real processes, like ``e2e_fake_slack.py``, and
reuses its stdio harness. The two server entries come from a ``config.json``
shaped dict through the host's own parser, so the run checks the config an
operator writes, not hand-built specs.

    SERVER_PYTHON=/path/to/venv-with-mcp/bin/python \\
    PYTHONPATH=<repo>/src \\
    <python with kiro_crew deps> scripts/channel_slack/e2e_two_bots.py \\
        --out <dir> [--subscribe app_mention|message.channels]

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

from e2e_fake_slack import BOT_TOOLS, StdioMcp, human, wait_until  # noqa: E402
from fake_slack import fake_request  # noqa: E402
from fake_slack_workspace import ALL_CHANNEL, MENTIONS, App, FakeWorkspace, serve  # noqa: E402

SHARED = "C-shared"
DM_A = "D-alice-alpha"
DM_B = "D-alice-beta"
INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "e2e", "version": "1"},
}


def config(server_python: str, base: str) -> dict[str, Any]:
    """The ``channel_servers`` block an operator writes for two Slack bots."""

    def entry(token_ref: str, bot_user: str, account: str, bot: str) -> dict[str, Any]:
        return {
            "channel_type": "slack",
            "command": [server_python, "-P", "-m", "kirocrew_channel_slack"],
            "env": {
                "SLACK_API_BASE": base + "/api",
                "SLACK_BOT_TOKEN": token_ref,
                "SLACK_BOT_USER_ID": bot_user,
                "PYTHONPATH": str(PKG),
            },
            "account": account,
            "bots": {bot: {"session": f"dashboard:chat-1-{bot}", "allow_senders": ["alice"]}},
        }

    return {
        "servers": {
            "slack-a": entry("secret://slack-bot-alpha", "UBOTA", "app-alpha", "alpha"),
            "slack-b": entry("secret://slack-bot-beta", "UBOTB", "app-beta", "beta"),
        },
    }


def proc_text(pid: int, leaf: str) -> str:
    p = Path(f"/proc/{pid}/{leaf}")
    return p.read_bytes().decode(errors="replace") if p.exists() else ""


async def open_bot(argv: list[str], env: dict[str, str]) -> tuple[StdioMcp, list[str]]:
    bot = StdioMcp(argv, env)
    await asyncio.to_thread(bot.request, "initialize", INIT)
    bot.notify("notifications/initialized")
    listed = await asyncio.to_thread(bot.request, "tools/list", {})
    return bot, sorted(t["name"] for t in (listed.get("result") or {}).get("tools", []))


async def cross_key(url: str, key: str) -> dict[str, Any]:
    """Present one bot's action key to the OTHER bot's server."""
    from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient

    async with McpHttpClient(url, key) as client:
        listed = await client._request("tools/list", {}, 30)
        try:
            await client.call_tool("send_message", {"conversation": SHARED, "text": "xkey"}, 30)
            sent = True
        except ChannelServerError as exc:
            sent = False
            why = str(exc)
    return {
        "tools_listed": len(listed.get("tools", [])),
        "send_ok": sent,
        "error": why if not sent else "",
    }


async def main(out: Path, subscribe: str) -> int:
    from kiro_crew.channel_host.host import ChannelHost, runtime_file, server_dir
    from kiro_crew.channel_host.settings import parse_servers

    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="slack-v2-2bots-"))
    os.environ["KIROCREW_HOME"] = str(home)
    state_root = home / "channel-host"
    tok = {
        "alpha": "xoxb-FAKE-A-" + secrets.token_hex(8),
        "beta": "xoxb-FAKE-B-" + secrets.token_hex(8),
    }
    ws = FakeWorkspace(
        [
            App("alpha", tok["alpha"], "UBOTA", subscribe),
            App("beta", tok["beta"], "UBOTB", subscribe),
        ],
        channels={SHARED: {"alpha", "beta"}},
        dms={DM_A: "alpha", DM_B: "beta"},
    )
    srv = serve(ws)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    cfg = config(os.environ["SERVER_PYTHON"], base)
    specs = parse_servers(cfg["servers"])
    vault = {"secret://slack-bot-alpha": tok["alpha"], "secret://slack-bot-beta": tok["beta"]}

    def resolve_env(env: dict[str, str]) -> dict[str, str]:
        return {k: vault.get(v, v) for k, v in env.items()}

    got: list[dict[str, Any]] = []

    async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
        from kiro_crew.channel_host.deliver import event_text

        got.append(
            {
                "server": server,
                "bot": bot,
                "session": session,
                "eventId": event["eventId"],
                "text": event_text(server, event),
                "body": event["data"]["text"],
                "at": time.time(),
            }
        )
        return True

    checks: dict[str, Any] = {"subscribe": subscribe}
    checks["config_parsed"] = [
        {"name": s.name, "policy_member": s.policy_member, "bots": [b.name for b in s.bots]}
        for s in specs
    ]
    host = ChannelHost(specs, state_root, deliver, resolve_env)
    task = asyncio.create_task(host.run())
    ok = await wait_until(
        lambda: all(runtime_file(state_root, s).exists() for s in ("slack-a", "slack-b")), 30
    )
    checks["both_servers_started"] = ok
    if not ok:
        for s in ("slack-a", "slack-b"):
            log = server_dir(state_root, s) / "server.log"
            if log.exists():
                print(log.read_text(errors="replace"), file=sys.stderr)
        task.cancel()
        return 1
    sa, sb = host.servers
    checks["two_processes"] = {
        "pids_differ": sa.proc is not None and sb.proc is not None and sa.proc.pid != sb.proc.pid,
        "ports_differ": sa.port != sb.port,
        "state_dirs": sorted(p.name for p in state_root.iterdir() if p.is_dir()),
    }

    facade_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "KIROCREW_HOME": str(home),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    }
    connect = [sys.executable, "-m", "kiro_crew.channel_host", "connect"]
    alpha, a_tools = await open_bot(connect + ["--server", "slack-a", "--bot", "alpha"], facade_env)
    beta, b_tools = await open_bot(connect + ["--server", "slack-b", "--bot", "beta"], facade_env)
    checks["tools"] = {
        "alpha": a_tools,
        "beta": b_tools,
        "both_model_tools_only": set(a_tools) == BOT_TOOLS and set(b_tools) == BOT_TOOLS,
    }

    # Outbound: each bot posts as its own Slack bot user and cannot act as the other.
    ca = lambda n, a: asyncio.to_thread(alpha.call, n, a)  # noqa: E731
    cb = lambda n, a: asyncio.to_thread(beta.call, n, a)  # noqa: E731
    sa_ok, sa_res = await ca("send_message", {"conversation": SHARED, "text": "hi from alpha"})
    sb_ok, sb_res = await cb("send_message", {"conversation": SHARED, "text": "hi from beta"})
    b_mid = sb_res["message_id"] if sb_ok else ""
    edit_other = await ca(
        "update_message", {"conversation": SHARED, "message_id": b_mid, "text": "alpha was here"}
    )
    dm_other = await ca("send_message", {"conversation": DM_B, "text": "alpha into beta's DM"})
    read_other_dm = await ca("read_history", {"conversation": DM_B})
    own_dm = await ca("send_message", {"conversation": DM_A, "text": "alpha in own DM"})
    log = fake_request(base, "/log")
    by_text = {m["text"]: m for m in log["messages"]}
    b_msg = next((m for m in log["messages"] if m["ts"] == b_mid), {})
    checks["outbound"] = {
        "alpha_posts_as_UBOTA": sa_ok and by_text.get("hi from alpha", {}).get("user") == "UBOTA",
        "beta_posts_as_UBOTB": sb_ok and by_text.get("hi from beta", {}).get("user") == "UBOTB",
        "alpha_edit_beta_message_refused": (not edit_other[0], str(edit_other[1])[:120]),
        "beta_message_unchanged": b_msg.get("text") == "hi from beta",
        "alpha_post_in_beta_dm_refused": (not dm_other[0], str(dm_other[1])[:120]),
        "alpha_read_beta_dm_refused": (not read_other_dm[0], str(read_other_dm[1])[:120]),
        "nothing_posted_in_beta_dm": not any(m["channel"] == DM_B for m in log["messages"]),
        "alpha_own_dm_ok": own_dm[0] and by_text.get("alpha in own DM", {}).get("user") == "UBOTA",
    }

    # A bot's facade names the other server: no key there, no tools.
    wrong = subprocess.run(
        connect + ["--server", "slack-b", "--bot", "alpha"],
        env=facade_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    keys_a = json.loads(runtime_file(state_root, "slack-a", "alpha").read_text())
    keys_b = json.loads(runtime_file(state_root, "slack-b", "beta").read_text())
    checks["cross_server"] = {
        "facade_alpha_on_slack_b_exit": wrong.returncode,
        "facade_alpha_on_slack_b_stderr": wrong.stderr.decode().strip()[:160],
        "alpha_key_on_slack_b": await cross_key(keys_b["url"], keys_a["key"]),
        "beta_key_on_slack_a": await cross_key(keys_a["url"], keys_b["key"]),
        "keys_differ": keys_a["key"] != keys_b["key"],
    }
    log = fake_request(base, "/log")
    checks["cross_server"]["cross_key_posted_nothing"] = not any(
        m["text"] == "xkey" for m in log["messages"]
    )

    # Inbound: same channel and own DMs. Each line names who should get it.
    n0 = len(got)
    script: list[tuple[str, str, str, set[str]]] = [
        (SHARED, "alice", "<@UBOTA> question for alpha", {"alpha"}),
        (SHARED, "alice", "<@UBOTB> question for beta", {"beta"}),
        (SHARED, "alice", "<@UBOTA> <@UBOTB> both of you", {"alpha", "beta"}),
        (SHARED, "alice", "plain chatter, no mention", set()),
        (DM_A, "alice", "dm to alpha", {"alpha"}),
        (DM_B, "alice", "dm to beta", {"beta"}),
        (SHARED, "mallory", "<@UBOTA> let me in", set()),
    ]
    if subscribe == ALL_CHANNEL:
        # message.channels: every app in the channel gets every channel message.
        script = [
            (c, u, t, ({"alpha", "beta"} if c == SHARED and u == "alice" else w))
            for c, u, t, w in script
        ]
    for conv, user, text, _who in script:
        human(base, conv, user, text)
    # A bot's own post that mentions the other bot: the other bot must not hear it.
    await ca("send_message", {"conversation": SHARED, "text": "<@UBOTB> ping from alpha bot"})
    want = sum(len(w) for *_x, w in script)
    await wait_until(lambda: len(got) >= n0 + want, 20)
    await asyncio.sleep(2.0)
    rows = got[n0:]
    inbound: dict[str, Any] = {}
    all_ok = True
    for _conv, _user, text, who in script:
        heard = sorted(g["bot"] for g in rows if g["body"] == text)
        inbound[text] = {"expected": sorted(who), "heard": heard}
        all_ok = all_ok and heard == sorted(who)
    bot_ping = sorted(g["bot"] for g in rows if g["body"] == "<@UBOTB> ping from alpha bot")
    inbound["<@UBOTB> ping from alpha bot (bot sender)"] = {"expected": [], "heard": bot_ping}
    all_ok = all_ok and bot_ping == []
    checks["inbound"] = inbound
    checks["inbound_ok"] = all_ok
    checks["each_bot_only_its_server"] = all(
        (g["bot"], g["server"]) in {("alpha", "slack-a"), ("beta", "slack-b")} for g in got
    )
    checks["inbound_total"] = {"delivered": len(rows), "expected": want}

    # Kill -9 slack-a only. slack-b must keep delivering meanwhile; nothing lost or doubled.
    n1 = len(got)
    old = sa.proc
    assert old is not None and sb.proc is not None
    b_pid = sb.proc.pid
    for i in range(5):
        human(base, DM_A, "alice", f"a-before {i}")
        human(base, DM_B, "alice", f"b-before {i}")
    await wait_until(lambda: len(got) >= n1 + 10, 15)
    os.kill(old.pid, signal.SIGKILL)
    killed_at = time.time()
    await wait_until(lambda: not sa.ready.is_set(), 5, step=0.01)
    posted_at: dict[str, float] = {}
    for i in range(10):
        human(base, DM_A, "alice", f"a-down {i}")
        posted_at[f"b-down {i}"] = time.time()
        human(base, DM_B, "alice", f"b-down {i}")
    await wait_until(lambda: sa.ready.is_set() and sa.proc is not old, 60, step=0.02)
    a_back_at = time.time()
    for i in range(5):
        human(base, DM_A, "alice", f"a-after {i}")
        human(base, DM_B, "alice", f"b-after {i}")
    await wait_until(lambda: len(got) >= n1 + 40, 60)
    await asyncio.sleep(2.0)
    burst = got[n1:]
    a_rows = [g["body"] for g in burst if g["bot"] == "alpha"]
    b_rows = [g for g in burst if g["bot"] == "beta"]
    b_down = [g for g in b_rows if g["body"].startswith("b-down")]
    checks["restart_one_server"] = {
        "slack_a_down_secs": round(a_back_at - killed_at, 2),
        "slack_a_respawned": sa.proc is not old,
        "slack_b_same_pid": sb.proc is not None and sb.proc.pid == b_pid and sb.ready.is_set(),
        "alpha": {"delivered": len(a_rows), "unique": len(set(a_rows)), "expected": 20},
        "beta": {
            "delivered": len(b_rows),
            "unique": len({g["body"] for g in b_rows}),
            "expected": 20,
            "b_down_delivered_while_a_down": sum(1 for g in b_down if g["at"] < a_back_at),
            "b_down_max_latency_ms": max(
                (round((g["at"] - posted_at[g["body"]]) * 1000) for g in b_down), default=None
            ),
        },
    }

    # A facade after its server restarted still works; the other was never touched.
    alpha.close()
    alpha, _ = await open_bot(connect + ["--server", "slack-a", "--bot", "alpha"], facade_env)
    checks["restart_one_server"]["alpha_send_after_restart"] = (
        await asyncio.to_thread(
            alpha.call, "send_message", {"conversation": SHARED, "text": "alpha back"}
        )
    )[0]
    checks["restart_one_server"]["beta_send_same_facade"] = (
        await cb("send_message", {"conversation": SHARED, "text": "beta never left"})
    )[0]

    # Tokens: neither facade holds either token; each server holds only its own.
    def holds(pid: int) -> dict[str, bool]:
        blob = proc_text(pid, "environ") + proc_text(pid, "cmdline")
        return {name: t in blob for name, t in tok.items()}

    assert sa.proc is not None and sb.proc is not None
    files = "".join(
        p.read_text(errors="replace")
        for p in state_root.rglob("*")
        if p.is_file() and p.suffix == ".json"
    )
    checks["tokens"] = {
        "facade_alpha_holds": holds(alpha.proc.pid),
        "facade_beta_holds": holds(beta.proc.pid),
        "server_a_holds": holds(sa.proc.pid),
        "server_b_holds": holds(sb.proc.pid),
        "in_key_or_state_files": {name: t in files for name, t in tok.items()},
        "key_file_modes": [
            oct(runtime_file(state_root, s).stat().st_mode & 0o777) for s in ("slack-a", "slack-b")
        ],
    }
    alpha.close()
    beta.close()

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    checks["key_files_removed_on_stop"] = not any(
        runtime_file(state_root, s).exists() for s in ("slack-a", "slack-b")
    )
    srv.shutdown()

    o, x, r, t = (
        checks["outbound"],
        checks["cross_server"],
        checks["restart_one_server"],
        checks["tokens"],
    )
    passed = (
        checks["both_servers_started"]
        and all(v for v in checks["two_processes"].values() if isinstance(v, bool))
        and checks["tools"]["both_model_tools_only"]
        and o["alpha_posts_as_UBOTA"]
        and o["beta_posts_as_UBOTB"]
        and o["alpha_edit_beta_message_refused"][0]
        and o["beta_message_unchanged"]
        and o["alpha_post_in_beta_dm_refused"][0]
        and o["alpha_read_beta_dm_refused"][0]
        and o["nothing_posted_in_beta_dm"]
        and o["alpha_own_dm_ok"]
        and x["facade_alpha_on_slack_b_exit"] == 2
        and x["alpha_key_on_slack_b"]["tools_listed"] == 0
        and not x["alpha_key_on_slack_b"]["send_ok"]
        and x["beta_key_on_slack_a"]["tools_listed"] == 0
        and not x["beta_key_on_slack_a"]["send_ok"]
        and x["cross_key_posted_nothing"]
        and checks["inbound_ok"]
        and checks["each_bot_only_its_server"]
        and r["slack_a_respawned"]
        and r["slack_b_same_pid"]
        and r["alpha"]["delivered"] == r["alpha"]["unique"] == 20
        and r["beta"]["delivered"] == r["beta"]["unique"] == 20
        and r["beta"]["b_down_delivered_while_a_down"] > 0
        and r["alpha_send_after_restart"]
        and r["beta_send_same_facade"]
        and not any(t["facade_alpha_holds"].values())
        and not any(t["facade_beta_holds"].values())
        and t["server_a_holds"] == {"alpha": True, "beta": False}
        and t["server_b_holds"] == {"alpha": False, "beta": True}
        and not any(t["in_key_or_state_files"].values())
        and checks["key_files_removed_on_stop"]
    )
    checks["passed"] = bool(passed)
    (out / "result.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False))
    print(json.dumps(checks, indent=2, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--subscribe", choices=[MENTIONS, ALL_CHANNEL], default=MENTIONS)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(Path(a.out), a.subscribe)))

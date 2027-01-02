"""A Bot's text reply where a Slack message came from goes out with no card; a post
anywhere else on that turn still asks (``channel_host.reply_grant``).

Real: a gateway process from this checkout on a throwaway home and a loopback port,
its channel host and events shim, Kiro Crew's Slack channel server process with
``CHANNEL_REAL=1`` (real-Slack checks, posture gate, Socket Mode feed and the proof
secret its pages are vouched under), the Bot's chat session and the channel facade
it mounts, the approval path and the security log. Replaced: Slack's two addresses
only, the Web API base and the Socket Mode websocket, both a fake on 127.0.0.1
(``slack_loopback_server.py``, ``slack_loopback_socket.py``); and the model, by the
packaged fake ACP backend asking permission as a model does
(``channel_reply_agent.py``).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.testing.wait import wait_until

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO / "scripts" / "channel_slack")]
from fake_slack import serve  # noqa: E402
from slack_loopback_socket import SocketSlack  # noqa: E402

SAME, OTHER, BOT = "C-probe", "C-other", "momo"
_RENAME_PROBE = (
    "import ctypes, os, sys, tempfile\n"
    "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)\n"
    "d = tempfile.mkdtemp(dir=sys.argv[1]); open(d + '/a', 'w').close()\n"
    "os.rename(d + '/a', d + '/b')\n"
)


def _renames_when_not_dumpable(tmp: Path) -> bool:
    """The Slack server turns dumping off before it saves its inbox (``owner.host_secret``);
    some agent sandboxes refuse every rename after that."""
    if sys.platform != "linux":
        return True
    return (
        subprocess.run([sys.executable, "-c", _RENAME_PROBE, str(tmp)], check=False).returncode == 0
    )


pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the fake agent backend is started by a shell script"
)


def _waited(pred: Any) -> bool:
    try:
        wait_until(pred)
    except AssertionError:
        return False
    return True


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize("fabric", [False, True], ids=["fabric-off", "fabric-on"])
@pytest.mark.parametrize("rules", [False, True], ids=["allow_senders", "listen"])
def test_a_reply_where_the_message_came_from_goes_out_and_a_post_elsewhere_asks(
    tmp_path: Path, rules: bool, fabric: bool
) -> None:
    """With *rules*, the Bot's entry holds listening rules (``listen``) and the switch
    is on: a message they delivered carries the reply mark with no sender list."""
    if not _renames_when_not_dumpable(tmp_path):
        pytest.skip("a rename after PR_SET_DUMPABLE=0 is refused here (an agent sandbox)")
    from e2e.test_gateway_boot_matrix import _Client

    from kiro_crew.secrets import SecretVault
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import spawn_feature_gateway

    fake = SocketSlack("xoxb-FAKE-probe")
    srv = serve(fake)
    fake.base = f"http://127.0.0.1:{srv.server_address[1]}"
    probe_log = tmp_path / "agent.jsonl"
    launcher = Path(tempfile.mkdtemp(dir=tmp_path)) / "kiro-backend"
    agent = HERE / "channel_reply_agent.py"
    launcher.write_text(
        f"#!/bin/sh\nPROBE_LOG={shlex.quote(str(probe_log))} PROBE_OTHER={shlex.quote(OTHER)} "
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(agent))} "$@"\n'
    )
    launcher.chmod(0o755)

    grant: dict[str, Any] = {"bot": BOT, "allow_senders": ["alice"]}
    if rules:
        grant = {
            "bot": BOT,
            "allow_senders": [],
            "allow_conversations": [f"listen:{BOT}"],
            "listen": {
                "v": 1,
                "direct_messages": "nobody",
                "channels": [{"channel": SAME, "hear": "all_messages"}],
            },
        }

    def before_spawn(env: dict[str, str], _cwd: Path) -> None:
        home = Path(env["KIROCREW_HOME"])
        cfg = json.loads((home / "config.json").read_text())
        cfg.setdefault("dashboard", {}).setdefault("feature_previews", {}).update(
            {"slack_v2": True, "mcp_events": True, "runtime_fabric": fabric}
        )
        server_env = {
            "CHANNEL_REAL": "1",
            "SLACK_BOT_TOKEN": "secret://probe-bot",
            "SLACK_APP_TOKEN": "secret://probe-app",
            "SLACK_BOT_USER_ID": "UBOT",
        }
        if os.environ.get("PYTHONPATH"):
            server_env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        cfg["channel_servers"] = {
            "enabled": True,
            "servers": {
                "slack": {
                    "channel_type": "slack",
                    "account": "fake",
                    "env": server_env,
                    "command": [
                        sys.executable,
                        "-P",
                        str(HERE / "slack_loopback_server.py"),
                        fake.base + "/api",
                    ],
                    "bots": {BOT: grant},
                }
            },
        }
        if rules:
            cfg["channel_servers"]["slack_listen_rules"] = True
        (home / "config.json").write_text(json.dumps(cfg))
        # The fake checks one token on every call, so both are that one.
        SecretVault(home).set_many_sync({"probe-bot": fake.token, "probe-app": fake.token})

    def posts(conversation: str) -> list[str]:
        with fake.cv:  # the fake runs in this process: read what it stored
            return [
                m["text"]
                for m in fake.messages
                if m["channel"] == conversation and m["user"] == "UBOT"
            ]

    def step(step: str, label: str) -> dict[str, Any] | None:
        return next(
            (r for r in _lines(probe_log) if r["step"] == step and r.get("label") == label), None
        )

    try:
        with spawn_feature_gateway(
            approval="interactive", kas_backend=launcher, before_spawn=before_spawn
        ) as gw:
            home = Path(gw.home)
            seed_placeholder_sign_in(home)
            client = _Client(gw.port, gw.token)
            client.post(
                "/api/agents", {"name": BOT, "kiro_agent": "kirocrew", "approval_mode": "normal"}
            )
            gw = gw.restart()  # the channel entry names the Bot just made: a restart reads both
            seed_placeholder_sign_in(home)
            client = _Client(gw.port, gw.token)
            slot = client.post(f"/api/members/{BOT}/thread", {})["slot_key"]
            assert _waited(fake.connected), "no Socket Mode connection"
            fake.say(SAME, "alice", "hi REPLYPROBE")

            # (a) the reply where the message came from: no card, and Slack has it.
            assert _waited(lambda: step("called", "same")), _lines(probe_log)
            assert step("answer", "same")["allowed"] and step("called", "same")["ok"]
            assert _waited(lambda: "probe reply (same)" in posts(SAME))

            # (c) a post into another conversation on that turn: a card, and nothing sent.
            def card() -> dict[str, Any] | None:
                listed = client.get("/api/chat/slots")
                items = listed if isinstance(listed, list) else listed.get("slots", [])
                info = (
                    next(
                        (i.get("pending_approval_info") for i in items if i.get("key") == slot),
                        None,
                    )
                    or {}
                )
                return info if OTHER in str(info.get("tool_input")) else None

            assert _waited(card), "no card for the post elsewhere"
            assert step("answer", "other") is None and posts(OTHER) == []
            client.post(
                f"/api/chat/slots/{slot}/approve",
                {"action": "rejected", "request_id": str(card()["request_id"])},
            )
            assert _waited(lambda: step("answer", "other"))
            assert step("answer", "other")["allowed"] is False and posts(OTHER) == []

            # (b) the reply's audit row, and only the reply's.
            rows = [
                json.loads(x) for x in (home / "security_events.jsonl").read_text().splitlines()
            ]
            approved = [
                r
                for r in rows
                if r["outcome"] == "auto_approved" and "send_message" in r["operation"]
            ]
            assert [(r["operation"], r["metadata"].get("tier")) for r in approved] == [
                (f"send_message to {SAME}", "channel_reply")
            ]
    finally:
        srv.shutdown()
        fake.shutdown()

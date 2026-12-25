"""Each chat app's channel servers run under their own Feature Preview, and a WeCom
entry on the built-in WeCom's own bot is held back (``channel_host.app_previews``)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import bot_channels
from kiro_crew.channel_host import app_previews
from kiro_crew.channel_host.host import server_dir
from kiro_crew.channel_host.settings import entry_fingerprint, parse_server


def _entry(kind: str, **env: str) -> dict[str, Any]:
    return {
        "command": ["/usr/bin/python3", "-P", "-m", f"kirocrew_channel_{kind}"],
        "env": {"CHANNEL_REAL": "1", **env},
        "account": "momo",
        "channel_type": kind,
        "managed_by": bot_channels.MANAGED_BY,
        "bots": {"momo": {"bot": "Momo", "allow_senders": ["alice"]}},
    }


def _spec(name: str, raw: dict[str, Any]) -> Any:
    spec = parse_server(name, raw)
    assert spec is not None
    return spec


ORCH_OFF = SimpleNamespace(_wecom_enabled=False, _wecom_bot_id="")
ORCH_ON = SimpleNamespace(_wecom_enabled=True, _wecom_bot_id="aib-1")


@pytest.mark.parametrize(
    ("kind", "env", "on", "orch", "why"),
    [
        # Slack follows the host's own switch; WeCom its own.
        ("slack", {}, {"slack_v2"}, ORCH_OFF, ""),
        ("wecom", {"WECOM_BOT_ID": "aib-2"}, {"slack_v2"}, ORCH_OFF, app_previews.PREVIEW_OFF),
        ("slack", {}, {"wecom_v2"}, ORCH_OFF, app_previews.PREVIEW_OFF),
        ("wecom", {"WECOM_BOT_ID": "aib-2"}, {"wecom_v2"}, ORCH_OFF, ""),
        # The built-in WeCom on another bot leaves it be; on the same bot it holds.
        ("wecom", {"WECOM_BOT_ID": "aib-2"}, {"wecom_v2"}, ORCH_ON, ""),
        ("wecom", {"WECOM_BOT_ID": "aib-1"}, {"wecom_v2"}, ORCH_ON, app_previews.BUILTIN_SAME_BOT),
        (
            "wecom",
            {"WECOM_BOT_ID": "aib-1"},
            {"wecom_v2"},
            SimpleNamespace(_wecom_enabled=False, _wecom_bot_id="aib-1"),
            "",
        ),
    ],
)
def test_held_back(kind: str, env: dict[str, str], on: set[str], orch: Any, why: str) -> None:
    spec = _spec(f"{kind}-momo", _entry(kind, **env))
    held = app_previews.held_back([spec], frozenset(on), "slack_v2", orch)
    assert held.get(spec.name, "") == why


def test_the_bots_page_reads_a_held_entry_and_a_takeover(tmp_path: Path) -> None:
    raw = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    servers = {"wecom-momo": raw}
    applied = {"wecom-momo": entry_fingerprint(raw)}
    [row] = bot_channels.connections_for(
        servers,
        "Momo",
        "momo",
        tmp_path,
        applied,
        held={"wecom-momo": app_previews.BUILTIN_SAME_BOT},
    )
    # Held: a restart starts it no more than now, so none is asked for.
    assert row["held"] == app_previews.BUILTIN_SAME_BOT and row["restart_needed"] is False
    assert row["taken_over"] is False and row["has_bot_id"] and row["has_secret"]
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(json.dumps({"state": "taken_over"}), encoding="utf-8")
    [row] = bot_channels.connections_for(servers, "Momo", "momo", tmp_path, applied)
    assert row["taken_over"] is True and row["held"] == ""


def test_a_wecom_save_takes_user_ids_and_no_conversation() -> None:
    parsed = bot_channels.parse_request(
        "wecom",
        {"tokens": {"bot_id": "aib-1", "secret": "s3cret"}, "allow_senders": ["zhangsan"]},
        creating=True,
    )
    entry = bot_channels.build_entry(
        "wecom", "momo", "Momo", parsed, now=1.0, rev="r1", python="/usr/bin/python3"
    )
    assert entry["env"]["WECOM_BOT_ID"].startswith("secret://")
    assert entry["env"]["WECOM_BOT_SECRET"].startswith("secret://")
    assert "allow_conversations" not in entry["bots"]["momo"]
    # One-to-one chats only: no conversation list, no owner id, no "*".
    for body in (
        {"allow_senders": ["zhangsan"], "allow_conversations": ["wrGRP"]},
        {"allow_senders": ["zhangsan"], "owner_id": "zhangsan"},
    ):
        with pytest.raises(bot_channels.ChannelRequestError):
            bot_channels.parse_request("wecom", {"tokens": {}, **body}, creating=False)
    star = bot_channels.parse_request(
        "wecom", {"tokens": {}, "allow_senders": ["*"]}, creating=False
    )
    with pytest.raises(bot_channels.ChannelRequestError, match="channel"):
        bot_channels.build_entry("wecom", "momo", "Momo", star, now=1.0, rev="r2", current=entry)


def test_two_bots_on_one_wecom_bot_are_never_grouped_and_the_second_is_held() -> None:
    from kiro_crew.channel_host.grouping import group_servers

    a = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"))
    b = _spec("wecom-b", _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"))
    run, shared = group_servers([a, b], lambda env: env)
    assert sorted(s.name for s in run) == ["wecom-a", "wecom-b"] and shared == {}
    held = app_previews.held_back([b, a], frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF)
    assert held == {"wecom-b": app_previews.SAME_BOT_TWICE}
    # A save of wecom-a while wecom-b runs: the running Bot keeps its WeCom AI bot.
    held = app_previews.held_back(
        [a, b], frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF, {"wecom-b"}
    )
    assert held == {"wecom-a": app_previews.SAME_BOT_TWICE}


def test_the_bots_page_reads_rejected_credentials(tmp_path: Path) -> None:
    raw = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(
        json.dumps({"state": "credentials_rejected"}), encoding="utf-8"
    )
    [row] = bot_channels.connections_for({"wecom-momo": raw}, "Momo", "momo", tmp_path, {})
    assert row["credentials_rejected"] is True and row["taken_over"] is False


@pytest.mark.parametrize(("member", "gets_proxy"), [("wecom", True), ("slack", False)])
def test_only_the_wecom_server_gets_the_gateway_s_proxy(
    member: str, gets_proxy: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    monkeypatch.setattr(host, "_gate_env", lambda: {})
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("NO_PROXY", "localhost")
    spec = ServerSpec(member, (), {}, "momo", (BotSpec("momo", "", ("alice",)),), member)
    env = host.ServerProcess(spec, tmp_path, dict)._child_env()
    assert ("HTTPS_PROXY" in env and "NO_PROXY" in env) is gets_proxy

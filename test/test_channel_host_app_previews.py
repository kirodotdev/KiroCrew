"""Each chat app's channel servers run under their own Feature Preview, and a WeCom
entry on the built-in WeCom's own bot is held back (``channel_host.app_previews``)."""

from __future__ import annotations

import json
import sys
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
        "command": [sys.executable, "-P", "-m", f"kirocrew_channel_{kind}"],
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
    # Its server runs (it listens and the Bot's key file is there): its word counts.
    from kiro_crew.channel_host.host import runtime_file

    key = runtime_file(tmp_path, "wecom-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    [row] = bot_channels.connections_for(servers, "Momo", "momo", tmp_path, applied)
    assert row["taken_over"] is True and row["held"] == ""


def test_a_wecom_save_takes_user_ids_and_no_conversation() -> None:
    parsed = bot_channels.parse_request(
        "wecom",
        {"tokens": {"bot_id": "aib-1", "secret": "s3cret"}, "allow_senders": ["zhangsan"]},
        creating=True,
    )
    entry = bot_channels.build_entry(
        "wecom", "momo", "Momo", parsed, now=1.0, rev="r1", python=sys.executable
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
    with pytest.raises(bot_channels.ChannelRequestError) as caught:
        bot_channels.build_entry("wecom", "momo", "Momo", star, now=1.0, rev="r2", current=entry)
    assert caught.value.code == "invalid_allow_senders"


def test_two_bots_on_one_wecom_bot_are_never_grouped_and_the_second_is_held() -> None:
    from kiro_crew.channel_host.grouping import group_servers

    a = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"))
    b = _spec("wecom-b", _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"))
    run, shared = group_servers([a, b], lambda env: env)
    assert sorted(s.name for s in run) == ["wecom-a", "wecom-b"] and shared == {}
    held = app_previews.held_back([b, a], frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF)
    assert held == {"wecom-b": app_previews.SAME_BOT_TWICE}
    # A save of wecom-a while wecom-b runs on it: the running Bot keeps its WeCom AI bot.
    held = app_previews.held_back(
        [a, b], frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF, {"wecom-b": b}
    )
    assert held == {"wecom-a": app_previews.SAME_BOT_TWICE}
    # Both run, each on its own bot, and wecom-a is saved onto wecom-z's bot: the one
    # that runs on that bot id keeps it, whatever the names' order.
    a_runs = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="aib-2", WECOM_BOT_SECRET="secret://s"))
    z = _spec("wecom-z", _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"))
    held = app_previews.held_back(
        [a, z], frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF, {"wecom-a": a_runs, "wecom-z": z}
    )
    assert held == {"wecom-a": app_previews.SAME_BOT_TWICE}


def test_a_vault_edit_never_frees_the_bot_id_a_running_server_started_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # wecom-a started on aib-1; its stored Bot ID now reads aib-2, and its spec (the
    # reference) is unchanged, so it still runs on aib-1. wecom-b saved onto aib-1 waits.
    reads = {"secret://a-id": "aib-2", "secret://b-id": "aib-1"}
    monkeypatch.setattr(
        app_previews, "entry_bot_id", lambda env: reads.get(env["WECOM_BOT_ID"], "")
    )
    a = _spec(
        "wecom-a", _entry("wecom", WECOM_BOT_ID="secret://a-id", WECOM_BOT_SECRET="secret://s")
    )
    b = _spec(
        "wecom-b", _entry("wecom", WECOM_BOT_ID="secret://b-id", WECOM_BOT_SECRET="secret://s")
    )
    on = frozenset({"wecom_v2"})
    holders: dict[str, str] = {}
    held = app_previews.held_back(
        [a, b], on, "slack_v2", ORCH_OFF, {"wecom-a": a}, holders, {"wecom-a": "aib-1"}
    )
    assert held == {"wecom-b": app_previews.SAME_BOT_TWICE} and holders == {"wecom-b": "wecom-a"}
    # Read fresh, as before, it looked free.
    assert app_previews.held_back([a, b], on, "slack_v2", ORCH_OFF, {"wecom-a": a}) == {}


def test_a_running_entry_whose_stored_bot_id_is_now_the_built_in_one_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Started on aib-2; its stored Bot ID now reads the built-in's: its next start
    # would sign the built-in out, so a named restart gets the built-in's reason.
    monkeypatch.setattr(app_previews, "entry_bot_id", lambda env: "aib-1")
    a = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="secret://a", WECOM_BOT_SECRET="secret://s"))
    held = app_previews.held_back(
        [a],
        frozenset({"wecom_v2"}),
        "slack_v2",
        ORCH_ON,
        {"wecom-a": a},
        None,
        {"wecom-a": "aib-2"},
    )
    assert held == {"wecom-a": app_previews.BUILTIN_SAME_BOT}


def test_the_bots_page_reads_rejected_credentials(tmp_path: Path) -> None:
    raw = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(
        json.dumps({"state": "credentials_rejected"}), encoding="utf-8"
    )
    # Not the entry the host applied, or not running: a status file says nothing.
    [row] = bot_channels.connections_for({"wecom-momo": raw}, "Momo", "momo", tmp_path, {})
    assert row["credentials_rejected"] is False and row["restart_needed"] is True
    applied = {"wecom-momo": entry_fingerprint(raw)}
    [row] = bot_channels.connections_for(
        {"wecom-momo": raw}, "Momo", "momo", tmp_path, applied, listening=lambda name: False
    )
    assert row["credentials_rejected"] is False
    # Applied and running: the server's own word counts.
    from kiro_crew.channel_host.host import runtime_file

    key = runtime_file(tmp_path, "wecom-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    [row] = bot_channels.connections_for(
        {"wecom-momo": raw}, "Momo", "momo", tmp_path, applied, listening=lambda name: True
    )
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


def test_a_start_or_respawn_on_a_bot_id_another_server_started_on_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from kiro_crew.channel_host import host
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    monkeypatch.setattr(host, "_gate_env", lambda: {})

    def spec(name: str) -> ServerSpec:
        return ServerSpec(
            name, (), {"WECOM_BOT_ID": "aib-1"}, "default", (BotSpec(name, "", ()),), "wecom"
        )

    channel = host.ChannelHost([spec("wecom-a"), spec("wecom-b")], tmp_path, None, dict)
    a, b = channel.servers
    a.signed_in_as = "aib-1"
    assert channel.signed_in() == {"wecom-a": "aib-1"}
    with pytest.raises(OSError, match="wecom-a runs on the same WeCom Bot ID"):
        asyncio.run(b._start())
    assert b.signed_in_as == "" and channel.bot_id_holder("wecom-a", "aib-1") == ""
    # Removed but not reaped yet: the id stays wecom-a's till then.
    channel.servers.remove(a)
    channel._stopping.append(a)
    assert channel.bot_id_holder("wecom-b", "aib-1") == "wecom-a"
    # The built-in WeCom channel on that id holds it too, at every start.
    builtin = host.ChannelHost(
        [spec("wecom-b")],
        tmp_path,
        None,
        dict,
        bot_id_outside=lambda bot_id: "the built-in WeCom channel" if bot_id == "aib-1" else "",
    )
    with pytest.raises(OSError, match="the built-in WeCom channel runs on the same"):
        asyncio.run(builtin.servers[0]._start())


def test_a_bot_id_is_free_again_once_its_child_is_gone_or_never_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from kiro_crew.channel_host import host
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

    spec = ServerSpec(
        "wecom-a", (), {"WECOM_BOT_ID": "aib-1"}, "default", (BotSpec("a", "", ()),), "wecom"
    )
    server = host.ServerProcess(spec, tmp_path, dict)
    seen: list[str] = []

    async def start(self: Any) -> Any:
        # Resolved and reserved, then the launch fails.
        self.signed_in_as = "aib-1"
        raise OSError("spawn failed")

    async def stop(self: Any, delay: float) -> None:
        seen.append(self.signed_in_as)
        raise asyncio.CancelledError

    monkeypatch.setattr(host.ServerProcess, "_start", start)
    monkeypatch.setattr(host.ServerProcess, "_pause", stop)
    monkeypatch.setattr(host.ServerProcess, "_drop_key_files", lambda self: None)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(server.run())
    assert seen == [""] and server.signed_in_as == ""


def test_a_save_names_the_entry_that_already_uses_a_wecom_bot_id() -> None:
    servers = {
        "wecom-z": _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s"),
        "slack-x": _entry("slack"),
    }
    assert app_previews.wecom_bot_user(servers, "aib-1", "wecom-a") == "wecom-z"
    # Its own entry, another id, and an empty id use nothing.
    assert app_previews.wecom_bot_user(servers, "aib-1", "wecom-z") == ""
    assert app_previews.wecom_bot_user(servers, "aib-2", "wecom-a") == ""
    assert app_previews.wecom_bot_user(servers, "", "wecom-a") == ""
    # A hand-written entry named "wecom" with no channel_type runs as WeCom too.
    bare = _entry("wecom", WECOM_BOT_ID="aib-3")
    del bare["channel_type"]
    assert app_previews.wecom_bot_user({"wecom": bare}, "aib-3", "wecom-a") == "wecom"


def test_the_save_asks_under_the_config_lock_against_the_entries_as_they_are() -> None:
    # Another save took the bot id after this one read the config: refused all the same.
    from kiro_crew.config.loader_config import KiroCrewConfig
    from kiro_crew.dashboard.handlers.bot_channels import _mutate_entry

    taken = _entry("wecom", WECOM_BOT_ID="aib-1")
    taken["bots"] = {"kiki": {"bot": "Kiki", "allow_senders": ["bob"]}}
    mutate = _mutate_entry(
        "wecom",
        "momo",
        lambda current: _entry("wecom", WECOM_BOT_ID="aib-1"),
        KiroCrewConfig(),
        creating=True,
        wecom_bot_id="aib-1",
    )
    with pytest.raises(bot_channels.ChannelRequestError) as refused:
        mutate({"channel_servers": {"servers": {"wecom-other": taken}}})
    assert refused.value.code == app_previews.SAME_BOT_TWICE
    # It names the Bot that has the bot id, for the dialog's words.
    assert refused.value.detail == {"refused_bot": "Kiki"}
    # A hand-written entry with an unreadable bots map: still the refusal, not a crash.
    taken["bots"] = ["not", "a", "map"]
    with pytest.raises(bot_channels.ChannelRequestError) as refused:
        mutate({"channel_servers": {"servers": {"wecom-other": taken}}})
    assert refused.value.detail == {"refused_bot": "wecom-other"}


def test_a_slack_entry_never_reads_a_wecom_status_left_under_its_name(tmp_path: Path) -> None:
    from kiro_crew.channel_host.host import runtime_file

    raw = _entry("slack")
    folder = server_dir(tmp_path, "slack-momo")
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(json.dumps({"state": "taken_over"}), encoding="utf-8")
    key = runtime_file(tmp_path, "slack-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    applied = {"slack-momo": entry_fingerprint(raw)}
    [row] = bot_channels.connections_for({"slack-momo": raw}, "Momo", "momo", tmp_path, applied)
    assert row["taken_over"] is False


def test_a_wecom_bot_may_be_saved_hearing_nobody_and_a_slack_bot_may_not() -> None:
    # An owner who does not know their WeCom id saves none, then messages the bot.
    parsed = bot_channels.parse_request(
        "wecom",
        {"tokens": {"bot_id": "aib-1", "secret": "s3cret"}, "allow_senders": []},
        creating=True,
    )
    entry = bot_channels.build_entry(
        "wecom", "momo", "Momo", parsed, now=1.0, rev="r1", python=sys.executable
    )
    assert entry["bots"]["momo"]["allow_senders"] == []
    # The host runs it: it hears nobody.
    assert _spec("wecom-momo", entry).bots[0].allow_senders == ()
    with pytest.raises(bot_channels.ChannelRequestError) as refused:
        bot_channels.parse_request("slack", {"tokens": {}, "allow_senders": []}, creating=False)
    assert refused.value.code == "missing_allow_senders"


def test_the_bots_page_names_the_senders_a_running_wecom_server_refused(tmp_path: Path) -> None:
    from kiro_crew.channel_host.host import runtime_file

    raw = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    applied = {"wecom-momo": entry_fingerprint(raw)}
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    # The file is the server's: only ids of WeCom's shape, not listed, at most five.
    ids = ["a1", "alice", "not an id", 7, "x" * 65, "a1", "b2", "c3", "d4", "e5", "f6"]
    rows = [{"id": i, "at": 100.0 + n} for n, i in enumerate(ids)] + [{"id": "g7"}, "h8"]
    (folder / "status.json").write_text(
        json.dumps({"state": "", "refused_senders": rows}), encoding="utf-8"
    )
    [row] = bot_channels.connections_for({"wecom-momo": raw}, "Momo", "momo", tmp_path, applied)
    # Not running: an earlier run's file says nothing.
    assert row["refused_senders"] == []
    key = runtime_file(tmp_path, "wecom-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    [row] = bot_channels.connections_for(
        {"wecom-momo": raw}, "Momo", "momo", tmp_path, applied, listening=lambda name: True
    )
    assert [(r["id"], r["at"]) for r in row["refused_senders"]] == [
        ("b2", 106.0),
        ("c3", 107.0),
        ("d4", 108.0),
        ("e5", 109.0),
        ("f6", 110.0),
    ]
    assert row["credentials_rejected"] is False and row["taken_over"] is False


def test_an_edit_adds_and_removes_against_the_list_as_it_is_now() -> None:
    # A list saved from another tab since the dialog opened: bob was removed there,
    # dave added. The edit names only what this dialog changed.
    current = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    current["bots"]["momo"]["allow_senders"] = ["alice", "dave"]
    edit = bot_channels.parse_request(
        "wecom",
        {"tokens": {}, "add_senders": ["carol"], "remove_senders": ["alice"]},
        creating=False,
    )
    entry = bot_channels.build_entry(
        "wecom", "momo", "Momo", edit, now=1.0, rev="r2", current=current
    )
    assert entry["bots"]["momo"]["allow_senders"] == ["dave", "carol"]
    # An edit that changes no sender keeps the stored list as it is.
    keep = bot_channels.parse_request("wecom", {"tokens": {}}, creating=False)
    entry = bot_channels.build_entry(
        "wecom", "momo", "Momo", keep, now=1.0, rev="r3", current=current
    )
    assert entry["bots"]["momo"]["allow_senders"] == ["alice", "dave"]
    # A create still names its whole list.
    with pytest.raises(bot_channels.ChannelRequestError):
        bot_channels.parse_request(
            "wecom", {"tokens": {"bot_id": "b", "secret": "s"}}, creating=True
        )


def test_a_row_held_for_a_bot_id_in_use_names_the_bot_that_has_it(tmp_path: Path) -> None:
    mine = _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s")
    theirs = _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s")
    theirs["bots"] = {"kiki": {"bot": "Kiki", "allow_senders": ["bob"]}}
    servers = {"wecom-momo": mine, "wecom-kiki": theirs}
    applied = {name: entry_fingerprint(raw) for name, raw in servers.items()}
    [row] = bot_channels.connections_for(
        servers,
        "Momo",
        "momo",
        tmp_path,
        applied,
        held={"wecom-momo": app_previews.SAME_BOT_TWICE},
        held_by={"wecom-momo": "wecom-kiki"},
    )
    assert row["held"] == app_previews.SAME_BOT_TWICE and row["held_by"] == "Kiki"


def test_concurrent_removals_never_leave_a_slack_bot_hearing_nobody() -> None:
    current = _entry("slack", SLACK_BOT_TOKEN="secret://a", SLACK_APP_TOKEN="secret://b")
    current["bots"]["momo"]["allow_senders"] = ["U0BOB1"]
    edit = bot_channels.parse_request(
        "slack", {"tokens": {}, "remove_senders": ["U0BOB1"]}, creating=False
    )
    with pytest.raises(bot_channels.ChannelRequestError) as refused:
        bot_channels.build_entry("slack", "momo", "Momo", edit, now=1.0, rev="r", current=current)
    assert refused.value.code == "missing_allow_senders"


def test_the_host_names_the_entry_that_has_the_bot_id(tmp_path: Path) -> None:
    def wecom(bot: str) -> dict[str, Any]:
        raw = _entry("wecom", WECOM_BOT_ID="aib-1", WECOM_BOT_SECRET="secret://s")
        raw["bots"] = {bot.lower(): {"bot": bot, "allow_senders": ["bob"]}}
        return raw

    # Zed runs on the id; Ann and Bea, both saved on it, are held and named after Zed.
    servers = {"wecom-ann": wecom("Ann"), "wecom-bea": wecom("Bea"), "wecom-zed": wecom("Zed")}
    specs = [_spec(n, raw) for n, raw in servers.items()]
    holders: dict[str, str] = {}
    held = app_previews.held_back(
        specs, frozenset({"wecom_v2"}), "slack_v2", ORCH_OFF, {"wecom-zed": specs[2]}, holders
    )
    assert held == {n: app_previews.SAME_BOT_TWICE for n in ("wecom-ann", "wecom-bea")}
    assert holders == {"wecom-ann": "wecom-zed", "wecom-bea": "wecom-zed"}
    servers["wecom-ann"]["bots"] = {"momo": {"bot": "Momo", "allow_senders": ["bob"]}}
    applied = {name: entry_fingerprint(raw) for name, raw in servers.items()}
    [row] = bot_channels.connections_for(
        servers, "Momo", "momo", tmp_path, applied, held=held, held_by=holders
    )
    assert row["held_by"] == "Zed"
    # A hand-written entry with an unreadable bots map is named by its entry.
    servers["wecom-zed"]["bots"] = ["not", "a", "map"]
    [row] = bot_channels.connections_for(
        servers, "Momo", "momo", tmp_path, applied, held=held, held_by=holders
    )
    assert row["held_by"] == "wecom-zed"


def test_a_named_restart_holds_a_wecom_server_on_a_bot_id_a_kept_one_runs_on() -> None:
    from kiro_crew.channel_host.boot import _takes_kept_bot_id

    a_old = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="aib-x"))
    b_new = _spec("wecom-b", _entry("wecom", WECOM_BOT_ID="aib-x"))
    slack = _spec("slack-c", _entry("slack"))
    # Only B restarts; A keeps running on X, so B waits.
    wanted = {"wecom-a": a_old, "wecom-b": b_new, "slack-c": slack}
    assert _takes_kept_bot_id(wanted, frozenset({"wecom-b"}), {}) == {"wecom-b": "wecom-a"}
    # Both restart together: the host's own check (held_back) decides then.
    assert _takes_kept_bot_id(wanted, frozenset({"wecom-a", "wecom-b"}), {}) == {}
    # A's stored Bot ID now reads Y, but A started on X and still runs on it.
    a_now = _spec("wecom-a", _entry("wecom", WECOM_BOT_ID="aib-y"))
    wanted = {"wecom-a": a_now, "wecom-b": b_new}
    assert _takes_kept_bot_id(wanted, frozenset({"wecom-b"}), {}) == {}
    assert _takes_kept_bot_id(wanted, frozenset({"wecom-b"}), {"wecom-a": "aib-x"}) == {
        "wecom-b": "wecom-a"
    }


@pytest.mark.parametrize(
    ("state", "flag"),
    [
        ("connecting", "connecting"),
        ("inbox_unreadable", "inbox_unreadable"),
        ("bot_id_changed", "bot_id_changed"),
        # No status, or one that cannot be read, proves no sign-in: not "Connected".
        (None, "connecting"),
        ("{not json", "connecting"),
    ],
)
def test_the_bots_page_reads_connecting_and_an_unreadable_inbox(
    state: str | None, flag: str, tmp_path: Path
) -> None:
    from kiro_crew.channel_host.host import runtime_file

    raw = _entry("wecom", WECOM_BOT_ID="secret://x", WECOM_BOT_SECRET="secret://y")
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    if state is not None:
        body = state if state.startswith("{") else json.dumps({"state": state})
        (folder / "status.json").write_text(body, encoding="utf-8")
    key = runtime_file(tmp_path, "wecom-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    applied = {"wecom-momo": entry_fingerprint(raw)}
    [row] = bot_channels.connections_for(
        {"wecom-momo": raw}, "Momo", "momo", tmp_path, applied, listening=lambda name: True
    )
    assert row[flag] is True and row["credentials_rejected"] is False


def test_another_bot_id_is_another_entry_and_coming_back_finds_the_old_one() -> None:
    from kiro_crew.config.loader_config import KiroCrewConfig
    from kiro_crew.dashboard.handlers.bot_channels import _mutate_entry

    def save(data: dict[str, Any], bot_id: str, creating: bool) -> dict[str, Any]:
        servers = (data.get("channel_servers") or {}).get("servers") or {}

        def build(current: object) -> dict[str, Any]:
            raw = _entry("wecom", WECOM_BOT_ID=f"secret://{bot_id}")
            if isinstance(current, dict):
                raw["bots"] = current["bots"]  # an edit keeps the senders
            return raw

        mutate = _mutate_entry(
            "wecom",
            "momo",
            build,
            KiroCrewConfig(),
            creating=creating,
            wecom_bot_id=bot_id,
            seen=bot_channels.own_entry(servers, "wecom", "momo"),
        )
        return mutate(data)

    x, y = bot_channels.entry_name("wecom", "momo", "aib-x"), bot_channels.entry_name(
        "wecom", "momo", "aib-y"
    )
    assert x != y and x.startswith("wecom-momo-")
    data = save({}, "aib-x", creating=True)
    assert list(data["channel_servers"]["servers"]) == [x]
    data["channel_servers"]["servers"][x]["bots"]["momo"]["allow_senders"] = ["bob"]
    # A new Bot ID replaces the entry with a new one: its own state folder and cursor.
    data = save(data, "aib-y", creating=False)
    assert list(data["channel_servers"]["servers"]) == [y]
    assert data["channel_servers"]["servers"][y]["bots"]["momo"]["allow_senders"] == ["bob"]
    # Back on X: the name, and so the state folder and cursor, are X's own again.
    data = save(data, "aib-x", creating=False)
    assert list(data["channel_servers"]["servers"]) == [x]
    # Removing finds the entry whatever its Bot ID.
    gone = _mutate_entry("wecom", "momo", None, KiroCrewConfig(), creating=False, seen=x)(data)
    assert gone["channel_servers"]["servers"] == {}
    # Slack keeps one name per Bot.
    assert bot_channels.entry_name("slack", "momo") == "slack-momo"


def test_an_entry_is_the_bot_s_by_its_grant_never_by_a_name_that_looks_alike() -> None:
    other = _entry("slack")
    other["bots"] = {"ops-deadbeef": {"bot": "Ops2", "allow_senders": ["U0A1"]}}
    servers = {"slack-ops-deadbeef": other}
    # Bot "ops" has no Slack entry, though another Bot's name starts like its own.
    assert bot_channels.own_entry(servers, "slack", "ops") == ""
    assert bot_channels.own_entry(servers, "slack", "ops-deadbeef") == "slack-ops-deadbeef"


def test_a_long_bot_name_still_gets_an_entry_per_bot_id() -> None:
    from kiro_crew.channel_host.settings import valid_name

    slug = "b" * 55
    a = bot_channels.entry_name("wecom", slug, "aib-a")
    b = bot_channels.entry_name("wecom", slug, "aib-b")
    assert valid_name(a) and valid_name(b) and a != b

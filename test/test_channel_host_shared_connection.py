"""Bots on one Slack app share one connection, and each conversation goes to one Bot.

A chat app hands each event to one of an app's connections, so two entries on the
same tokens each miss what the other got. The host runs them as one server. The
chat app here is a stand-in that deals each event to one connection in turn;
every gateway call, child process and policy gate is a stand-in too.
Spec: channel-host.md.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from channel_shared_connection_helpers import (
    DIRECT,
    MOMO_CHANNEL,
    NANA_CHANNEL,
    TOKENS,
    VAULT,
    entry,
    resolve,
)

from kiro_crew.channel_host import boot, deliver, host
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until


def _session(bot: str) -> str:
    return f"dashboard:chat-1-{bot}"


def _event(conversation: str, *, user: str = "U1", event_id: str = "") -> dict[str, Any]:
    return {
        "eventId": event_id or f"slack:app:{conversation}",
        "name": "message.received",
        "cursor": "1",
        # As the events shim sets it for a page the running server vouched for.
        "vouched": lambda: True,
        "data": {
            "channel_type": "slack",
            "conversation_id": conversation,
            "thread_id": "",
            "message_id": "m1",
            "user_id": user,
            "kind": "message",
            "sender_is_bot": "false",
            "live": "true",
            "text": "hello",
        },
    }


def _cfg(servers: dict[str, Any]) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = copy.deepcopy(servers)
    return cfg


@asynccontextmanager
async def _running(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    servers: dict[str, Any],
    permitted: Callable[[str], bool] = lambda member: True,
    *,
    start_cfg: KiroCrewConfig | None = None,
    **orch_fields: Any,
) -> AsyncIterator[SimpleNamespace]:
    """The gateway's start for *servers*, with a host that only parks.

    ``servers()`` is what the host runs now, ``deliver`` and ``stop`` its gates,
    ``delivered`` each ``(session, trusted)`` a message reached, ``save`` writes
    the entries the next ``boot.apply_config`` reads.
    """
    captured: dict[str, Any] = {}
    release = asyncio.Event()
    run: dict[str, Any] = {}

    class FakeHost:
        def signed_in(self) -> dict[str, str]:
            return {}

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["args"] = args
            run.update({spec.name: spec for spec in args[0]})

        async def run(self) -> None:
            await release.wait()

        async def stop_shims(self, name: str) -> None:
            pass

        async def apply_server(self, name: str, spec: Any) -> None:
            run.pop(name, None)
            if spec is not None:
                run[name] = spec

        def server(self, name: str) -> None:
            return None

    delivered: list[tuple[str, bool]] = []
    stopped: list[str] = []

    async def deliver_to_session(
        get_state: Any, session_key: str, text: str, *args: Any, **kwargs: Any
    ) -> bool:
        delivered.append((session_key, bool(kwargs.get("trusted"))))
        return True

    async def stop_session(get_state: Any, session_key: str) -> None:
        stopped.append(session_key)

    saved = {"cfg": _cfg(servers)}
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.secret_uri.resolve_secret_uris",
        lambda env, home, subject: (resolve(env), set()),
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted",
        lambda member, conversation: True,
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_grant._bot_chat_session",
        lambda cfg, crew_bot: (
            _session(crew_bot.lower()) if crew_bot in {"Momo", "Nana", "Pipi"} else None
        ),
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(deliver, "stop_session", stop_session)
    monkeypatch.setattr(deliver, "event_text", lambda *args, **kwargs: "text")
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: saved["cfg"])
    orch = SimpleNamespace(
        _cfg=start_cfg or _cfg(servers),
        _channel_host_task=None,
        dashboard_state=None,
        **orch_fields,
    )
    await boot.start_channel_host(orch, permitted)
    try:
        yield SimpleNamespace(
            servers=lambda: sorted(run.values(), key=lambda spec: spec.name),
            deliver=captured["args"][2],
            resolve_env=captured["args"][3],
            stop=captured["args"][6],
            delivered=delivered,
            stopped=stopped,
            save=lambda new: saved.update(cfg=_cfg(new)),
        )
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


async def _dealt(gates: SimpleNamespace, events: list[dict[str, Any]]) -> None:
    """Hand *events* out as the chat app does: each to one connection of the app, in
    turn. The connection's server then offers it to each of its bots."""
    connections = gates.servers()
    for at, event in enumerate(events):
        connection = connections[at % len(connections)]
        for bot in connection.bots:
            await gates.deliver(connection.name, bot.name, bot.session, event)


def _together() -> dict[str, Any]:
    """The owner's case: two Bots, one Slack app's tokens in each, one channel each."""
    return {
        "slack-momo": entry("momo", [MOMO_CHANNEL]),
        "slack-nana": entry("nana", [NANA_CHANNEL]),
    }


def _apart() -> dict[str, Any]:
    return {**_together(), "slack-nana": entry("nana", [NANA_CHANNEL], tokens="other")}


class TestTwoBotsOnOneSlackApp:
    @pytest.mark.asyncio
    async def test_issue_56833_connect_by_entry_name_fails_while_grouped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # https://github.com/kirodotdev/KiroCrew/issues/56833
        from kiro_crew.channel_host import connect

        served: list[str] = []

        def serve(url: str, *args: Any) -> int:
            served.append(url)
            return 0

        monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path)
        monkeypatch.setattr(connect, "_serve", serve)
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            key = host.runtime_file(root, shared.name, "momo")
            key.parent.mkdir(parents=True, exist_ok=True)
            key.write_text(
                json.dumps({"url": "http://127.0.0.1:1/mcp", "key": ""}), encoding="utf-8"
            )
            assert not host.runtime_file(root, "slack-momo", "momo").exists()
            assert connect.connect("slack-momo", "momo") == 2
            assert served == []
            assert connect.connect(shared.name, "momo") == 0
            assert served == ["http://127.0.0.1:1/mcp"]

    @pytest.mark.asyncio
    async def test_old_shared_server_checks_every_member_until_it_stops(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            gates.save(_apart())
            checked = []

            async def stop_shims(name: str) -> None:
                if name != shared.name:
                    return
                # The read already split the group, but its old server can retry.
                assert shared in gates.servers()
                assert await asyncio.to_thread(gates.resolve_env, shared.env) == resolve(shared.env)
                with monkeypatch.context() as changed:
                    changed.setitem(VAULT, "nana-bot", VAULT["other-bot"])
                    with pytest.raises(
                        ValueError,
                        match="^Shared channel server credentials changed; start refused$",
                    ):
                        await asyncio.to_thread(gates.resolve_env, shared.env)
                checked.append(name)

            monkeypatch.setattr(host.ChannelHost, "stop_shims", lambda self, name: stop_shims(name))
            await boot.apply_config()
            assert checked == [shared.name]
            assert all(not s.shared for s in gates.servers())

    @pytest.mark.asyncio
    async def test_shared_respawn_uses_resaved_second_bots_references(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = _together()
        async with _running(monkeypatch, tmp_path, servers) as gates:
            (shared,) = gates.servers()
            process = host.ServerProcess(shared, tmp_path, gates.resolve_env)
            before = await asyncio.to_thread(process._child_env)
            for kind in ("bot", "app"):
                monkeypatch.setitem(VAULT, f"resaved-{kind}", VAULT[f"nana-{kind}"])
            servers["slack-nana"] = entry("nana", [NANA_CHANNEL], tokens="resaved")
            gates.save(servers)
            for kind in ("bot", "app"):
                monkeypatch.delitem(VAULT, f"nana-{kind}")
            assert await boot.apply_config() == []
            assert gates.servers()[0] is shared
            # A respawn builds its environment from the unchanged running spec.
            after = await asyncio.to_thread(process._child_env)
            for key in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"):
                assert after[key] == before[key]
            # Both members' current references still gate that start.
            for member in ("momo", "resaved"):
                with monkeypatch.context() as changed:
                    changed.setitem(VAULT, f"{member}-bot", VAULT["other-bot"])
                    with pytest.raises(
                        ValueError,
                        match="^Shared channel server credentials changed; start refused$",
                    ):
                        process._child_env()

    @pytest.mark.asyncio
    async def test_a_shared_spec_without_member_checks_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from dataclasses import replace

        monkeypatch.setattr(boot, "_shares_one_app", lambda orch: False)
        monkeypatch.setattr(
            "kiro_crew.channel_host.bot_grant.resolve_grants",
            lambda specs, cfg: [replace(s, shared=True) for s in specs],
        )
        async with _running(
            monkeypatch, tmp_path, {"slack-momo": entry("momo", [MOMO_CHANNEL])}
        ) as gates:
            (shared,) = gates.servers()
            with pytest.raises(
                ValueError, match="^Shared channel server credentials changed; start refused$"
            ):
                await asyncio.to_thread(gates.resolve_env, shared.env)

    @pytest.mark.asyncio
    async def test_regrouping_a_denied_standalone_does_not_wait_for_its_removed_server(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        policy = {"allowed": True}
        async with _running(
            monkeypatch, tmp_path, _apart(), permitted=lambda member: policy["allowed"]
        ) as gates:
            policy["allowed"] = False
            gates.save(_together())
            assert await boot.apply_config(["slack-momo"]) == ["slack-momo", "slack-nana"]
            assert gates.servers() == []
            assert {"slack-momo", "slack-nana"} <= boot.config_denied()
            shared = boot.config_shared()["slack-momo"]["server"]
            assert shared in boot.config_denied()

    @pytest.mark.asyncio
    async def test_restart_applies_a_change_in_suppressed_idle_entries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = _apart()
        servers["slack-nana"]["bots"] = {}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            servers["slack-momo"] = entry("momo", [MOMO_CHANNEL], tokens="other")
            gates.save(servers)
            assert await boot.apply_config(["slack-momo"]) == ["slack-momo", "slack-nana"]
            assert [s.name for s in gates.servers()] == ["slack-momo"]
            assert boot.config_shared() == {}
            servers["slack-momo"] = entry("momo", [MOMO_CHANNEL])
            gates.save(servers)
            assert await boot.apply_config(["slack-momo"]) == ["slack-momo", "slack-nana"]
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]

    @pytest.mark.asyncio
    async def test_standalone_environment_does_not_inherit_shared_credential_checks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {**_together(), "slack-pipi": entry("pipi", ["C0PIPI"], tokens="momo")}
        servers["slack-pipi"]["command"].append("--standalone")
        async with _running(monkeypatch, tmp_path, servers) as gates:
            alone = next(s for s in gates.servers() if s.name == "slack-pipi")
            shared = next(s for s in gates.servers() if s.shared)
            assert alone.env == shared.env
            # An unrelated restart must retain the untouched shared server's check.
            assert await boot.apply_config(["slack-pipi"]) == ["slack-pipi"]
            monkeypatch.setitem(VAULT, "nana-bot", VAULT["other-bot"])
            assert await asyncio.to_thread(gates.resolve_env, alone.env) == resolve(alone.env)
            with pytest.raises(ValueError, match="Shared channel server credentials changed"):
                await asyncio.to_thread(gates.resolve_env, shared.env)
            await async_wait_until(
                lambda: all(not s.shared for s in gates.servers()),
                describe=lambda: [(s.name, s.shared) for s in gates.servers()],
            )

    @pytest.mark.asyncio
    async def test_restart_joins_entries_after_their_credentials_become_equal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for kind in ("bot", "app"):
            monkeypatch.setitem(VAULT, f"nana-{kind}", VAULT[f"other-{kind}"])
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            assert len(gates.servers()) == 2
            for kind in ("bot", "app"):
                monkeypatch.setitem(VAULT, f"nana-{kind}", VAULT[f"momo-{kind}"])
            await boot.apply_config(["slack-nana"])
            (server,) = gates.servers()
            assert server.shared and {b.name for b in server.bots} == {"momo", "nana"}

    @pytest.mark.asyncio
    async def test_unrelated_restart_applies_a_waiting_group_split(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(VAULT, "third-bot", "xoxb-third-app-bot-value")
        monkeypatch.setitem(VAULT, "third-app", "xapp-third-app-app-value")
        servers = {**_together(), "slack-pipi": entry("pipi", ["C0PIPI"], tokens="third")}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            shared = next(s for s in gates.servers() if s.shared)
            # A hand edit moves Nana to another app without applying the config.
            servers["slack-nana"] = entry("nana", [NANA_CHANNEL], tokens="other")
            gates.save(servers)
            touched = await boot.apply_config(["slack-pipi"])
            assert touched == sorted([shared.name, *servers])
            assert [(s.name, s.shared) for s in gates.servers()] == [
                ("slack-momo", False),
                ("slack-nana", False),
                ("slack-pipi", False),
            ]
            assert boot.config_shared() == {}
            momo, nana, _ = gates.servers()
            assert resolve(momo.env)["SLACK_APP_TOKEN"] == VAULT["momo-app"]
            assert resolve(nana.env)["SLACK_APP_TOKEN"] == VAULT["other-app"]
            assert await boot.apply_config(["slack-momo"]) == ["slack-momo"]
            assert (
                sum(resolve(s.env)["SLACK_APP_TOKEN"] == VAULT["momo-app"] for s in gates.servers())
                == 1
            )

    @pytest.mark.asyncio
    async def test_unrelated_restart_applies_changed_shared_environment_references(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.channel_host.settings import entry_fingerprint

        servers = {**_together(), "slack-pipi": entry("pipi", ["C0PIPI"], tokens="other")}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            before = copy.deepcopy(boot.config_shared())
            shared = next(s for s in gates.servers() if s.shared)
            # The new references resolve to the same values: the rows stay equal,
            # but the shared start must check the references it actually runs.
            servers["slack-momo"] = entry("momo", [MOMO_CHANNEL], tokens="nana")
            gates.save(servers)
            assert await boot.apply_config(["slack-pipi"]) == sorted([shared.name, "slack-pipi"])
            assert boot.config_shared() == before
            shared = next(s for s in gates.servers() if s.shared)
            assert shared.env == servers["slack-momo"]["env"]
            assert boot.config_applied()["slack-momo"] == entry_fingerprint(servers["slack-momo"])
            monkeypatch.setitem(VAULT, "nana-bot", VAULT["other-bot"])
            assert await asyncio.to_thread(gates.resolve_env, shared.env) == resolve(shared.env)

    @pytest.mark.asyncio
    async def test_unrelated_restart_with_an_unresolved_reference_keeps_saved_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {**_together(), "slack-pipi": entry("pipi", ["C0PIPI"], tokens="other")}
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, servers) as gates:
            shared = next(s for s in gates.servers() if s.shared)
            saved_state = _seed(root, shared.name)
            monkeypatch.delitem(VAULT, "nana-bot")
            assert await boot.apply_config(["slack-pipi"]) == sorted([shared.name, *servers])
            assert [(s.name, s.shared) for s in gates.servers()] == [
                ("slack-momo", False),
                ("slack-nana", False),
                ("slack-pipi", False),
            ]
            assert boot.config_shared() == {}
            assert all(p.exists() for p in saved_state)
            assert not (root / "stale" / shared.name).exists()
            nana = next(s for s in gates.servers() if s.name == "slack-nana")
            with pytest.raises(KeyError):
                await asyncio.to_thread(gates.resolve_env, nana.env)

    @pytest.mark.asyncio
    async def test_restart_keeps_the_remaining_group_after_one_entry_leaves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {**_together(), "slack-pipi": entry("pipi", ["C0PIPI"])}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            assert len(gates.servers()) == 1
            for kind in ("bot", "app"):
                monkeypatch.setitem(VAULT, f"momo-{kind}", VAULT[f"other-{kind}"])
            await boot.apply_config(["slack-momo"])
            alone, shared = gates.servers()
            assert alone.name == "slack-momo" and not alone.shared
            assert shared.shared and {b.name for b in shared.bots} == {"nana", "pipi"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("member", ["momo", "nana"])
    async def test_a_changed_secret_refuses_shared_start_and_reads_entries_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, member: str
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
            assert await asyncio.to_thread(gates.resolve_env, server.env) == resolve(server.env)
            monkeypatch.setitem(VAULT, f"{member}-bot", VAULT["other-bot"])
            with pytest.raises(ValueError) as refused:
                await asyncio.to_thread(gates.resolve_env, server.env)
            message = str(refused.value)
            assert message == "Shared channel server credentials changed; start refused"
            assert "secret://" not in message
            assert not any(token in message for token in TOKENS)
            await async_wait_until(
                lambda: [(s.name, s.shared) for s in gates.servers()]
                == [("slack-momo", False), ("slack-nana", False)],
                describe=lambda: [(s.name, s.shared) for s in gates.servers()],
            )
            for alone in gates.servers():
                assert await asyncio.to_thread(gates.resolve_env, alone.env) == resolve(alone.env)

    @pytest.mark.asyncio
    async def test_two_bots_on_one_slack_app_each_get_every_message_of_their_own_channel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            # Two messages in each channel, in the order that sent every one of them
            # to the other Bot's connection while each entry ran its own.
            await _dealt(
                gates,
                [
                    _event(NANA_CHANNEL, event_id="n1"),
                    _event(MOMO_CHANNEL, event_id="m1"),
                    _event(NANA_CHANNEL, event_id="n2"),
                    _event(MOMO_CHANNEL, event_id="m2"),
                ],
            )
            assert sorted(key for key, _ in gates.delivered) == [
                _session("momo"),
                _session("momo"),
                _session("nana"),
                _session("nana"),
            ]
            assert len(gates.servers()) == 1

    @pytest.mark.asyncio
    async def test_each_bot_takes_only_its_own_channel_and_its_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
            taken = await gates.deliver(server.name, "momo", _session("momo"), _event(NANA_CHANNEL))
            assert taken is host.DROPPED and gates.delivered == []
            await gates.stop(server.name, "momo", _session("momo"), NANA_CHANNEL)
            assert gates.stopped == []
            await gates.stop(server.name, "nana", _session("nana"), NANA_CHANNEL)
            assert gates.stopped == [_session("nana")]

    @pytest.mark.asyncio
    async def test_a_bot_on_another_apps_tokens_runs_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            assert [(s.name, s.shared) for s in gates.servers()] == [
                ("slack-momo", False),
                ("slack-nana", False),
            ]
            assert boot.config_shared() == {}

    @pytest.mark.asyncio
    async def test_over_the_kiro_relay_no_entries_are_run_as_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        relay: dict[str, Any] = {"_slack_enabled": True, "_slack_transport": "relay"}
        async with _running(monkeypatch, tmp_path, _together(), **relay) as gates:
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]

    @pytest.mark.asyncio
    async def test_a_save_onto_another_bots_tokens_joins_its_connection_without_a_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            gates.save(_together())
            touched = await boot.apply_config()
            (server,) = gates.servers()
            assert server.shared and [b.name for b in server.bots] == ["momo", "nana"]
            # Both entries' own servers stopped, and the one they share started.
            assert touched == ["slack-momo", "slack-nana", server.name]
            assert await gates.deliver(server.name, "nana", _session("nana"), _event(NANA_CHANNEL))
            # A new token takes the Bot out again: each entry runs its own server.
            gates.save(_apart())
            assert await boot.apply_config() == touched
            assert [(s.name, s.shared) for s in gates.servers()] == [
                ("slack-momo", False),
                ("slack-nana", False),
            ]
            # An event the shared server's shim still held is not delivered.
            assert not await gates.deliver(
                server.name, "nana", _session("nana"), _event(NANA_CHANNEL)
            )


class TestWhoTakesAConversation:
    @pytest.mark.asyncio
    async def test_an_explicit_direct_message_is_not_logged_as_dropped(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL, DIRECT]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
        }
        caplog.set_level(logging.INFO, logger="kiro_crew.channel_host.boot")
        async with _running(monkeypatch, tmp_path, servers) as gates:
            (server,) = gates.servers()
            assert await gates.deliver(server.name, "momo", _session("momo"), _event(DIRECT))
            assert (
                await gates.deliver(server.name, "nana", _session("nana"), _event(DIRECT))
                is host.DROPPED
            )
            assert gates.delivered == [(_session("momo"), True)]
        assert not any("no Bot takes direct messages" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_the_bot_with_no_list_takes_direct_messages_and_what_no_bot_lists(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {"slack-momo": entry("momo", [MOMO_CHANNEL]), "slack-nana": entry("nana")}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            (server,) = gates.servers()
            for conversation in (DIRECT, "C0NOBODY", MOMO_CHANNEL):
                for bot in ("momo", "nana"):
                    await gates.deliver(server.name, bot, _session(bot), _event(conversation))
                    await gates.stop(server.name, bot, _session(bot), conversation)
            # A direct message and an unlisted channel go to nana alone; momo's own
            # channel never reaches nana, whose list is empty.
            wanted = [_session("nana"), _session("nana"), _session("momo")]
            assert [key for key, _ in gates.delivered] == wanted
            assert gates.stopped == wanted

    @pytest.mark.asyncio
    async def test_a_direct_message_no_bot_takes_is_dropped_and_logged_once(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger="kiro_crew.channel_host.boot")
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
            for bot in ("momo", "nana"):
                taken = await gates.deliver(server.name, bot, _session(bot), _event(DIRECT))
                assert taken is host.DROPPED
                await gates.stop(server.name, bot, _session(bot), DIRECT)
            assert gates.delivered == [] and gates.stopped == []
        said = [
            r
            for r in caplog.records
            if r.name == boot.logger.name and "no Bot takes direct messages" in r.getMessage()
        ]
        assert len(said) == 1

    @pytest.mark.asyncio
    async def test_a_bot_running_alone_still_takes_direct_messages_beside_its_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {"slack-momo": entry("momo", [MOMO_CHANNEL])}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            (server,) = gates.servers()
            assert server.name == "slack-momo" and not server.shared
            assert await gates.deliver("slack-momo", "momo", _session("momo"), _event(DIRECT))
            assert gates.delivered == [(_session("momo"), True)]

    @pytest.mark.asyncio
    async def test_a_sender_only_another_bot_lists_starts_no_trusted_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # U0MOMO is written in momo's list alone. The direct message goes to nana,
        # who hears everyone and names only U0NANA.
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL], senders=("U0MOMO",)),
            "slack-nana": entry("nana", senders=("U0NANA", "*")),
        }
        async with _running(monkeypatch, tmp_path, servers) as gates:
            (server,) = gates.servers()
            for user in ("U0MOMO", "U0NANA"):
                event = _event(DIRECT, user=user)
                assert await gates.deliver(server.name, "nana", _session("nana"), event) is True
            assert gates.delivered == [(_session("nana"), False), (_session("nana"), True)]


def _seed(root: Path, name: str) -> list[Path]:
    """The files a server named *name* leaves behind: its inbox, journal, key, cursor."""
    folder = host.server_dir(root, name)
    paths = [
        folder / "inbox.json",
        folder / "socket-journal.jsonl",
        host.runtime_file(root, name, "momo"),
        host.cursor_file(root, name),
        host.queue_file(root, name),
    ]
    for path in (*paths, folder / "server.log"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
    return paths


class TestStartsFromNow:
    @pytest.mark.asyncio
    async def test_relay_start_removes_retired_state_before_loading_inboxes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.channel_host.slack_relay import BotRelay

        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            retired = _seed(root, "slack-momo")
            retired[0].write_text('{"pending": "discard me"}', encoding="utf-8")
            gates.save(_together())
            await boot.apply_config()
            assert gates.servers()[0].shared
            mark = root / "stale" / "slack-momo"
            assert mark.exists() and retired[0].exists()
        untouched = _seed(root, "slack-shared-0123456789ab")
        init = BotRelay.__init__
        loaded = []

        def checked_init(self: Any, *args: Any, **kwargs: Any) -> None:
            assert not any(path.exists() for path in retired)
            assert not mark.exists()
            loaded.append(True)
            init(self, *args, **kwargs)

        monkeypatch.setattr(BotRelay, "__init__", checked_init)
        async with _running(
            monkeypatch, tmp_path, _together(), _slack_enabled=True, _slack_transport="relay"
        ) as gates:
            assert loaded == [True]
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            assert all(path.exists() for path in untouched)

    @pytest.mark.asyncio
    async def test_partial_start_removes_only_already_marked_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        retired = _seed(root, "slack-momo")
        untouched = _seed(root, "slack-shared-0123456789ab")
        mark = root / "stale" / "slack-momo"
        mark.parent.mkdir()
        mark.touch()
        cfg = _cfg(_apart())
        cfg._base_unreadable = True
        async with _running(monkeypatch, tmp_path, _apart(), start_cfg=cfg) as gates:
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            assert not any(path.exists() for path in retired)
            assert not mark.exists()
            assert all(path.exists() for path in untouched)

    @pytest.mark.asyncio
    async def test_a_dropped_bot_row_preserves_the_groups_pending_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            broken = _together()
            broken["slack-nana"]["bots"]["nana"]["allow_conversations"] = NANA_CHANNEL
            gates.save(broken)
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo"]
            assert all(path.exists() for path in saved)
            assert not (root / "stale" / shared.name).exists()
            gates.save(_together())
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'

    @pytest.mark.asyncio
    async def test_an_unreadable_grant_preserves_the_groups_pending_message(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def read_grant(cfg: Any, crew_bot: str) -> str:
            if crew_bot == "Nana":
                raise OSError("grant unavailable")
            return _session(crew_bot.lower())

        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            with monkeypatch.context() as patch:
                patch.setattr("kiro_crew.channel_host.bot_grant._bot_chat_session", read_grant)
                await boot.apply_config()
                assert [s.name for s in gates.servers()] == ["slack-momo"]
                assert any(
                    r.name == "kiro_crew.channel_host.bot_grant"
                    and "grant slack-nana/nana unreadable" in r.getMessage()
                    for r in caplog.records
                )
                assert all(path.exists() for path in saved)
                assert not (root / "stale" / shared.name).exists()
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'

    @pytest.mark.asyncio
    async def test_a_grant_naming_no_bot_preserves_the_groups_pending_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            broken = _together()
            broken["slack-nana"]["bots"]["nana"]["bot"] = "Missing"
            gates.save(broken)
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo"]
            assert all(path.exists() for path in saved)
            assert not (root / "stale" / shared.name).exists()
            gates.save(_together())
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'

    @pytest.mark.asyncio
    async def test_a_bot_name_clash_preserves_the_groups_pending_message(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            third = entry("pipi", ["C0PIPI"])
            third["bots"]["momo"] = third["bots"].pop("pipi")
            gates.save({**_together(), "slack-pipi": third})
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana", "slack-pipi"]
            assert boot.config_shared() == {}
            assert any(
                r.name == "kiro_crew.channel_host.grouping"
                and "two bots share a name" in r.getMessage()
                for r in caplog.records
            )
            assert all(path.exists() for path in saved)
            assert not (root / "stale" / shared.name).exists()
            gates.save(_together())
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'

    @pytest.mark.asyncio
    async def test_a_refused_third_bot_preserves_the_existing_groups_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            gates.save({**_together(), "slack-pipi": entry("pipi", [MOMO_CHANNEL])})
            await boot.apply_config()
            assert gates.servers() == []
            assert all(
                row["refused"] == "shared_conversation" for row in boot.config_shared().values()
            )
            gates.save(_together())
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'
            assert not (root / "stale" / shared.name).exists()

    @pytest.mark.asyncio
    async def test_an_invalid_command_preserves_the_groups_state_until_repaired(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
            saved = _seed(root, shared.name)
            saved[0].write_text('{"pending": "keep me"}', encoding="utf-8")
            broken = _together()
            broken["slack-nana"]["command"] = []
            gates.save(broken)
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo"]
            assert any(
                r.name == "kiro_crew.channel_host.settings"
                and "command must be a non-empty list of strings" in r.getMessage()
                for r in caplog.records
            )
            gates.save(_together())
            await boot.apply_config()
            (restored,) = gates.servers()
            assert restored.shared and restored.name == shared.name
            assert all(path.exists() for path in saved)
            assert saved[0].read_text(encoding="utf-8") == '{"pending": "keep me"}'
            assert not (root / "stale" / shared.name).exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "section",
        [
            [],
            {"servers": []},
            {"servers": None},
            {"servers": {"slack-nana": None}},
            {},
            {"servers": {}},
        ],
    )
    async def test_malformed_channel_servers_keeps_state_but_valid_empty_sweeps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: Any
    ) -> None:
        from kiro_crew.config.loader_pipeline import ConfigDocument, build_config

        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
        marks = _seed(tmp_path / boot.STATE_DIRNAME, shared.name)
        cfg = build_config(
            ConfigDocument(
                ticket=0,
                path=tmp_path / "config.json",
                data={"channel_servers": section},
                loaded=True,
                content_digest=None,
            )
        )
        cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
        malformed = (
            not isinstance(section, dict)
            or not isinstance(section.get("servers", {}), dict)
            or any(not isinstance(value, dict) for value in section.get("servers", {}).values())
        )
        async with _running(monkeypatch, tmp_path, {}, start_cfg=cfg) as gates:
            assert gates.servers() == []
            assert all(path.exists() == malformed for path in marks)
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            before = gates.servers()
            applied, grants, shared_rows = (
                boot.config_applied(),
                boot.host_grants,
                boot.config_shared(),
            )
            marks = _seed(tmp_path / boot.STATE_DIRNAME, before[0].name)
            monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: cfg)
            if malformed:
                with pytest.raises(OSError, match="the config was not read whole"):
                    await boot.apply_config()
                assert gates.servers() == before
                assert boot.config_applied() is applied
                assert boot.host_grants is grants
                assert boot.config_shared() is shared_rows
                assert all(path.read_text(encoding="utf-8") == "{}" for path in marks)
                assert not (tmp_path / boot.STATE_DIRNAME / "stale" / before[0].name).exists()
            else:
                assert await boot.apply_config() == [before[0].name]
                assert gates.servers() == []
                await boot.apply_config()
                assert not any(path.exists() for path in marks)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unreadable", ["_base_unreadable", "_overlay_unreadable"])
    async def test_partial_start_keeps_saved_shared_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unreadable: str
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (shared,) = gates.servers()
        marks = _seed(tmp_path / boot.STATE_DIRNAME, shared.name)
        partial = {"slack-momo": _together()["slack-momo"]}
        cfg = _cfg(partial)
        setattr(cfg, unreadable, True)
        async with _running(monkeypatch, tmp_path, partial, start_cfg=cfg):
            assert all(path.read_text(encoding="utf-8") == "{}" for path in marks)

    @pytest.mark.asyncio
    async def test_a_refused_join_keeps_the_unchanged_bots_pending_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [MOMO_CHANNEL], tokens="other"),
        }
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, servers) as gates:
            pending = _seed(root, "slack-momo")[0]
            pending.write_text('{"pending": "keep me"}', encoding="utf-8")
            gates.save({**servers, "slack-nana": entry("nana", [MOMO_CHANNEL])})
            await boot.apply_config()
            assert gates.servers() == []
            assert boot.config_shared()["slack-momo"]["refused"] == "shared_conversation"
            gates.save(servers)
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            assert pending.read_text(encoding="utf-8") == '{"pending": "keep me"}'

    @pytest.mark.asyncio
    async def test_an_unrelated_missing_reference_does_not_replay_a_retired_inbox(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing = {"slack-pipi": entry("pipi", ["C0PIPI"], tokens="missing")}
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, {**_apart(), **missing}) as gates:
            pending = _seed(root, "slack-momo")
            gates.save({**_together(), **missing})
            await boot.apply_config()
            assert any(s.shared for s in gates.servers())
            gates.save({**_apart(), **missing})
            await boot.apply_config()
            assert all(not s.shared for s in gates.servers())
            assert not any(p.exists() for p in pending)

    @pytest.mark.asyncio
    async def test_an_unresolved_peer_does_not_restore_a_retired_inbox(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            gates.save(_together())
            await boot.apply_config()
            retired = _seed(root, "slack-momo")
            mark = root / "stale" / "slack-momo"
            assert mark.exists()
            monkeypatch.delitem(VAULT, "nana-bot")
            await boot.apply_config()
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            assert not any(p.exists() for p in retired)
            assert not mark.exists()

    @pytest.mark.asyncio
    async def test_a_policy_denial_keeps_the_configured_groups_state(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
        marks = _seed(tmp_path / boot.STATE_DIRNAME, server.name)
        async with _running(
            monkeypatch, tmp_path, _together(), permitted=lambda member: member != "slack"
        ) as gates:
            assert all(p.exists() for p in marks)
            assert gates.servers() == []
            # Denied under each entry's name, which the Bots page reads, and its own.
            assert boot.config_denied() == {"slack-momo", "slack-nana", server.name}
            warnings = [
                r.getMessage()
                for r in caplog.records
                if r.name == boot.logger.name
                and "is not permitted by the channels policy" in r.getMessage()
            ]
            assert len(warnings) == 2
            assert all(any(name in line for line in warnings) for name in _together())

    @pytest.mark.asyncio
    async def test_an_unresolved_reference_keeps_the_configured_groups_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
        marks = _seed(tmp_path / boot.STATE_DIRNAME, server.name)
        with monkeypatch.context() as missing:
            missing.delitem(VAULT, "nana-bot")
            async with _running(monkeypatch, tmp_path, _together()) as gates:
                assert all(p.exists() for p in marks)
                assert [(s.name, s.shared) for s in gates.servers()] == [
                    ("slack-momo", False),
                    ("slack-nana", False),
                ]
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (restored,) = gates.servers()
            assert restored.shared and restored.name == server.name
            assert all(p.exists() for p in marks)

    @pytest.mark.asyncio
    async def test_a_bot_that_joins_or_leaves_a_shared_connection_starts_from_now(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        # Joining: what each entry saved while it ran alone is not read by the group.
        alone_marks = _seed(root, "slack-momo") + _seed(root, "slack-nana")
        untouched = _seed(root, "bot-messaging")
        async with _running(monkeypatch, tmp_path, _together()) as gates:
            (server,) = gates.servers()
            assert not any(p.exists() for p in alone_marks)
            assert all(p.exists() for p in untouched)
            # The log says what ran before; it holds no mark.
            assert (host.server_dir(root, "slack-momo") / "server.log").exists()
            group_marks = _seed(root, server.name)
        # A start with the same entries keeps the group's own marks.
        async with _running(monkeypatch, tmp_path, _together()):
            assert all(p.exists() for p in group_marks)
        # Leaving: nana has another app's tokens now. Nobody reads the group's marks,
        # and neither entry finds marks from before it joined.
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            assert [s.name for s in gates.servers()] == ["slack-momo", "slack-nana"]
            assert not any(p.exists() for p in group_marks + alone_marks)
            assert all(p.exists() for p in untouched)

    @pytest.mark.asyncio
    async def test_a_save_that_moves_a_bot_in_or_out_starts_it_from_now_without_a_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / boot.STATE_DIRNAME
        async with _running(monkeypatch, tmp_path, _apart()) as gates:
            gates.save(_together())
            await boot.apply_config()
            (server,) = gates.servers()
            # Each entry's own server wrote its marks once more as it stopped.
            alone_marks = _seed(root, "slack-momo") + _seed(root, "slack-nana")
            group_marks = _seed(root, server.name)
            # Out again: neither entry's server starts on the marks it left.
            gates.save(_apart())
            await boot.apply_config()
            assert not any(p.exists() for p in alone_marks)
            # The shared server, stopped by that save, wrote its marks as it stopped.
            # Back in: the server the two form again does not start on them.
            gates.save(_together())
            await boot.apply_config()
            assert not any(p.exists() for p in group_marks)


@pytest.mark.asyncio
async def test_an_entry_held_back_keeps_its_groups_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Slack entry held for its preview is still configured: no group's saved state
    is inferred orphaned and dropped while it is out."""
    from kiro_crew.channel_host import app_previews, grouping

    infers: list[bool] = []
    real = grouping.clear_stale

    def spy(*args: Any, infer: bool = True, **kwargs: Any) -> None:
        infers.append(infer)
        real(*args, infer=infer, **kwargs)

    monkeypatch.setattr(grouping, "clear_stale", spy)
    monkeypatch.setattr(
        app_previews, "held_back", lambda specs, *a, **k: {"slack-nana": app_previews.PREVIEW_OFF}
    )
    async with _running(monkeypatch, tmp_path, _together()):
        pass
    assert infers and not any(infers)

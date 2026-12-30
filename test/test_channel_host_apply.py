"""A saved channel entry is applied to the running host, one server at a time.

``boot.apply_config`` reads ``config.json`` again and replaces only the servers
whose entry changed (or that the caller names), and the tables each message is
judged by change with them. ``ChannelHost.apply_server`` starts, restarts in place
or stops one server; ``ServerProcess.replace`` keeps the keys of the bots that stay.
Every child process is a stand-in.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import boot, delivered_chats, host, settings
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.testing import wait
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

OWNER = "W0OWNER11"
OTHER = "U0OTHER22"


def _entry(senders: list[str], **bot: Any) -> dict[str, Any]:
    return {
        "command": [sys.executable, "-m", "kirocrew_channel_slack"],
        "env": {"CHANNEL_REAL": "1"},
        "account": "momo",
        "channel_type": "slack",
        "bots": {"momo": {"bot": "Momo", "allow_senders": senders, **bot}},
    }


def _cfg(servers: dict[str, Any]) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = copy.deepcopy(servers)
    return cfg


def _message(user: str) -> dict[str, Any]:
    """A person's message the running server vouched for, as the events shim hands it."""
    return {
        "eventId": "slack:momo:1",
        "name": "message.received",
        "timestamp": "2026-12-21T00:00:00Z",
        "cursor": "1",
        "vouched": lambda: True,
        "data": {
            "channel_type": "slack",
            "conversation_id": "D1",
            "thread_id": "",
            "message_id": "171.1",
            "user_id": user,
            "user_name": "someone",
            "text": "hi",
            "kind": "message",
            "sender_is_bot": "false",
            "live": "true",
            "workspace": "T0HOME",
        },
    }


@contextlib.asynccontextmanager
async def _running_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, servers: dict[str, Any], transport: str = ""
) -> AsyncIterator[SimpleNamespace]:
    """Start the host on *servers* with a stand-in ChannelHost.

    Yields ``deliver`` (the host's delivery callback), ``applied`` (each
    ``apply_server`` call), ``turns`` (the ``trusted`` of each delivered turn) and
    ``save`` (writes what ``KiroCrewConfig.load`` answers next).
    ``up`` brings a down server up by its own retry, with no apply.
    """
    captured: list[Any] = []
    applied: list[tuple[str, Any]] = []
    turns: list[bool] = []
    #: Each server name ``apply_config`` waited on to listen.
    listened: list[str] = []
    release = asyncio.Event()

    class FakeHost:
        def signed_in(self) -> dict[str, str]:
            return {}

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.extend(args)

        async def run(self) -> None:
            await release.wait()

        async def stop_shims(self, name: str) -> None:
            # A test's stand-in for the page a shim finishes before it ends.
            if "draining" in policy:
                await policy["draining"](name)

        async def apply_server(self, name: str, spec: Any) -> None:
            applied.append((name, spec))

        def server(self, name: str) -> Any:
            async def listening(after: int, timeout: float) -> bool:
                listened.append(name)
                # A test's stand-in for what a shim delivers once its server listens.
                if "listening" in policy:
                    await policy["listening"](name)
                return name not in down

            async def wait() -> None:
                if name in down:
                    await came_up.setdefault(name, asyncio.Event()).wait()
                else:  # set: a real wait returns at once, so a loop on it would spin
                    spins.append(name)
                    await asyncio.sleep(0)

            ready = SimpleNamespace(is_set=lambda: name not in down, wait=wait)
            proc = SimpleNamespace(returncode=1 if name in exited else None)
            return SimpleNamespace(starts=0, listening=listening, ready=ready, proc=proc)

    #: The server names whose start does not reach listening, and the denied apps.
    down: set[str] = set()
    exited: set[str] = set()
    denied: set[str] = set()
    #: Each wait on a server's ready flag while it was set.
    spins: list[str] = []
    #: Per down server name, set when a test's ``up`` brings it back.
    came_up: dict[str, asyncio.Event] = {}

    def up(name: str) -> None:
        down.discard(name)
        came_up.pop(name, asyncio.Event()).set()

    async def delivered(*args: Any, trusted: bool = False, **kwargs: Any) -> bool:
        turns.append(trusted)
        return True

    saved = {"cfg": _cfg(servers)}
    #: The policy's conversation check, which a test may swap.
    policy: dict[str, Any] = {"conversation": lambda member, conv: True}
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted",
        lambda member, conv: policy["conversation"](member, conv),
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_grant._bot_chat_session",
        lambda cfg, crew_bot: f"dashboard:chat-{crew_bot}",
    )
    monkeypatch.setattr("kiro_crew.channel_host.deliver.deliver_to_session", delivered)
    monkeypatch.setattr("kiro_crew.channel_host.deliver.event_text", lambda *a, **k: "text")
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: saved["cfg"])
    orch = SimpleNamespace(
        _cfg=_cfg(servers),
        _channel_host_task=None,
        dashboard_state=None,
        _slack_transport=transport,
    )
    await boot.start_channel_host(orch, lambda member: member not in denied)
    try:
        yield SimpleNamespace(
            deliver=captured[2],
            applied=applied,
            turns=turns,
            down=down,
            exited=exited,
            denied=denied,
            listened=listened,
            policy=policy,
            save=lambda new: saved.update(cfg=_cfg(new)),
            up=up,
            spins=spins,
        )
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


def _payer(monkeypatch: pytest.MonkeyPatch, busy: int = 0) -> list[str]:
    """Stand in for both reloads the host runs and return the chats asked: an
    apply's own, and the payer's, which finds a chat busy *busy* times, then pays."""
    asked: list[str] = []

    async def apply_reload(orch: Any, session_key: str) -> None:
        asked.append(session_key)

    async def pay(orch: Any, session_key: str, also: Any) -> str:
        asked.append(session_key)
        return boot.BUSY if asked.count(session_key) <= busy else boot.PAID

    monkeypatch.setattr(boot, "_reload_chat", apply_reload)
    monkeypatch.setattr(boot, "_reload_unheld", pay, raising=False)
    monkeypatch.setattr(boot, "PAY_RETRY_SECS", 0, raising=False)
    return asked


async def _paid_up() -> None:
    """Wait until the host's payer has ended: nothing is left for it to pay."""
    await async_wait_until(
        lambda: all(t.get_name() != "channel-host-reloads" for t in asyncio.all_tasks()),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


class TestApplyConfig:
    @pytest.mark.asyncio
    async def test_server_listening_requires_a_ready_running_child(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        name = "slack-momo"
        async with _running_host(monkeypatch, tmp_path, {name: _entry([OWNER])}) as h:
            assert boot.server_listening(name)
            h.exited.add(name)
            assert not boot.server_listening(name)
            h.exited.clear()
            h.down.add(name)
            assert not boot.server_listening(name)

    @pytest.mark.asyncio
    async def test_a_save_takes_effect_without_a_restart_and_no_other_server_restarts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER]), "slack-scout": _entry([OWNER])}
        servers["slack-scout"]["bots"]["momo"]["bot"] = "Scout"
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            servers["slack-momo"]["bots"]["momo"]["allow_conversations"] = ["C0NEW"]
            h.save(servers)
            assert await boot.apply_config() == ["slack-momo"]
            [(name, spec)] = h.applied
            assert name == "slack-momo" and spec.bots[0].allow_conversations == ("C0NEW",)
            # What the Bots page compares with: the host now runs the saved entry.
            fingerprint = settings.entry_fingerprint(servers["slack-momo"])
            assert boot.config_applied()["slack-momo"] == fingerprint

    @pytest.mark.asyncio
    async def test_a_sender_removed_and_saved_is_no_longer_trusted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER, OTHER])}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            assert await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            h.save({"slack-momo": _entry([OWNER])})
            await boot.apply_config()
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OWNER))
            assert h.turns == [True, False, True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unread", ["_base_unreadable", "_overlay_unreadable"])
    async def test_a_config_read_in_part_applies_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unread: str
    ) -> None:
        async with _running_host(monkeypatch, tmp_path, {"slack-momo": _entry([OWNER])}) as h:
            # One config file could not be read, so the other alone answers, and it
            # lists a sender the unread one took off.
            half = _cfg({"slack-momo": _entry([OWNER, OTHER])})
            setattr(half, unread, True)
            monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: half)
            with pytest.raises(OSError, match="not read whole"):
                await boot.apply_config(["slack-momo"])
            assert h.applied == []
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            assert h.turns == [False]

    @pytest.mark.asyncio
    async def test_the_lists_change_only_once_the_server_s_shims_have_ended(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER, OTHER])}
        async with _running_host(monkeypatch, tmp_path, servers) as h:

            async def in_flight(name: str) -> None:
                # The page a shim finishes before it ends: taken before the save, so
                # judged and delivered by the entry it was taken under.
                assert name == "slack-momo" and h.applied == []
                await h.deliver(name, "momo", "dashboard:chat-Momo", _message(OTHER))

            h.policy["draining"] = in_flight
            h.save({"slack-momo": _entry([OWNER])})
            await boot.apply_config()
            # No message is judged by one list and delivered under another: the
            # in-flight one ran whole on the old list, the next one on the new.
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            assert h.turns == [True, False]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", ["channel", "removal"])
    async def test_a_save_during_the_policy_check_judges_the_message(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
    ) -> None:
        entered, gate = threading.Event(), threading.Event()

        def parked(member: str, conversation: str) -> bool:
            entered.set()
            return gate.wait(30)

        async with _running_host(monkeypatch, tmp_path, {"slack-momo": _entry([OWNER])}) as h:
            h.policy["conversation"] = parked
            event = _message(OWNER)
            event["data"]["conversation_id"] = "C0ONE"
            delivery = asyncio.create_task(
                h.deliver("slack-momo", "momo", "dashboard:chat-Momo", event)
            )
            await async_wait_until(entered.is_set)
            # The save lands while the message waits on the policy's answer.
            narrowed = {"slack-momo": _entry([OWNER], allow_conversations=["C0OTHER"])}
            h.save({} if change == "removal" else narrowed)
            await boot.apply_config()
            gate.set()
            result = await delivery
            assert result is (False if change == "removal" else host.DROPPED)
            assert h.turns == []

    @pytest.mark.asyncio
    async def test_a_message_for_a_chat_the_entry_no_longer_names_is_held(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        moved = _entry([OWNER, OTHER])
        moved["bots"]["momo"]["bot"] = "Scout"
        async with _running_host(monkeypatch, tmp_path, {"slack-momo": _entry([OWNER])}) as h:
            # The connection now goes to Scout, who trusts OTHER; Momo's old shim
            # still holds a message for Momo's chat.
            h.save({"slack-momo": moved})
            await boot.apply_config()
            event = _message(OTHER)
            assert await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", event) is False
            assert h.turns == []

    @pytest.mark.asyncio
    async def test_with_slack_over_the_relay_a_save_waits_for_a_restart(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

        async with _running_host(monkeypatch, tmp_path, {}, SLACK_TRANSPORT_RELAY) as h:
            # The relay reads its channel claims at start only: the page keeps the
            # restart path, and nothing is applied.
            assert not boot.host_running()
            h.save({"slack-momo": _entry([OWNER])})
            assert await boot.apply_config() is None
            assert h.applied == []

    @pytest.mark.asyncio
    async def test_a_restart_keeps_the_order_a_bot_s_first_grant_has(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        second = _entry([OWNER])
        second["account"] = "other"
        servers = {"slack-momo": _entry([OWNER]), "slack-momo-2": second}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            before = copy.deepcopy(boot.host_grants["Momo"])
            assert await boot.apply_config(["slack-momo"]) == ["slack-momo"]
            # Each alias still names the same server's key file.
            assert boot.host_grants["Momo"] == before
            assert [name for name, _ in h.applied] == ["slack-momo"]

    @pytest.mark.asyncio
    async def test_a_restart_keeps_the_order_the_last_save_gave_a_bot_s_grants(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        second, scout = _entry([OWNER]), _entry([OWNER])
        second["account"] = "other"
        scout["bots"]["momo"]["bot"] = "Scout"
        servers = {"slack-momo": _entry([OWNER]), "slack-momo-2": second, "slack-scout": scout}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            first = copy.deepcopy(boot.host_grants["Momo"])
            # The owner swaps Momo's two connections in the config and saves.
            order = ("slack-momo-2", "slack-momo", "slack-scout")
            h.save({name: servers[name] for name in order})
            assert await boot.apply_config() == []
            swapped = copy.deepcopy(boot.host_grants["Momo"])
            assert swapped != first
            # A restart of another Bot's connection leaves each of Momo's aliases on
            # the server the save gave it.
            assert await boot.apply_config(["slack-scout"]) == ["slack-scout"]
            assert boot.host_grants["Momo"] == swapped

    @pytest.mark.asyncio
    async def test_a_reload_a_busy_chat_already_owes_keeps_its_notice_and_callback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

        slot = SimpleNamespace(key="chat-Momo", _queue=[])
        mid_turn = SimpleNamespace(has_active_turn=lambda: True)
        state = SimpleNamespace(
            _slots={slot.key: slot},
            sessions=SimpleNamespace(get_provider=lambda key: mid_turn),
            get_slot=lambda key: slot,
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: slot.key
        )
        told: list[str] = []
        # Another change asked for a reload mid-turn, with its own notice and callback.
        asked = await reload_mod.reload_if_idle(
            state, slot, notice="app tools", on_reloaded=lambda: told.append("app tools")
        )
        assert asked == reload_mod.BUSY
        owed = dict(getattr(state, reload_mod.OWED_ATTR))
        await boot._reload_chat(SimpleNamespace(dashboard_state=state), "dashboard:chat-Momo")
        # Still that one reload: at the turn end it reads the channel grants as well.
        assert getattr(state, reload_mod.OWED_ATTR) == owed

    @pytest.mark.asyncio
    async def test_a_denied_server_is_not_waited_for(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async with _running_host(monkeypatch, tmp_path, {"slack-momo": _entry([OWNER])}) as h:
            h.denied.add("slack")
            h.save({"slack-momo": _entry([OWNER, OTHER])})
            assert await boot.apply_config() == ["slack-momo"]
            assert h.listened == []

    @pytest.mark.asyncio
    async def test_a_restart_names_a_server_its_entry_did_not_change(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER]), "slack-scout": _entry([OWNER])}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            assert await boot.apply_config(["slack-scout"]) == ["slack-scout"]
            assert [name for name, _ in h.applied] == ["slack-scout"]

    @pytest.mark.asyncio
    async def test_a_restart_of_one_server_leaves_another_s_waiting_change_alone(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER, OTHER]), "slack-scout": _entry([OWNER])}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            before = boot.config_applied()["slack-momo"]
            # Written by hand, so nothing applied it: momo's entry drops a sender.
            servers["slack-momo"] = _entry([OWNER])
            h.save(servers)
            assert await boot.apply_config(["slack-scout"]) == ["slack-scout"]
            assert [name for name, _ in h.applied] == ["slack-scout"]
            # Momo still runs its old entry, and the page still says it waits.
            assert boot.config_applied()["slack-momo"] == before
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            assert h.turns == [True]
            assert await boot.apply_config() == ["slack-momo"]
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            assert h.turns == [True, False]

    @pytest.mark.asyncio
    async def test_a_sender_removed_while_the_policy_denies_the_server_stays_removed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": _entry([OWNER, OTHER])}
        async with _running_host(monkeypatch, tmp_path, servers) as h:
            h.denied.add("slack")
            h.save({"slack-momo": _entry([OWNER])})
            # The running server takes the saved entry (its own loop keeps the child
            # stopped under the policy), so it never comes back on the old list.
            assert await boot.apply_config() == ["slack-momo"]
            [(name, spec)] = h.applied
            assert name == "slack-momo" and spec.bots[0].allow_senders == (OWNER,)
            assert boot.config_denied() == frozenset({"slack-momo"})
            h.denied.clear()
            await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", _message(OTHER))
            assert h.turns == [False]

    @pytest.mark.asyncio
    async def test_a_new_server_the_policy_denies_is_not_started(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.denied.add("slack")
            h.save({"slack-momo": _entry([OWNER])})
            assert await boot.apply_config() == []
            assert h.applied == [] and boot.config_denied() == frozenset({"slack-momo"})
            assert boot.host_grants == {}

    @pytest.mark.asyncio
    async def test_a_restart_of_another_server_leaves_an_owed_reload_owed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        reloaded: list[str] = []

        async def reload(orch: Any, session_key: str) -> None:
            reloaded.append(session_key)

        monkeypatch.setattr(boot, "_reload_chat", reload)
        scout = _entry([OWNER])
        scout["bots"]["momo"]["bot"] = "Scout"
        async with _running_host(monkeypatch, tmp_path, {"slack-scout": scout}) as h:
            h.down.add("slack-momo")
            h.save({"slack-scout": scout, "slack-momo": _entry([OWNER])})
            await boot.apply_config()
            assert reloaded == []
            # Momo's server is still down: only Scout's chat reloads.
            await boot.apply_config(["slack-scout"])
            assert reloaded == ["dashboard:chat-Scout"]
            h.down.clear()
            await boot.apply_config(["slack-momo"])
            assert reloaded == ["dashboard:chat-Scout", "dashboard:chat-Momo"]

    @pytest.mark.asyncio
    async def test_issue_56763_a_message_can_reach_a_new_connection_s_chat_before_its_reload(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Pins a known limit: a new server's shim delivers as soon as the server
        # listens, and the Bot's open chat is reloaded onto its channel tools only
        # after that. A fix for that limit changes this test with it.
        order: list[str] = []

        async def reload(orch: Any, session_key: str) -> None:
            order.append(f"reload {session_key}")

        monkeypatch.setattr(boot, "_reload_chat", reload)
        async with _running_host(monkeypatch, tmp_path, {}) as h:

            async def arrives(name: str) -> None:
                assert await h.deliver(name, "momo", "dashboard:chat-Momo", _message(OWNER))
                order.append(f"message {name}")

            h.policy["listening"] = arrives
            h.save({"slack-momo": _entry([OWNER])})
            assert await boot.apply_config() == ["slack-momo"]
            assert order == ["message slack-momo", "reload dashboard:chat-Momo"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("busy", [0, 2])
    async def test_issue_56763_a_server_that_comes_back_by_itself_reloads_its_bot_s_chat(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, busy: int
    ) -> None:
        # A turn, or a background job, keeps the chat *busy* times: asked again.
        asked = _payer(monkeypatch, busy)
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.down.add("slack-momo")
            h.save({"slack-momo": _entry([OWNER])})
            await boot.apply_config()
            assert asked == []
            # The server's own retry brings it up, with no apply.
            h.up("slack-momo")
            await _paid_up()
            paid = list(asked)
            # Paid once: the next apply owes that chat nothing.
            await boot.apply_config()
            assert paid == asked == ["dashboard:chat-Momo"] * (busy + 1)

    @pytest.mark.asyncio
    async def test_issue_56763_a_reload_waits_for_every_server_of_its_bot(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        asked = _payer(monkeypatch)
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.down.update({"slack-two", "slack-three"})
            h.save({"slack-two": _entry([OWNER]), "slack-three": _entry([OWNER])})
            await boot.apply_config()
            # One of the two comes up: the reload still waits for the other, and an
            # apply of nothing pays nothing.
            h.up("slack-two")
            assert await boot.apply_config() == [] and asked == []
            h.up("slack-three")
            await _paid_up()
            assert asked == ["dashboard:chat-Momo"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("down_again", [False, True])
    async def test_issue_56763_another_caller_s_reload_pays_the_host_s_while_its_server_listens(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, down_again: bool
    ) -> None:
        asked: list[str] = []
        handed: list[Any] = []
        owes_another = True

        async def pay(orch: Any, session_key: str, also: Any) -> str:
            asked.append(session_key)
            handed.append(also)
            return boot.BUSY if owes_another else boot.PAID

        monkeypatch.setattr(boot, "_reload_unheld", pay)
        monkeypatch.setattr(boot, "PAY_RETRY_SECS", 0)
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.down.add("slack-momo")
            h.save({"slack-momo": _entry([OWNER])})
            await boot.apply_config()
            h.up("slack-momo")
            # The chat owes another caller's reload: asked again, with one callback.
            await async_wait_until(lambda: len(asked) > 2, timeout=FALLBACK_TIMEOUT_SECS)
            assert all(also is handed[0] for also in handed)
            if down_again:
                h.down.add("slack-momo")
            owes_another = False
            del asked[:]
            handed[0]()  # that reload ran
            if down_again:
                # It mounted nothing of a server that is down: the Bot is owed still.
                h.up("slack-momo")
            await _paid_up()
            assert asked == (["dashboard:chat-Momo"] if down_again else [])

    @pytest.mark.asyncio
    async def test_issue_56763_a_server_that_comes_up_during_a_reload_that_fails_is_paid_too(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        asked = _payer(monkeypatch)  # replaced below; an apply's own reloads land here
        began, may_end = asyncio.Event(), asyncio.Event()

        async def pay(orch: Any, session_key: str, also: Any) -> str:
            began.set()
            await await_until(may_end, timeout=FALLBACK_TIMEOUT_SECS, what="the reload's release")
            asked.append(session_key)
            if session_key == "dashboard:chat-Momo":
                raise OSError("the chat could not be reloaded")
            return boot.PAID

        monkeypatch.setattr(boot, "_reload_unheld", pay)
        scout = _entry([OWNER])
        scout["bots"]["momo"]["bot"] = "Scout"
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.down.update({"slack-momo", "slack-scout"})
            h.save({"slack-momo": _entry([OWNER]), "slack-scout": scout})
            await boot.apply_config()
            h.up("slack-momo")
            await await_until(began, timeout=FALLBACK_TIMEOUT_SECS, what="a chat reload to begin")
            # Scout's server comes up while Momo's chat reloads, and that reload
            # fails: the payer goes on and pays Scout in the same pass. An apply
            # that races the pass waits for it and reloads neither chat again.
            h.up("slack-scout")
            racing = asyncio.ensure_future(boot.apply_config())
            cells = [c.cell_contents for c in boot._apply.__closure__ or ()]
            await wait.until_parked(next(c for c in cells if isinstance(c, asyncio.Lock)))
            may_end.set()
            await racing
            await _paid_up()
            assert asked == ["dashboard:chat-Momo", "dashboard:chat-Scout"]

    @pytest.mark.asyncio
    async def test_issue_56763_a_server_marked_ready_whose_child_exited_is_waited_for(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        asked = _payer(monkeypatch)
        scout = _entry([OWNER])
        scout["bots"]["momo"]["bot"] = "Scout"
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.down.update({"slack-momo", "slack-scout"})
            h.save({"slack-momo": _entry([OWNER]), "slack-scout": scout})
            await boot.apply_config()
            # Momo's child exits right after it listened: the server reads ready,
            # and does not listen. Scout's server comes up for good.
            h.exited.add("slack-momo")
            h.up("slack-momo")
            h.up("slack-scout")
            await async_wait_until(
                lambda: asked == ["dashboard:chat-Scout"], timeout=FALLBACK_TIMEOUT_SECS
            )
            # Momo's next start listens: its reload is paid with no apply.
            h.exited.clear()
            await _paid_up()
            assert asked == ["dashboard:chat-Scout", "dashboard:chat-Momo"] and not h.spins

    @pytest.mark.asyncio
    async def test_issue_56763_a_host_stop_lets_a_reload_its_payer_began_end(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

        began, may_end, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def reload(state: Any, slot: Any, *, notice: str) -> str:
            began.set()
            await may_end.wait()
            ended.set()
            return reload_mod.RELOADED

        monkeypatch.setattr(reload_mod, "reload_unless_held", reload)
        state = SimpleNamespace(get_slot=lambda key: SimpleNamespace(key="chat-Momo"))
        orch = SimpleNamespace(dashboard_state=state)
        payer = asyncio.ensure_future(boot._reload_unheld(orch, "dashboard:chat-Momo", print))
        await await_until(began, timeout=FALLBACK_TIMEOUT_SECS, what="the reload to begin")
        payer.cancel()  # the host stops
        assert (await asyncio.gather(payer, return_exceptions=True))[0] != boot.PAID
        may_end.set()
        await await_until(ended, timeout=FALLBACK_TIMEOUT_SECS, what="the reload to end")

    @pytest.mark.asyncio
    async def test_a_removed_entry_stops_and_its_messages_are_held(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async with _running_host(monkeypatch, tmp_path, {"slack-momo": _entry([OWNER])}) as h:
            h.save({})
            assert await boot.apply_config() == ["slack-momo"]
            assert h.applied == [("slack-momo", None)]
            event = _message(OWNER)
            assert await h.deliver("slack-momo", "momo", "dashboard:chat-Momo", event) is False
            assert h.turns == [] and boot.host_grants == {}

    @pytest.mark.asyncio
    async def test_a_first_connection_saved_after_the_start_starts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            h.save({"slack-momo": _entry([OWNER])})
            assert await boot.apply_config() == ["slack-momo"]
            assert h.applied[0][0] == "slack-momo" and h.applied[0][1] is not None
            assert "Momo" in boot.host_grants

    @pytest.mark.asyncio
    async def test_a_bot_chat_is_reloaded_only_when_its_channel_tools_change(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        reloaded: list[str] = []

        async def reload(orch: Any, session_key: str) -> None:
            reloaded.append(session_key)

        monkeypatch.setattr(boot, "_reload_chat", reload)
        async with _running_host(monkeypatch, tmp_path, {}) as h:
            # A server that does not listen yet has no key file for a facade to
            # read: the reload waits for the apply that finds it listening.
            h.down.add("slack-momo")
            h.save({"slack-momo": _entry([OWNER])})
            await boot.apply_config()
            assert reloaded == []
            h.down.clear()
            await boot.apply_config(["slack-momo"])
            assert reloaded == ["dashboard:chat-Momo"]
            # A sender list is not a tool: the chat keeps its agent process.
            h.save({"slack-momo": _entry([OWNER, OTHER])})
            await boot.apply_config()
            assert reloaded == ["dashboard:chat-Momo"]
            # A new token may bring another tool list.
            rotated = _entry([OWNER, OTHER])
            rotated["env"]["SLACK_BOT_TOKEN"] = "secret://channel-slack-momo-bot_token-r2"
            h.save({"slack-momo": rotated})
            await boot.apply_config()
            assert reloaded == ["dashboard:chat-Momo"] * 2
            h.save({})
            await boot.apply_config()
            assert reloaded == ["dashboard:chat-Momo"] * 3

    @pytest.mark.asyncio
    async def test_nothing_is_applied_while_no_host_runs(self) -> None:
        assert not boot.host_running()
        assert await boot.apply_config(["slack-momo"]) is None


def _spec(name: str = "chat", bots: tuple[str, ...] = ("momo",)) -> settings.ServerSpec:
    return settings.ServerSpec(
        name,
        (sys.executable, "-m", "kirocrew_channel_chat"),
        {},
        "main",
        tuple(settings.BotSpec(b, f"dashboard:{b}", ("U1",)) for b in bots),
    )


class TestApplyServer:
    @pytest.mark.asyncio
    async def test_one_server_starts_restarts_and_stops_and_the_other_runs_on(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        runs: list[str] = []

        async def server_run(self: Any) -> None:
            runs.append(self.spec.name)
            await asyncio.Event().wait()

        async def shim_run(self: Any) -> None:
            await asyncio.Event().wait()

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.ServerProcess, "run", server_run)
        monkeypatch.setattr(host.EventsShim, "run", shim_run)
        h = host.ChannelHost([_spec("a")], tmp_path, deliver_cb, lambda env: {})
        task = asyncio.create_task(h.run())
        try:
            await async_wait_until(lambda: runs == ["a"])
            first = h._server_tasks["a"]
            await h.apply_server("b", _spec("b"))
            await async_wait_until(lambda: runs == ["a", "b"])
            await h.apply_server("b", _spec("b", ("momo", "scout")))
            # Restarted in place: the same process object, now with both bots.
            assert [b.name for b in h.server("b").spec.bots] == ["momo", "scout"]
            assert set(h._shims) == {("a", "momo"), ("b", "momo"), ("b", "scout")}
            await h.apply_server("b", None)
            assert h.server("b") is None and "b" not in h._server_tasks
            assert h._server_tasks["a"] is first and not first.done()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_shim_is_not_replaced_in_the_middle_of_a_page(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async def forever(self: Any) -> None:
            await asyncio.Event().wait()

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.ServerProcess, "run", forever)
        monkeypatch.setattr(host.EventsShim, "run", forever)
        h = host.ChannelHost([_spec("a")], tmp_path, deliver_cb, lambda env: {})
        task = asyncio.create_task(h.run())
        try:
            await async_wait_until(lambda: ("a", "momo") in h._shims)
            shim, taking = h._shims[("a", "momo")], h._taking[("a", "momo")]
            # As the shim holds it from a delivered message to its saved cursor.
            await taking.acquire()
            stopping = asyncio.create_task(h.apply_server("a", None))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not stopping.done() and not shim.cancelling()
            taking.release()
            await asyncio.wait_for(stopping, 30)
            assert shim.cancelled() and h.server("a") is None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_bot_names_its_chat_from_before_its_shim_starts_until_it_stops(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """What ``delivered_chats.delivers_to`` reads: a server's spec takes a bot before
        the bot's shim starts, with no grant recorded yet (an apply records the grants
        only once every changed server took its spec), and keeps it until the shim has
        stopped."""
        named: dict[str, bool] = {}

        async def server_run(self: Any) -> None:
            self.ready.set()
            await asyncio.Event().wait()

        async def shim_run(self: Any) -> None:
            # Before a shim's first delivery.
            named[self.bot] = delivered_chats.delivers_to(self.bot, self.bot)
            await asyncio.Event().wait()

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.ServerProcess, "run", server_run)
        monkeypatch.setattr(host.EventsShim, "run", shim_run)
        h = host.ChannelHost([_spec("a")], tmp_path, deliver_cb, lambda env: {})
        # As ``start_channel_host`` publishes the host it runs.
        monkeypatch.setattr(boot, "_servers", lambda: tuple(h.servers))
        task = asyncio.create_task(h.run())
        try:
            await async_wait_until(lambda: "momo" in named)
            assert not delivered_chats.delivers_to("scout", "scout")
            await h.apply_server("a", _spec("a", ("momo", "scout")))
            await async_wait_until(lambda: "scout" in named)
            assert named == {"momo": True, "scout": True} and boot.host_grants == {}
            # A shim in the middle of a page holds its bot's chat until it is stopped.
            taking = h._taking[("a", "scout")]
            await taking.acquire()
            stopping = asyncio.create_task(h.apply_server("a", None))
            await async_wait_until(lambda: ("a", "scout") not in h._shims)
            assert not stopping.done() and delivered_chats.delivers_to("scout", "scout")
            taking.release()
            await asyncio.wait_for(stopping, 30)
            assert not delivered_chats.delivers_to("scout", "scout")
            assert not delivered_chats.delivers_to("momo", "momo")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def test_bot_messaging_names_a_bot_by_its_slug_from_the_bots_add(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Bot Messaging's host answers by Bot: its spec takes a Bot at ``add_bot``, before
        the server restarts with the Bot's keys (``BotMessaging.ensure_bot``), and every
        chat of that Bot counts, whatever chat the spec names, as its home channel's posts
        follow the Bot's binding (``bot_messaging.open_home_session``)."""
        from kiro_crew.channel_host import bot_messaging
        from kiro_crew.members import member_slot_key

        server = host.ServerProcess(
            bot_messaging.server_spec(sys.executable, {}), tmp_path, lambda env: {}
        )
        chat = SimpleNamespace(host=SimpleNamespace(servers=[server]))
        monkeypatch.setattr(bot_messaging, "_RUNNING", chat)
        legacy, upgraded = member_slot_key("momo"), member_slot_key("momo", "member-momo-v2")
        assert not delivered_chats.delivers_to(legacy, "momo")
        server.add_bot(bot_messaging.bot_spec("momo", f"dashboard:{legacy}"))
        assert server.proc is None and delivered_chats.delivers_to(upgraded, "momo")
        assert not delivered_chats.delivers_to(legacy, "scout")
        monkeypatch.setattr(bot_messaging, "_RUNNING", None)
        assert not delivered_chats.delivers_to(legacy, "momo")

    @pytest.mark.asyncio
    async def test_a_page_that_cannot_finish_does_not_hold_the_change_for_good(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        async def forever(self: Any) -> None:
            await asyncio.Event().wait()

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.ServerProcess, "run", forever)
        monkeypatch.setattr(host.EventsShim, "run", forever)
        h = host.ChannelHost([_spec("a")], tmp_path, deliver_cb, lambda env: {})
        task = asyncio.create_task(h.run())
        try:
            await async_wait_until(lambda: ("a", "momo") in h._shims)
            shim, taking = h._shims[("a", "momo")], h._taking[("a", "momo")]
            await taking.acquire()
            # The wait for the page runs out at once: the shim is cut all the same.
            monkeypatch.setattr(host, "TAKING_WAIT_SECS", 0)
            await h.apply_server("a", None)
            assert shim.cancelled() and taking.locked()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_host_that_is_not_running_refuses(self, tmp_path: Path) -> None:
        async def deliver_cb(*args: Any) -> bool:
            return True

        h = host.ChannelHost([], tmp_path, deliver_cb, lambda env: {})
        with pytest.raises(OSError):
            await h.apply_server("a", _spec("a"))


class TestReplace:
    @pytest.mark.asyncio
    async def test_a_kept_bot_keeps_its_keys_and_the_child_is_ended(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class Child:
            returncode: int | None = None

        stopped = _bounded_stop(monkeypatch)
        child = Child()
        server = host.ServerProcess(_spec(bots=("momo", "gone")), tmp_path, lambda env: {})
        server.proc = child  # type: ignore[assignment]
        server.ready.set()
        monkeypatch.setattr(server, "remove_bot", _drop_keys(server))
        keys = dict(server.action_keys)
        await server.replace(_spec(bots=("momo", "new")))  # rename-ok: swaps a spec, no file
        assert server.action_keys["momo"] == keys["momo"]
        assert "gone" not in server.action_keys and "new" in server.action_keys
        assert [b.name for b in server.spec.bots] == ["momo", "new"]
        assert stopped == [child] and not server.ready.is_set()

    @pytest.mark.asyncio
    async def test_a_child_that_will_not_stop_is_killed_and_the_restart_completes(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class Stubborn:
            def __init__(self) -> None:
                self.returncode: int | None = None
                self.killed = asyncio.Event()

            def terminate(self) -> None:
                """Ignored, as by a child stuck in its shutdown: only a kill ends it."""

            async def wait(self) -> int | None:
                await self.killed.wait()
                return self.returncode

        stopped = _bounded_stop(monkeypatch)
        children = [Stubborn(), Stubborn()]
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        starts: list[int] = []

        async def start() -> Any:
            server._started_keys = server.keys_version
            starts.append(server.keys_version)
            return children[len(starts) - 1]

        async def told() -> None:
            return None

        monkeypatch.setattr(server, "_start", start)
        monkeypatch.setattr(server, "_push_posting", told)
        run = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(server.ready.wait(), 30)
            await server.replace(_spec())  # rename-ok: swaps a spec, renames no file
            # The signal alone did nothing: the bounded stop ended the first child,
            # so the server's loop went on to start the next one.
            assert stopped == [children[0]]
            await async_wait_until(lambda: server.proc is children[1] and server.ready.is_set())
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_restart_to_a_channel_type_the_policy_denies_starts_no_child(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        asked: list[str] = []
        old_asked, answer = asyncio.Event(), asyncio.Event()

        async def permitted(member: str) -> bool:
            asked.append(member)
            if member != "chat":
                return False
            old_asked.set()
            await answer.wait()
            return True

        server = host.ServerProcess(_spec(), tmp_path, lambda env: {}, permitted)
        started: list[str] = []

        async def start() -> Any:
            started.append(server.spec.policy_member)
            await asyncio.Event().wait()

        monkeypatch.setattr(server, "_start", start)
        run = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(old_asked.wait(), 30)
            # The restart lands while the policy is still asked about the old type.
            denied = dataclasses.replace(_spec(), channel_type="slack")
            await server.replace(denied)  # rename-ok: swaps a spec, renames no file
            answer.set()
            await async_wait_until(lambda: bool(started) or "slack" in asked)
            # The yes was for the old type: the new one is asked, and nothing starts.
            assert started == [] and asked[:2] == ["chat", "slack"]
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_settings_replaced_while_a_start_reads_them_spawn_no_child(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        spec = dataclasses.replace(_spec(), command=("kirocrew-test-command-never-run",))
        server = host.ServerProcess(spec, tmp_path, lambda env: {})
        closed: list[bool] = []

        def open_log() -> Any:
            # The owner's save lands while this start reads its settings.
            server.keys_version += 1
            return SimpleNamespace(close=lambda: closed.append(True))

        monkeypatch.setattr(server, "_child_env", lambda: {"TOKEN": "secret"})
        monkeypatch.setattr(server, "_open_log", open_log)
        with pytest.raises(OSError, match="settings changed"):
            await server._start()
        assert closed == [True]

    @pytest.mark.asyncio
    async def test_a_port_that_cannot_be_had_after_a_restart_is_that_start_s_failure(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})

        def no_port() -> int:
            raise OSError("no free port")

        monkeypatch.setattr(host, "_free_loopback_port", no_port)
        # A restart of a server that holds no port yet.
        await server.replace(_spec())  # rename-ok: swaps a spec, renames no file
        with pytest.raises(OSError, match="no free port"):
            await server._start()
        # The failure is the new settings' own: ``run`` records it and backs off,
        # where a start on settings since replaced is tried again at once.
        assert server._started_keys == server.keys_version

    @pytest.mark.asyncio
    async def test_a_name_given_to_another_chat_gets_new_keys_and_no_key_file_stays(
        self, tmp_path: Path
    ) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        key_file = host.runtime_file(tmp_path, "chat", "momo")
        key_file.parent.mkdir(parents=True)
        key_file.write_text("{}")
        old_key = server.action_keys["momo"]
        moved = settings.ServerSpec(
            "chat",
            (sys.executable, "-m", "kirocrew_channel_chat"),
            {},
            "main",
            (settings.BotSpec("momo", "dashboard:another-chat", ("U1",)),),
        )
        await server.replace(moved)  # rename-ok: swaps a spec, renames no file
        # The chat that held the old key cannot act under the new grant.
        assert server.action_keys["momo"] != old_key
        # Written again when the next start listens: until then, not connected.
        assert not key_file.exists()

    @pytest.mark.asyncio
    async def test_a_start_that_fails_ends_the_wait_for_it(self, tmp_path: Path) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        server.last_error = "the server did not start: OSError()"
        assert await asyncio.wait_for(server.listening(0, 3600), 30) is False
        server.last_error = None
        server.starts = 1
        server.ready.set()
        assert await server.listening(0, 3600) is True

    @pytest.mark.asyncio
    async def test_a_start_on_replaced_settings_that_fails_is_not_the_new_start(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        first, second = asyncio.Event(), asyncio.Event()
        calls: list[int] = []

        async def start() -> Any:
            server._started_keys = server.keys_version
            calls.append(server.keys_version)
            if len(calls) == 1:
                first.set()
                await second.wait()
                raise OSError("old token")
            await asyncio.Event().wait()

        monkeypatch.setattr(server, "_start", start)
        run = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(first.wait(), 30)
            await server.replace(_spec())  # rename-ok: swaps a spec, renames no file
            second.set()
            # The launch on the replaced settings failed: the new one starts at once,
            # and its wait is not cut short by the old one's error.
            await async_wait_until(lambda: len(calls) == 2)
            assert server.last_error is None and calls[1] == server.keys_version
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_start_on_replaced_settings_leaves_no_key_file(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        key_file = host.runtime_file(tmp_path, "chat", "momo")
        calls: list[int] = []

        class Child:
            returncode: int | None = None

        stopped = _bounded_stop(monkeypatch)
        child = Child()

        async def start() -> Any:
            server._started_keys = server.keys_version
            calls.append(server.keys_version)
            if len(calls) > 1:
                await asyncio.Event().wait()
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_text("{}")
            # The owner's save lands while this child starts.
            await server.replace(_spec())  # rename-ok: swaps a spec, renames no file
            return child

        async def ended(proc: Any) -> int:
            return -9

        monkeypatch.setattr(server, "_start", start)
        monkeypatch.setattr(server, "_wait_or_denied", ended)
        run = asyncio.create_task(server.run())
        try:
            await async_wait_until(lambda: len(calls) == 2)
            # The stale child went through the bounded stop. The next start has not
            # listened: nothing reads it as connected.
            assert stopped == [child]
            assert not key_file.exists() and not server.ready.is_set()
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_a_wait_before_the_next_start_ends_at_once(self, tmp_path: Path) -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        pause = asyncio.create_task(server._pause(3600))
        await asyncio.sleep(0)
        await server.replace(_spec())  # rename-ok: swaps a spec, renames no file
        await asyncio.wait_for(pause, 30)


def _bounded_stop(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Stand in for the shared stop a server's child goes through (SIGTERM, the
    grace, then SIGKILL): the children it ended, in order."""
    stopped: list[Any] = []

    async def terminate_and_reap(proc: Any, grace: float) -> None:
        assert grace == host.STOP_GRACE_SECS
        proc.returncode = -9
        stopped.append(proc)
        killed = getattr(proc, "killed", None)
        if killed is not None:
            killed.set()

    monkeypatch.setattr("kiro_crew.platform_compat.terminate_and_reap", terminate_and_reap)
    return stopped


def _drop_keys(server: host.ServerProcess) -> Any:
    async def remove(name: str) -> None:
        server.action_keys.pop(name, None)
        server.event_keys.pop(name, None)

    return remove

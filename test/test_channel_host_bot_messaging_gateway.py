"""The gateway starts bot messaging with no config entry, and a message reaches the right session.

Runs the real ``kirocrew_channel_bot_messaging`` server on the test's own interpreter
(``mcp`` is a core dependency) or the one ``KIROCREW_BOT_MESSAGING_PYTHON`` names;
skipped when neither has the SDK. The session
is a recorder standing in for the harness, and opening a channel's session is
stubbed; everything between them is the gateway's own code: boot, the host, the
events shim, the routing seam and the per-session queues.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import boot, bot_messaging
from kiro_crew.channel_host import deliver as deliver_mod
from kiro_crew.channel_host.host import runtime_file
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until


def _has_the_sdk() -> bool:
    """The server runs on this interpreter (it carries ``mcp``) or on the override."""
    import importlib.util

    return (
        bool(os.environ.get(bot_messaging.PYTHON_ENV))
        or importlib.util.find_spec("mcp") is not None
    )


pytestmark = pytest.mark.skipif(
    not _has_the_sdk(), reason=f"no mcp here and no {bot_messaging.PYTHON_ENV} override"
)


async def _until(pred: Any, timeout: float = 30.0) -> None:
    await async_wait_until(pred, timeout=timeout)


@pytest.mark.asyncio
async def test_the_gateway_runs_bot_messaging_and_delivers_to_the_channel_s_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    got: list[tuple[str, str]] = []
    opened: list[tuple[str, str]] = []

    async def harness(
        get_state: Any, session_key: str, text: str, admit: Any = None, *, hold_under_grants: bool
    ) -> bool:
        got.append((session_key, text))
        return True

    async def open_session(
        get_state: Any, load: Any, crew_bot: str, channel: str, home: bool = False
    ) -> str:
        opened.append((crew_bot, channel))
        return f"dashboard:{crew_bot}-{channel}"

    monkeypatch.setattr(deliver_mod, "deliver_to_session", harness)
    monkeypatch.setattr(bot_messaging, "open_channel_session", open_session)
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo", "rusty": "Rusty"})
    monkeypatch.setattr(
        bot_messaging, "_bot_chat_session", lambda cfg, name: f"dashboard:dm-{name}"
    )
    cfg = KiroCrewConfig()
    # Bot messaging's one switch: no mcp_events, no channel_servers entry, no slack_v2.
    cfg.dashboard.feature_previews = {"bot_messaging": True}
    orch = SimpleNamespace(
        _cfg=cfg, _channel_host_task=None, _bot_messaging_task=None, dashboard_state=None
    )
    await boot.start_channel_host(orch, lambda name: True)
    try:
        chat = bot_messaging.running()
        assert chat is not None
        await _until(chat.running)
        for channel, bots in (("alpha", ["momo"]), ("beta", ["momo", "rusty"])):
            await chat.call("create_channel", {"conversation": channel})
            await chat.call(
                "add_member", {"conversation": channel, "member": "owner", "kind": "person"}
            )
            for bot in bots:
                await chat.call(
                    "add_member", {"conversation": channel, "member": bot, "kind": "bot"}
                )
        await chat.refresh_members()
        # As the owner's Crew API route does: announced, then posted.
        for channel in ("beta", "alpha"):
            token = chat.expect_owner_post(channel, f"hello {channel}")
            posted = await chat.call(
                "post_as_person",
                {"person": "owner", "conversation": channel, "text": f"hello {channel}"},
            )
            chat.finish_owner_post(channel, f"hello {channel}", token, posted["message_id"])

        def said(session: str, text: str) -> bool:
            return any(s == session and f"owner: {text}" in t for s, t in got)

        await _until(
            lambda: said("dashboard:Momo-alpha", "hello alpha")
            and said("dashboard:Momo-beta", "hello beta")
            and said("dashboard:Rusty-beta", "hello beta")
        )
        assert not said("dashboard:Momo-alpha", "hello beta")
        assert not any(s == "dashboard:Rusty-alpha" for s, _ in got)
        assert sorted(set(opened)) == [("Momo", "alpha"), ("Momo", "beta"), ("Rusty", "beta")]
        # The owner's words are framed as the owner's.
        assert all(t.startswith(bot_messaging.OWNER_LEAD) for s, t in got if "hello" in t)

        # Which Bot is in which channel is written for the channel sessions' tools.
        root = chat.state_root
        assert bot_messaging.channels_of(root, "momo") == ["alpha", "beta"]
        for channel in ("alpha", "beta"):
            await chat.call("remove_member", {"conversation": channel, "member": "momo"})
        await chat.refresh_members()
        assert bot_messaging.channels_of(root, "momo") == []
        assert bot_messaging.channels_of(root, "rusty") == ["beta"]
        # A Bot made after the start gets its keys; the server restarts with them.
        await chat.ensure_bot("scout", "Scout")
        await chat.call("add_member", {"conversation": "beta", "member": "scout", "kind": "bot"})
        await chat.refresh_members()
        assert bot_messaging.channels_of(root, "scout") == ["beta"]
        assert runtime_file(root, bot_messaging.SERVER, "scout").is_file()
        status = chat.status()
        assert status["connected"] is True and status["last_delivery"] is not None
    finally:
        await boot.stop_channel_host(orch)
    assert bot_messaging.running() is None


@pytest.mark.asyncio
async def test_a_closed_channel_session_is_replaced_and_the_message_still_arrives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    got: list[tuple[str, str]] = []
    opened: list[str] = []
    closed: set[str] = set()

    async def harness(
        get_state: Any, session_key: str, text: str, admit: Any = None, *, hold_under_grants: bool
    ) -> bool:
        got.append((session_key, text))
        return True

    async def open_session(
        get_state: Any, load: Any, crew_bot: str, channel: str, home: bool = False
    ) -> str:
        key = f"dashboard:{crew_bot}-{channel}-{len(opened) + 1}"
        opened.append(key)
        return key

    async def resolve(state: Any, session_key: str) -> Any:
        # The owner closed it: the dashboard finds it neither now nor after a restart.
        if session_key in closed:
            return None
        return SimpleNamespace(key=session_key, _member_approval_from="")

    monkeypatch.setattr(deliver_mod, "deliver_to_session", harness)
    monkeypatch.setattr(deliver_mod, "_resolve_slot", resolve)
    monkeypatch.setattr(bot_messaging, "open_channel_session", open_session)
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo"})
    monkeypatch.setattr(
        bot_messaging, "_bot_chat_session", lambda cfg, name: f"dashboard:dm-{name}"
    )
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"bot_messaging": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        _bot_messaging_task=None,
        dashboard_state=SimpleNamespace(),
    )
    await boot.start_channel_host(orch, lambda name: True)
    try:
        chat = bot_messaging.running()
        assert chat is not None
        await _until(chat.running)
        await chat.call("create_channel", {"conversation": "alpha"})
        for member, kind in (("owner", "person"), ("momo", "bot")):
            await chat.call("add_member", {"conversation": "alpha", "member": member, "kind": kind})
        await chat.refresh_members()

        def said(session: str, text: str) -> bool:
            return any(s == session and f"owner: {text}" in t for s, t in got)

        await chat.call(
            "post_as_person", {"person": "owner", "conversation": "alpha", "text": "one"}
        )
        await _until(lambda: said("dashboard:Momo-alpha-1", "one"))
        closed.add("dashboard:Momo-alpha-1")
        await chat.call(
            "post_as_person", {"person": "owner", "conversation": "alpha", "text": "two"}
        )
        await _until(lambda: said("dashboard:Momo-alpha-2", "two"))
        assert chat.routes is not None
        assert chat.routes.all() == {"momo": {"alpha": "dashboard:Momo-alpha-2"}}
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
async def test_a_deleted_bot_s_keys_stop_working_before_any_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting a Bot drops its action key at once, not at the next gateway start."""
    import json

    from kiro_crew import members as members_mod
    from kiro_crew.channel_host.mcp_http import McpHttpClient
    from kiro_crew.dashboard.agent_admin import crew_removal

    async def model_tools(url: str, key: str) -> list[str]:
        async with McpHttpClient(url, key) as client:
            listed = await client._request("tools/list", {}, 30)
        return [t["name"] for t in listed.get("tools", [])]

    bots = {"momo": "Momo", "rusty": "Rusty"}
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: dict(bots))
    monkeypatch.setattr(
        bot_messaging, "_bot_chat_session", lambda cfg, name: f"dashboard:dm-{name}"
    )
    monkeypatch.setattr(members_mod, "member_slug", lambda name, cfg=None: name.lower())
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"bot_messaging": True}
    orch = SimpleNamespace(
        _cfg=cfg, _channel_host_task=None, _bot_messaging_task=None, dashboard_state=None
    )
    await boot.start_channel_host(orch, lambda name: True)
    try:
        chat = bot_messaging.running()
        assert chat is not None
        await _until(chat.running)
        server = chat.host.server(bot_messaging.SERVER)
        root = chat.state_root
        keys = {
            slug: json.loads(runtime_file(root, bot_messaging.SERVER, slug).read_text())["key"]
            for slug in bots
        }
        assert "send_message" in await model_tools(server.url, keys["momo"])
        if sys.platform == "linux" and os.geteuid() != 0:
            # The keys sit in the server's environment: a same-user reader (a
            # sandboxed Bot's shell) cannot read it, the server is non-dumpable.
            with pytest.raises(PermissionError):
                Path(f"/proc/{server.proc.pid}/environ").read_bytes()
        momo_events = f"Bearer {server.event_keys['momo']}"
        revoked: list[bool] = []
        real_call = McpHttpClient.call_tool

        async def spy(self: Any, name: str, arguments: dict[str, Any], timeout: float) -> Any:
            if name == "set_posting" and self._headers["Authorization"] == momo_events:
                revoked.append(arguments["allowed"])
            return await real_call(self, name, arguments, timeout)

        monkeypatch.setattr(McpHttpClient, "call_tool", spy)
        before = server.starts
        revoked.clear()  # the host's own periodic push may have run meanwhile
        # The record is gone from the config: the delete path revokes it now.
        del bots["momo"]
        await crew_removal._revoke_bot_messaging_keys("Momo", cfg)
        # Told it may not post before the restart, and nothing said yes after that.
        assert revoked and revoked[-1] is False
        assert not runtime_file(root, bot_messaging.SERVER, "momo").exists()
        assert await server.restarted(before)
        assert await model_tools(server.url, keys["momo"]) == []  # the old key is unknown
        assert "send_message" in await model_tools(server.url, keys["rusty"])
        assert "momo" not in chat.bots
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
async def test_a_bot_deleted_while_bot_messaging_starts_gets_no_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete between the start's roster read and the host's start mints nothing."""
    from kiro_crew.channel_host import routing

    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo", "rusty": "Rusty"})
    monkeypatch.setattr(
        bot_messaging, "_bot_chat_session", lambda cfg, name: f"dashboard:dm-{name}"
    )
    real_load = routing.Routes.load

    async def load_then_delete(self: Any) -> None:
        await real_load(self)
        chat = bot_messaging.running()
        assert chat is not None and chat.host is None  # no host to revoke from yet
        await chat.forget_bot("momo")

    monkeypatch.setattr(routing.Routes, "load", load_then_delete)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"bot_messaging": True}
    orch = SimpleNamespace(
        _cfg=cfg, _channel_host_task=None, _bot_messaging_task=None, dashboard_state=None
    )
    await boot.start_channel_host(orch, lambda name: True)
    try:
        chat = bot_messaging.running()
        assert chat is not None
        await _until(chat.running)
        server = chat.host.server(bot_messaging.SERVER)
        assert "momo" not in server.action_keys and "rusty" in server.action_keys
        assert not runtime_file(chat.state_root, bot_messaging.SERVER, "momo").exists()
        assert runtime_file(chat.state_root, bot_messaging.SERVER, "rusty").is_file()
        assert "momo" not in chat.bots
    finally:
        await boot.stop_channel_host(orch)

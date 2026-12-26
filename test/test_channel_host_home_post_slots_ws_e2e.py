"""A Bot home channel post that starts a turn shows it running over ``/api/ws``.

End to end from the host's delivery callback, as bot messaging's start builds it,
to a dashboard tab that declares ``slot_diff.1``: the post goes through the home
route, ``deliver_to_session``, ``session_deliver.deliver`` and the slot's own
``enqueue_or_run_prompt``, and the tab must be sent a slot list whose row for the
Bot's chat reads ``running: true`` while the turn is still in flight. Only the
channel server process and the agent harness are stood in for: the turn body
waits on an event, so the turn is in flight for as long as the test needs.

The coalescing window is patched to zero, so a push broadcasts at once.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from app_token_records import mark_apps_live
from chat_test_helpers import _make_app, _make_state

from kiro_crew.channel_host import boot, bot_messaging, bot_messaging_boot
from kiro_crew.dashboard import revocation_gen, token_auth, ws_event_scope
from kiro_crew.dashboard.handlers import updates
from kiro_crew.dashboard.websocket_hub import SLOT_DIFF_CAPABILITY
from kiro_crew.testing.wait import finished

_SLOT = "member-momo"
_OWN = f"dashboard:{_SLOT}"
_APP = "home-post-slots-app"


@pytest.fixture
def e2e_state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"home-post-slots-signing-key")
    mark_apps_live(monkeypatch)
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    monkeypatch.setattr("kiro_crew.dashboard.state._slots_broadcast_interval_for", lambda _n: 0.0)
    stopped = asyncio.Event()
    monkeypatch.setattr(updates, "shutdown_event", stopped)
    monkeypatch.setattr("kiro_crew.dashboard.ws.shutdown_event", stopped)
    monkeypatch.setattr(
        "kiro_crew.dashboard.ws.load_declared_events_for_connect",
        lambda _app: (True, frozenset({"slots", "refresh"})),
    )
    monkeypatch.setitem(
        ws_event_scope._declared_cache,
        _APP,
        (time.monotonic(), True, frozenset({"slots", "refresh"}), False, None),
    )
    st = _make_state(tmp_path)
    st._slots_broadcast_interval = 0.0
    st.get_or_create_slot(_SLOT, agent="momo", mode="member")
    monkeypatch.setattr(st, "status_snapshot", lambda **_kwargs: {})
    yield st
    stopped.set()


@pytest.fixture
def chat(tmp_path: Path) -> Any:
    chat = bot_messaging.BotMessaging(tmp_path / "bot-messaging", bot_messaging.Install())
    bot_messaging.set_running(chat)
    try:
        yield chat
    finally:
        bot_messaging.set_running(None)


async def _host_deliver(monkeypatch: pytest.MonkeyPatch, chat: Any, state: Any) -> Any:
    """The host's ``deliver`` callback as bot messaging's start builds it.

    Only what reaches outside the process is stood in for: the channel server
    (the host, its routes file, membership) and the roster read from config.
    """

    async def admitted(*a: Any) -> bool:
        return True

    async def is_member(slug: str, channel: str) -> bool:
        return True

    async def own_chat(get_state: Any, cfg_load: Any, crew_bot: str) -> str:
        return _OWN

    captured: dict[str, Any] = {}

    class _Host:
        def __init__(self, specs: Any, root: Any, deliver: Any, *a: Any, **k: Any) -> None:
            captured["deliver"] = deliver

        def server(self, name: str) -> None:
            return None

        async def run(self) -> None:
            return None

    async def no_routes() -> None:
        return None

    from kiro_crew.channel_host.routing import Routes

    monkeypatch.setattr(boot, "admit", admitted)
    monkeypatch.setattr(boot, "workflows_on", lambda orch: False)
    monkeypatch.setattr(bot_messaging, "open_home_session", own_chat)
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(bot_messaging, "server_python", lambda *a: "/x/python")
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo"})
    monkeypatch.setattr(bot_messaging, "bot_sessions", lambda cfg, bots: {})
    monkeypatch.setattr(chat, "is_member", is_member)
    monkeypatch.setattr(Routes, "load", lambda self: no_routes())
    orch = SimpleNamespace(_cfg=SimpleNamespace(), dashboard_state=state)
    await bot_messaging_boot._run_bot_messaging(orch, chat)
    return captured["deliver"]


def _row_of(frame: dict[str, Any], key: str) -> dict[str, Any] | None:
    """The row for *key* that a ``slots`` or ``slots_diff`` frame carries, if any."""
    if frame.get("type") == "slots":
        return next((r for r in frame.get("data") or [] if r.get("key") == key), None)
    if frame.get("type") == "slots_diff":
        rows = (frame.get("data") or {}).get("rows") or []
        return next((r["row"] for r in rows if r.get("key") == key), None)
    return None


async def _until_running(socket: Any, key: str) -> dict[str, Any]:
    while True:
        frame = await socket.receive_json()
        row = _row_of(frame, key)
        if row is not None and row.get("running") is True:
            return frame


@pytest.mark.asyncio
async def test_a_home_post_s_turn_reaches_the_tab_as_running_before_it_ends(
    e2e_state: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.ws import api_ws

    started = asyncio.Event()
    release = asyncio.Event()

    async def turn(state: Any, slot: Any, prompt: str, **kw: Any) -> None:
        # The agent harness: the turn stays in flight until the test lets it end.
        started.set()
        await release.wait()

    monkeypatch.setattr(chat_runner, "_run_chat", turn)
    deliver = await _host_deliver(monkeypatch, chat, e2e_state)

    app = _make_app(e2e_state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        tab = await client.ws_connect(
            "/api/ws",
            params={
                "token": token_auth.generate_token("local-app"),
                "caps": f"slot_patch,{SLOT_DIFF_CAPABILITY}",
            },
        )
        snapshot = await finished(tab.receive_json(), "the connect snapshot arrives")
        assert snapshot["type"] == "slots"
        assert (_row_of(snapshot, _SLOT) or {}).get("running") is False

        owner = {"id": "local:owner", "label": "Owner"}
        chat.expect_owner_post("home-momo", "summarise the open issues", author=owner)
        event = {
            "data": {
                "kind": "message",
                "conversation_id": "home-momo",
                "home_of": "momo",
                "message_id": "5",
                "thread_id": "",
                "user_id": bot_messaging.OWNER,
                "sender_kind": "person",
                "text": "summarise the open issues",
            }
        }
        try:
            assert await finished(
                deliver(bot_messaging.SERVER, "momo", _OWN, event), "the home post is delivered"
            )
            await finished(started.wait(), "the home post's turn starts")
            slot = e2e_state.get_slot(_SLOT)
            assert slot.running and not release.is_set()
            # The tab is told while the turn runs, not only once it has ended.
            frame = await finished(
                _until_running(tab, _SLOT),
                "a slot list showing the Bot's chat running reaches the tab",
            )
            assert frame["type"] in ("slots", "slots_diff")
            assert not release.is_set()
        finally:
            release.set()
            task = e2e_state.get_slot(_SLOT).task
            if task is not None:
                await finished(task, "the turn ends")
        await tab.close()

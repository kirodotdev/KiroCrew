"""An installed app's message waiting in a Bot's queue: delivered only while its grant gives it.

The host runs ``deliver`` with the server and the grant store stubbed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from kiro_crew.channel_host import boot, bot_messaging, bot_messaging_boot
from kiro_crew.config.loader_config import KiroCrewConfig

#: The app's grant as its record reads now; each case changes it.
ACTIVE = {"grant": "g1", "active": True, "memory": "read_write", "bots": ["Momo"]}


def _event(user: str = "app:bridge") -> dict[str, Any]:
    return {
        "data": {
            "kind": "message",
            "conversation_id": "c",
            "message_id": "1",
            "user_id": user,
            "sender_kind": "app",
            "text": "hi",
        }
    }


@pytest.fixture
def grant(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from kiro_crew.dashboard import crew_api_grant_turn, local_authorization
    from kiro_crew.dashboard import local_authorization_installed as installed

    now = dict(ACTIVE)

    def read(key: str) -> Any:
        if isinstance(now.get("raises"), Exception):
            raise now["raises"]
        return now[key]

    store = SimpleNamespace(
        active_now=lambda grant_id: read("active"),
        memory_setting=lambda grant_id: read("memory"),
    )
    monkeypatch.setattr(local_authorization, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(
        installed, "grant_id_of", lambda _store, app: read("grant") if app == "bridge" else None
    )
    monkeypatch.setattr(crew_api_grant_turn, "grant_bots", lambda grant_id, cfg=None: read("bots"))
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda: None)
    return now


@pytest_asyncio.fixture
async def deliver(monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.channel_host import deliver as deliver_mod

    sent: list[str] = []

    async def harness(
        get_state: Any, session_key: str, text: str, admit: Any = None, *, hold_under_grants: bool
    ) -> bool:
        sent.append(text)
        return True

    async def policy(*a: Any) -> bool:
        return True

    monkeypatch.setattr(deliver_mod, "deliver_to_session", harness)
    monkeypatch.setattr(boot, "admit", policy)
    monkeypatch.setattr(boot, "workflows_on", lambda orch: True)
    captured: dict[str, Any] = {}

    class _Host:
        def __init__(self, specs: Any, root: Any, deliver: Any, *a: Any, **k: Any) -> None:
            captured["deliver"] = deliver
            captured["pre_route"] = k.get("pre_route")

        def server(self, name: str) -> None:
            return None

        async def run(self) -> None:
            return None

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(bot_messaging, "server_python", lambda *a: "/x/python")
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo"})
    chat = bot_messaging.BotMessaging(Path("/nonexistent-root"), bot_messaging.Install())

    async def is_member(slug: str, channel: str) -> bool:
        return True

    monkeypatch.setattr(chat, "is_member", is_member)
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), dashboard_state=None)
    monkeypatch.setattr(Path, "mkdir", lambda *a, **k: None)
    await bot_messaging_boot._run_bot_messaging(orch, lambda n: True, chat)
    captured["sent"] = sent
    return captured


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"active": False, "bots": []}, id="paused"),
        pytest.param({"grant": None}, id="revoked"),
        pytest.param({"memory": "read"}, id="memory-read"),
        pytest.param({"bots": ["Rusty"]}, id="bot-out-of-range"),
        pytest.param({"raises": OSError("record unreadable")}, id="unreadable"),
    ],
)
async def test_a_queued_app_message_starts_no_turn_once_its_grant_stops_giving_it(
    grant: dict[str, Any], deliver: dict[str, Any], change: dict[str, Any]
) -> None:
    from kiro_crew.channel_host.host import DROPPED

    # While the grant gives the Bot, the app's message starts its turn.
    assert await deliver["deliver"]("bot-messaging", "momo", "dashboard:s", _event()) is True
    assert len(deliver["sent"]) == 1
    grant.update(change)
    # Then the owner stops it: the queued message is taken with no turn, and asked
    # before routing too, so it opens no session.
    assert await deliver["deliver"]("bot-messaging", "momo", "dashboard:s", _event()) == DROPPED
    assert await deliver["pre_route"]("momo", _event()) == DROPPED
    assert len(deliver["sent"]) == 1


@pytest.mark.asyncio
async def test_a_member_s_message_is_not_asked_about_any_grant(
    grant: dict[str, Any], deliver: dict[str, Any]
) -> None:
    grant["raises"] = OSError("no grant store here")
    assert await deliver["deliver"]("bot-messaging", "momo", "dashboard:s", _event("rusty")) is True
    assert len(deliver["sent"]) == 1

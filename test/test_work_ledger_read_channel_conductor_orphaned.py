"""An owner-DM channel conductor reading its own ledger is not told its slot is gone.

A Discord or Telegram DM whose only human is the owner may conduct
(``test_session_control_owner_dm.py::test_an_owner_dm_session_conducts``). Its slot is
the channel-born tab ``surface_channel_session`` builds, named by the key's filename
fold (``discord_..._gen5``) and linked to the channel key (``discord:...:gen5``), which
is the key its MCP process presents and the ledger key the board is filed under.
``orphaned`` says "your slot is gone" (goal-conductor ``ledger-fields.md``), so the
conductor's own read, made from that live slot, must not flag its open items.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.history_files import transcript_stem
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.messaging.transport import ConfiguredChannelTarget
from kiro_crew.session_map import SessionMap

OWNER = "123456789012345678"
DISCORD_DM = f"discord:kirocrew-conductor:direct:{OWNER}:gen5"
TELEGRAM_DM = f"telegram:kirocrew:direct:{OWNER}:gen4"
DM_CONVERSATIONS = {
    "discord": ChannelLink("discord", channel_id="dm-channel-4242"),
    "telegram": ChannelLink("telegram", channel_id=OWNER),
}
DM_PAIRINGS = {"discord": {"dm-channel-4242": OWNER}, "telegram": {OWNER: OWNER}}


class _Transport:
    """What the owner-DM predicate reads off a channel transport."""

    def __init__(self, channel_type: str) -> None:
        self.channel_type = channel_type
        self.capabilities = SimpleNamespace(
            supports_proactive_send=True, max_message_chars=4096, max_message_bytes=0
        )
        self.send_message = AsyncMock(return_value="mid-1")
        self.send_markdown = self.send_message
        self._pairings = DM_PAIRINGS[channel_type]

    def may_send_to(self, conversation_id: str, thread_id=None, principal: str = "") -> bool:
        return True

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        return [ConfiguredChannelTarget(f"user:{OWNER}", f"DM · {OWNER}")]

    def direct_peer_of(self, conversation_id: str) -> str:
        return self._pairings.get(conversation_id, "")


def _state(tmp_path, monkeypatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    origins: dict[str, ChannelLink] = {}
    state.sessions.set_origin_link = MagicMock(side_effect=origins.__setitem__)
    state.sessions.get_origin_link = MagicMock(side_effect=origins.get)
    state.push_slots_update = MagicMock()
    store = SessionMap()
    for name in (
        "set_slack_link",
        "get_slack_link",
        "clear_slack_link",
        "set_mirror_link",
        "get_mirror_link",
        "clear_mirror_link",
        "find_mirror_sessions",
        "mirror_accepts_inbound",
        "batched_save",
    ):
        setattr(state.sessions, name, getattr(store, name))
    state.sessions.mirror_opt_out = lambda key: False
    return state


def _dm_conductor(state, session_key: str) -> Any:
    """The channel-born DM tab, as ``surface_channel_session`` builds it, with its origin."""
    channel_type = session_key.split(":", 1)[0]
    state.register_channel_transport(_Transport(channel_type))
    slot = state.get_or_create_slot(
        transcript_stem(session_key), linked_session_key=session_key, channel_origin=True
    )
    conversation = DM_CONVERSATIONS[channel_type]
    state.sessions.set_slack_link(session_key, "", f"{channel_type}:{OWNER}")
    state.sessions.set_origin_link(session_key, conversation)
    state.sessions.set_mirror_link(session_key, conversation)
    return slot


def _board(conductor: str, state) -> None:
    """Two open items, each bound to a live worker tab that reported progress."""
    wl.ensure_conductor(conductor, goal="ship the release")
    for index in range(2):
        worker = f"chat-w{index}"
        state.get_or_create_slot(worker)
        item_id = wl.apply_conductor_action(
            conductor,
            "create",
            title=f"item {index}",
            acceptance={"kind": "file", "path": f"/srv/out/{index}.md"},
        )["item"].item_id
        wl.apply_conductor_action(conductor, "bind", item_id=item_id, worker_session_key=worker)
        wl.apply_worker_report(conductor, item_id, status="progress", summary="on it", artifacts={})


def _read(state, session_key: str, query: str) -> web.Response:
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "GET", "/api/work-ledger" + query, app=app, headers={"X-Session-Key": session_key}
    )
    request["internal_auth"] = True
    return asyncio.run(routes.api_work_ledger_get(request))


@pytest.fixture
def open_recognition(monkeypatch):
    """Recognition and the restricted-mode check are their own suites' subject."""

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)


@pytest.mark.parametrize("session_key", [DISCORD_DM, TELEGRAM_DM], ids=["discord", "telegram"])
@pytest.mark.parametrize("query", ["?compact=true", ""], ids=["compact", "full"])
def test_an_owner_dm_conductors_own_read_does_not_call_its_items_orphaned(
    tmp_path, monkeypatch, open_recognition, session_key, query
):
    state = _state(tmp_path, monkeypatch)
    slot = _dm_conductor(state, session_key)
    assert slot_history_key(slot) == session_key  # the key its MCP process presents
    _board(session_key, state)

    response = _read(state, session_key, query)
    assert response.status == 200, response.text
    rows = json.loads(response.text)["items"]
    assert len(rows) == 2 and all(row["state"] == "open" for row in rows)
    flagged = [row["item_id"] for row in rows if row["orphaned"]]
    assert flagged == [], (
        f"{session_key.split(':', 1)[0]} DM conductor reading from its live slot "
        f"{slot.key!r}: work_ledger_read{query or ' (full)'} flagged {len(flagged)} of "
        f"{len(rows)} open items orphaned ('your slot is gone')"
    )


def test_a_dashboard_conductor_whose_slot_is_gone_still_reads_orphaned(
    tmp_path, monkeypatch, open_recognition
):
    """The flag still fires for the case it exists for: no open slot for the board."""
    state = _state(tmp_path, monkeypatch)
    conductor = "chat-1-conductor"
    _board(conductor, state)
    # No tab is open for the board's conductor: its MCP process can still present its key.
    response = _read(state, conductor, "?compact=true")
    assert response.status == 200, response.text
    rows = json.loads(response.text)["items"]
    assert rows and all(row["orphaned"] for row in rows)

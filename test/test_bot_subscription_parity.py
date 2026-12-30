"""Who owns a Bot's MCP event subscription, pinned as it is before a Bot owns its own.

``docs/system-specs/modules/bot-subscription-parity.md`` states each case and names the
tests that pin the rest of the inbound path. Some cases here are gaps, not goals: a
change that closes one updates its test and that document together.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_events_mcp_source import _Holder, _Holders, _Inbox, _page, _sent, _source
from test_member_memory_adopt import _app, _create

from kiro_crew.channel_host.bot_inbox import address_of, bot_is_gone
from kiro_crew.dashboard.chat_utils_slots import effective_session_key, session_key_for
from kiro_crew.events.mcp_source import McpSource
from kiro_crew.members import member_slot_key

BOT = address_of("momo")
#: The session of the Bot's own thread, and the one its turns run on once its key changes.
FIRST = "dashboard:member-momo"
SECOND = "slack:1798000000.000100"
LISTED = [{"name": "thing.happened", "delivery": ["poll"], "inputSchema": {"type": "object"}}]


class _AnySession(_Holders):
    """Every session has the server attached, so only the row's owner tells them apart."""

    async def attached(self, session_key: str, server: str) -> bool:
        return server in self.servers

    async def ensure(self, session_key: str, server: str, **kwargs: Any) -> _Holder:
        return self.servers[server]

    async def release(self, session_key: str, server: str, **kwargs: Any) -> None:
        return None


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The crewmate routes past their independent owner check."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )

    async def _owner(request: Any, operation: Any) -> None:
        return None

    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.memory_admin.require_owner_dashboard_request", _owner
    )


async def _subscribe(
    source: McpSource,
    session: str,
    *,
    to: str = BOT,
    topic: str = "a",
    text: str = "Look.",
) -> str:
    held = await source.subscribe(session, to, "fake", "thing.happened", {"topic": topic}, text)
    return str(held["id"])


async def _listed(source: McpSource, session: str, to: str = BOT) -> list[str]:
    return [row["id"] for row in (await source.rows(session, to))["rows"]]


def test_the_bots_thread_keeps_its_session_key_until_it_is_linked_or_its_store_changes() -> None:
    plain = SimpleNamespace(key=member_slot_key("momo"), linked_session_key="")
    # A new conversation in the same thread is the same slot, so the same key.
    assert effective_session_key(plain) == FIRST
    linked = SimpleNamespace(key=plain.key, linked_session_key=SECOND)
    assert effective_session_key(linked) == SECOND
    # The thread of a Bot with a private memory store is another slot of the same Bot.
    assert session_key_for(member_slot_key("momo", "momo-2")) != FIRST


@pytest.mark.asyncio
async def test_under_the_same_session_key_a_restart_keeps_control_of_the_row(
    tmp_path: Path,
) -> None:
    before = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(before, FIRST)
    await before.close()
    after = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    assert await _listed(after, FIRST) == [row]
    assert await after.cancel(FIRST, BOT, row) is True
    assert await _listed(after, FIRST) == []
    await after.close()


@pytest.mark.asyncio
async def test_under_a_changed_session_key_the_row_still_delivers_to_the_bot_it_cannot_control(
    tmp_path: Path,
) -> None:
    """Gap: the address is the Bot's, the owner is the session that subscribed."""
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST)
    assert await _listed(source, SECOND) == []
    assert await source.cancel(SECOND, BOT, row) is False
    await source.on_page(row, _page("e1"), "c1", False)
    await _sent(source)
    assert len(inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_subscribing_again_under_a_changed_key_delivers_twice_per_event(
    tmp_path: Path,
) -> None:
    """Gap: one event gives two inbox deliveries, not necessarily two turns."""
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}))
    rows = [await _subscribe(source, FIRST), await _subscribe(source, SECOND)]
    assert rows[0] != rows[1]
    for row in rows:
        await source.on_page(row, _page("e1"), "c1", False)
    await _sent(source)
    assert len({event["id"] for event in inbox.events}) == 2
    await source.close()


@pytest.mark.asyncio
async def test_changed_arguments_add_a_row_and_changed_text_replaces_it(tmp_path: Path) -> None:
    """Gap: narrowing a filter leaves the wider listener on until it is cancelled."""
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": holder}))
    wide = await _subscribe(source, FIRST, topic="all")
    assert await _subscribe(source, FIRST, topic="all", text="Look twice.") == wide
    stored = source._events.get(wide)
    assert stored is not None and stored["source"]["instruction"] == "Look twice."
    narrow = await _subscribe(source, FIRST, topic="mentions")
    assert wide != narrow
    assert set(holder.polls) == {wide, narrow}
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("asked_between", [False, True])
async def test_a_bot_that_adopts_a_kept_store_inherits_a_row_nothing_asked_about_meanwhile(
    tmp_path: Path, asked_between: bool
) -> None:
    """Gap: the adopting Bot has the deleted one's id, so its address and thread key too.
    The row ends only if a check runs while no Bot has that id."""

    async def gone(address: str) -> bool:
        return bot_is_gone(address.removeprefix("bot:"))

    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}), gone=gone)
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        store, slug = made["memory_store"], made["member_id"]
        thread = session_key_for(member_slot_key(slug, store))
        row = await _subscribe(source, thread, to=address_of(slug))
        assert (await client.delete("/api/agents/reviewer")).status == 200
        if asked_between:
            assert await source.may_poll(row, fresh=True) is False
        adopted = await _create(client, "scout", adopt_memory_store=store)
        assert adopted.status == 200, await adopted.text()
        assert (await adopted.json())["member_id"] == slug
    kept = [] if asked_between else [row]
    assert await source.may_poll(row, fresh=True) is bool(kept)
    assert await _listed(source, thread, address_of(slug)) == kept
    await source.close()

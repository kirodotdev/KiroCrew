"""Who owns a Bot's MCP event subscription.

``docs/system-specs/modules/bot-subscription-parity.md`` states each case and names the
tests that pin the rest of the inbound path. A row made from a Bot's own thread is owned
by the Bot's ``bot_id`` alone (``events/bot_rows.py``); a row with no owner (a chat's, or one made
before owners) is its session's. Some cases here are gaps, not goals: a change that
closes one updates its test and that document together.
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_events_mcp_source import _halt, _Holder, _Holders, _Inbox, _page, _sent, _source
from test_member_memory_adopt import _app, _create

from kiro_crew.channel_host.bot_id import caller_owner, owner_at
from kiro_crew.channel_host.bot_inbox import address_of, bot_is_gone
from kiro_crew.dashboard.chat_utils_slots import effective_session_key, session_key_for
from kiro_crew.events import local as local_events
from kiro_crew.events.api import Refused
from kiro_crew.events.mcp_source import McpSource
from kiro_crew.members import member_slot_key

BOT = address_of("momo")
#: The session of the Bot's own thread, and the one its turns run on once its key changes.
FIRST = "dashboard:member-momo"
SECOND = "slack:1798000000.000100"
#: The key of the same Bot's thread once its memory store changed.
OTHER_STORE = session_key_for(member_slot_key("momo", "momo-2"))
OWNER = "bot_" + uuid.UUID(int=1, version=4).hex
#: Two other Bots' ``bot_id``s: another Bot's, and the one a Bot that adopted momo's store has.
OTHER = "bot_" + uuid.UUID(int=2, version=4).hex
ADOPTER = "bot_" + uuid.UUID(int=3, version=4).hex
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


def _owners_turn() -> bool:
    """The Bot's owner's own turn calls (``dashboard.owner_turn``)."""
    return True


async def _subscribe(
    source: McpSource,
    session: str,
    *,
    to: str = BOT,
    topic: str = "a",
    text: str = "Look.",
    owner: str = "",
) -> str:
    held = await source.subscribe(
        session,
        to,
        "fake",
        "thing.happened",
        {"topic": topic},
        text,
        owner=owner,
        owner_turn=_owners_turn,
    )
    return str(held["id"])


async def _listed(source: McpSource, session: str, to: str = BOT, owner: str = "") -> list[str]:
    return [row["id"] for row in (await source.rows(session, to, owner=owner))["rows"]]


async def _owner_is(address: str) -> str:
    """``owner_now``: the Bot at *address* still has the ``bot_id`` :data:`OWNER`."""
    return OWNER if address == BOT else ""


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
async def test_under_a_changed_session_key_a_row_made_before_owners_cannot_be_controlled(
    tmp_path: Path,
) -> None:
    """Gap kept: a row with no owner is its session's, so it still delivers to the Bot
    and the Bot cannot list or cancel it from another key."""
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST)
    assert await _listed(source, SECOND, owner=OWNER) == []
    assert await source.cancel(SECOND, BOT, row, owner=OWNER, owner_turn=_owners_turn) is False
    await source.on_page(row, _page("e1"), "c1", False)
    await _sent(source)
    assert len(inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("second", [SECOND, OTHER_STORE], ids=["linked", "changed_store"])
async def test_under_a_changed_session_key_the_bot_lists_and_cancels_its_own_row(
    tmp_path: Path, second: str
) -> None:
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST, owner=OWNER)
    assert await _listed(source, second, owner=OWNER) == [row]
    assert await source.cancel(second, BOT, row, owner=OWNER, owner_turn=_owners_turn) is True
    assert await _listed(source, FIRST, owner=OWNER) == []
    await source.close()


@pytest.mark.asyncio
async def test_after_a_restart_under_a_changed_key_the_bot_still_controls_its_row(
    tmp_path: Path,
) -> None:
    before = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(before, FIRST, owner=OWNER)
    await before.close()
    after = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    assert await _listed(after, SECOND, owner=OWNER) == [row]
    assert await after.cancel(SECOND, BOT, row, owner=OWNER, owner_turn=_owners_turn) is True
    await after.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", OWNER], ids=["made_before_owners", "owned"])
async def test_subscribing_again_under_a_changed_key(tmp_path: Path, owner: str) -> None:
    """Owned: the same call from another of the Bot's sessions names the same row and
    replaces its text; it polls on through the session that made it, so one event wakes
    once. Gap kept for a row with no owner: two rows, two inbox deliveries (not
    necessarily two turns)."""
    inbox = _Inbox()
    holder = _Holder(LISTED)
    source = _source(tmp_path, inbox, _AnySession({"fake": holder}), owner_now=_owner_is)
    rows = [
        await _subscribe(source, FIRST, owner=owner),
        await _subscribe(source, SECOND, owner=owner, text="Look again."),
    ]
    for row in set(rows):
        await source.on_page(row, _page("e1"), "c1", False)
    await _sent(source)
    assert len(set(rows)) == len(holder.polls) == len(inbox.events) == (1 if owner else 2)
    if owner:
        stored = source._events.get(rows[0])
        assert stored is not None and stored["made_by"] == FIRST
        assert stored["source"]["instruction"] == "Look again."
    await source.close()


@pytest.mark.asyncio
async def test_the_same_call_from_its_session_names_a_row_made_before_owners(
    tmp_path: Path,
) -> None:
    """After the upgrade the Bot's thread passes its owner, but a live row that session
    made before owners is the one the call names: its text is replaced, no second row."""
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": holder}))
    legacy = await _subscribe(source, FIRST)
    assert await _subscribe(source, FIRST, owner=OWNER, text="Look twice.") == legacy
    stored = source._events.get(legacy)
    assert stored is not None and stored["source"]["instruction"] == "Look twice."
    assert "owner" not in stored["source"] and list(holder.polls) == [legacy]
    # Ended, it is not the one named: a new owned row starts.
    await source.cancel(FIRST, BOT, legacy)
    assert await _subscribe(source, FIRST, owner=OWNER) != legacy
    await source.close()


@pytest.mark.asyncio
async def test_a_row_made_before_owners_cancelled_while_it_is_made_again_is_not_remade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found live before the row lock, gone under it: the call is refused, so no new row
    without an owner is made for the Bot; the next call makes the Bot's own."""
    from kiro_crew.events import bot_rows

    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    with monkeypatch.context() as patch:
        patch.setattr(bot_rows, "made_before_owners", lambda events, row_id: True)
        with pytest.raises(Refused) as refused:
            await _subscribe(source, FIRST, owner=OWNER)
    assert refused.value.code == "unavailable"
    assert source._events.all_rows() == []
    row = await _subscribe(source, FIRST, owner=OWNER)
    stored = source._events.get(row)
    assert stored is not None and stored["source"]["owner"] == OWNER
    # What keeps a lost bot_id from being written anew (``bot_id.owner_to_subscribe``):
    # live rows only, so an ended one never locks the Bot out.
    assert source.owns_rows(BOT) is True and source.owns_rows("inbox:chat") is False
    assert source._events.set_health(row, "gone", "the server ended it") is True
    assert source.owns_rows(BOT) is False
    await source.close()


@pytest.mark.asyncio
async def test_a_bots_row_whose_bot_id_cannot_be_told_is_kept_and_sends_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A Bot whose ``bot_id`` is missing, not one this build wrote (a hand edit, a
    whole-file save from an older read) or shared with another entry answers None: its row
    stays, holds what it owes, and ends only once another ``bot_id`` is known to be the
    Bot's."""
    inbox = _Inbox()
    now: list[Any] = [None]

    async def owner_now(address: str) -> Any:
        return now[0]

    holders = _AnySession({"fake": _Holder(LISTED)})
    # A sender that cannot tell waits to try again; here that wait ends it.
    source = _source(tmp_path, inbox, holders, owner_now=owner_now, sleep=_halt)
    row = await _subscribe(source, FIRST, owner=OWNER)
    await source.on_page(row, _page("e1"), "c1", False)
    with caplog.at_level("WARNING", logger="kiro_crew.events.mcp_source"):
        await _sent(source)
        source._send_soon(row)  # A second try is not said again.
        await _sent(source)
    waits = [r for r in caplog.records if "bot_id cannot be read" in r.getMessage()]
    assert len(waits) == 1 and waits[0].exc_info is None
    await source.close()
    assert inbox.events == []
    assert source._events.outbox_size(row) == 1
    source = _source(tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}), owner_now=owner_now)
    # A fresh check keeps it: it waits for what it owes, it does not end.
    assert await source.may_poll(row, fresh=True) is False
    assert source._events.get(row) is not None
    now[0] = OWNER
    source._send_soon(row)
    await _sent(source)
    assert len(inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_made_again_from_another_session_a_paused_row_says_it_is_paused(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST, owner=OWNER)
    assert source._events.set_health(row, "paused", "20 wakes today") is True
    held = await source.subscribe(
        SECOND,
        BOT,
        "fake",
        "thing.happened",
        {"topic": "a"},
        "Look.",
        owner=OWNER,
        owner_turn=_owners_turn,
    )
    assert held["id"] == row and held["paused"].startswith("until ")
    assert held["paused"].endswith("(20 wakes today)")
    await source.close()


@pytest.mark.asyncio
async def test_the_same_call_at_once_from_two_of_the_bots_sessions_names_one_row(
    tmp_path: Path,
) -> None:
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": holder}))
    made = await asyncio.gather(
        _subscribe(source, FIRST, owner=OWNER), _subscribe(source, SECOND, owner=OWNER)
    )
    assert made[0] == made[1]
    assert list(holder.polls) == [made[0]]
    assert await _listed(source, FIRST, owner=OWNER) == [made[0]]
    await source.close()


@pytest.mark.asyncio
async def test_another_bot_cannot_list_or_cancel_a_bots_row(tmp_path: Path) -> None:
    """The other Bot is told what an unknown id gets: nothing says the row exists."""
    other = OTHER
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST, owner=OWNER)
    assert await _listed(source, "dashboard:member-scout", owner=other) == []
    # The same slug with another bot_id (an adopter) is another Bot too.
    assert await _listed(source, FIRST, owner=ADOPTER) == []
    assert await source.cancel(SECOND, BOT, row, owner=other) is False
    assert await source.cancel(FIRST, BOT, row, owner=ADOPTER) is False
    # Its session acting as no Bot (the owner could not be read) does not control it.
    assert await source.cancel(FIRST, BOT, row) is False
    assert await source.cancel(SECOND, BOT, "sub_unknown", owner=other) is False
    assert await _listed(source, FIRST, owner=OWNER) == [row]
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
async def test_the_row_limit_counts_a_bots_rows_per_session_that_made_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ROWS_PER_MAKER`` counts ``made_by``, as before owners: a Bot's rows count toward
    the session that last subscribed each, not toward the Bot across its sessions."""
    monkeypatch.setitem(local_events.ROWS_PER_MAKER, "mcp", 1)
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    await _subscribe(source, FIRST, topic="a", owner=OWNER)
    with pytest.raises(Refused) as refused:
        await _subscribe(source, FIRST, topic="b", owner=OWNER)
    assert refused.value.code == "limit"
    await _subscribe(source, SECOND, topic="b", owner=OWNER)
    assert len(await _listed(source, SECOND, owner=OWNER)) == 2
    await source.close()


@pytest.mark.asyncio
async def test_a_build_that_does_not_read_owners_opens_the_store_and_sees_a_session_row(
    tmp_path: Path,
) -> None:
    """No store version bump: the owner is one more key in the row's ``source`` JSON, and
    the columns an earlier build reads (``made_by``, ``to_address``) hold what they did."""
    source = _source(tmp_path, _Inbox(), _AnySession({"fake": _Holder(LISTED)}))
    row = await _subscribe(source, FIRST, owner=OWNER)
    await source.close()
    db = sqlite3.connect(tmp_path / "events.db")
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        made_by, to = db.execute(
            "SELECT made_by, to_address FROM subscription WHERE id=?", (row,)
        ).fetchone()
    finally:
        db.close()
    assert (made_by, to) == (FIRST, BOT)
    events = local_events.LocalEvents(tmp_path / "events.db", _Inbox())
    # The earlier build's list query: the session that made the row sees it.
    assert [r["id"] for r in events.page(owner=FIRST, to=BOT)["rows"]] == [row]


@pytest.mark.asyncio
@pytest.mark.parametrize("adopter_subscribed", [False, True])
async def test_a_bot_that_adopts_a_kept_store_gets_none_of_the_deleted_bots_rows(
    tmp_path: Path, adopter_subscribed: bool
) -> None:
    """The adopting Bot has the deleted one's ``member_id``, address and thread key, but not
    its ``bot_id``: it lists none of its rows, cannot cancel one, and no event wakes it."""

    async def gone(address: str) -> bool:
        return bot_is_gone(address.removeprefix("bot:"))

    inbox = _Inbox()
    source = _source(
        tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}), gone=gone, owner_now=owner_at
    )
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        store, slug = made["memory_store"], made["member_id"]
        address = address_of(slug)
        thread = session_key_for(member_slot_key(slug, store))
        owner = await caller_owner(address, subscribing=True)
        row = await _subscribe(source, thread, to=address, owner=owner)
        assert await _listed(source, thread, address, owner=owner) == [row]
        assert (await client.delete("/api/agents/reviewer")).status == 200
        adopted = await _create(client, "scout", adopt_memory_store=store)
        assert adopted.status == 200, await adopted.text()
        assert (await adopted.json())["member_id"] == slug
        now = await caller_owner(address, subscribing=adopter_subscribed)
    assert now != owner
    assert await _listed(source, thread, address, owner=now) == []
    assert await source.cancel(thread, address, row, owner=now) is False
    # Before any fresh check, an event of the old row still reaches no one.
    await source.on_page(row, _page("e1"), "c1", False)
    await _sent(source)
    assert inbox.events == []
    assert await source.may_poll(row, fresh=True) is False
    assert source._events.get(row) is None
    await source.close()


@pytest.mark.asyncio
async def test_a_deleted_bots_row_wakes_no_one_and_a_new_bot_of_its_name_owns_none(
    tmp_path: Path,
) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _AnySession({"fake": _Holder(LISTED)}), owner_now=owner_at)
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        address = address_of(made["member_id"])
        thread = session_key_for(member_slot_key(made["member_id"], made["memory_store"]))
        owner = await caller_owner(address, subscribing=True)
        row = await _subscribe(source, thread, to=address, owner=owner)
        assert (await client.delete("/api/agents/reviewer")).status == 200
        await source.on_page(row, _page("e1"), "c1", False)
        await _sent(source)
        assert inbox.events == []
        again = await (await _create(client, "reviewer")).json()
        fresh = await caller_owner(address_of(again["member_id"]), subscribing=True)
    assert fresh != owner
    assert await source.may_poll(row, fresh=True) is False
    assert source._events.get(row) is None
    await source.close()

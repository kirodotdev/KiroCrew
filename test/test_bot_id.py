"""A Bot's ``bot_id``: written once, kept through edits and restarts, never shared.

This is the Crew config field ``agents.<name>.bot_id``, not Slack's or WeCom's bot id.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_member_memory_adopt import _create

from kiro_crew.channel_host import bot_id as bot_id_mod
from kiro_crew.channel_host.bot_id import caller_owner, current_owner, owner_at, stale
from kiro_crew.channel_host.bot_inbox import address_of
from kiro_crew.events.api import Refused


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


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_delete,
        api_kirocrew_agent_update,
        api_kirocrew_agents_create,
    )

    app = web.Application()
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app.router.add_delete("/api/agents/{name}", api_kirocrew_agent_delete)
    return app


def _reload() -> None:
    """A later read sees the file, as a restart would."""
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()


def _set_bot_id(name: str, value: Any) -> None:
    """Write the Bot *name*'s entry as a hand edit or an older build would: *value*, or
    no ``bot_id`` key at all for :data:`ABSENT`."""
    from kiro_crew.config.loader import update_config_locked

    def mutate(data: dict) -> dict:
        entry = data["agents"][name]
        entry.pop("bot_id", None)
        if value is not ABSENT:
            entry["bot_id"] = value
        return data

    update_config_locked(mutate=mutate)
    _reload()


ABSENT = object()
#: The one form a ``bot_id`` takes.
_FORM = re.compile(r"bot_[0-9a-f]{32}")
#: The ``bot_id`` of a Bot whose entry was written by hand, in the accepted form.
HAND_WRITTEN = "bot_" + uuid.UUID(int=7, version=4).hex
#: A fixed UUID v4, so the cases below are the same in every test worker.
_V4 = uuid.UUID("b0e1c2d3-a4f5-4a6b-9c7d-e8f9a0b1c2d3").hex


def _stored(name: str) -> Any:
    from kiro_crew.config.loader import config_path

    return json.loads(config_path().read_text())["agents"][name].get("bot_id", ABSENT)


@pytest.mark.asyncio
async def test_each_create_writes_a_new_bot_id_and_an_adopter_gets_its_own() -> None:
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        slug = made["member_id"]
        first = current_owner(slug)
        assert first is not None and _FORM.fullmatch(first) and slug not in first
        assert await caller_owner(address_of(slug), subscribing=True) == first
        assert (await client.delete("/api/agents/reviewer")).status == 200
        assert current_owner(slug) == ""
        adopted = await _create(client, "scout", adopt_memory_store=made["memory_store"])
        assert adopted.status == 200, await adopted.text()
    _reload()
    second = current_owner(slug)
    assert second is not None and _FORM.fullmatch(second) and second != first


@pytest.mark.asyncio
async def test_a_bot_made_before_bot_id_gets_one_at_its_first_subscribe() -> None:
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_bot_id("reviewer", ABSENT)
    address = address_of(slug)
    # Its owner cannot be told yet: it owns no row, and acts as its session.
    assert current_owner(slug) is None
    assert await caller_owner(address) == ""
    owner = await caller_owner(address, subscribing=True)
    assert _FORM.fullmatch(owner) and slug not in owner
    _reload()
    assert await owner_at(address) == owner
    assert await caller_owner(address, subscribing=True) == owner


@pytest.mark.asyncio
async def test_two_first_subscribes_at_once_write_one_bot_id() -> None:
    """Only a call that read the entry with no ``bot_id`` writes one, and only while it
    still has none: the others are refused and asked to try again, never handed one they
    did not read."""
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_bot_id("reviewer", ABSENT)
    made = await asyncio.gather(
        *(caller_owner(address_of(slug), subscribing=True) for _ in range(4)),
        return_exceptions=True,
    )
    won = [owner for owner in made if isinstance(owner, str)]
    assert len(set(won)) == 1
    assert all(
        isinstance(lost, Refused) and lost.code == "unavailable" for lost in made if lost not in won
    )
    _reload()
    assert current_owner(slug) == won[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [ABSENT, ""], ids=["absent", "empty"])
async def test_a_bot_with_no_bot_id_that_still_owns_rows_gets_none_written(value: Any) -> None:
    """Its ``bot_id`` was lost (a whole-record save from an older read writes ``""``): a
    new one would end the rows it owns, so none is written until it is put back."""
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_bot_id("reviewer", value)
    with pytest.raises(Refused):
        await caller_owner(address_of(slug), subscribing=True, owns_rows=lambda: True)
    assert _stored("reviewer") == value
    # With no row owned there, the empty one a seeded default Bot carries is written.
    owner = await caller_owner(address_of(slug), subscribing=True, owns_rows=lambda: False)
    assert _FORM.fullmatch(owner) and slug not in owner


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        None,
        7,
        "not-an-id",
        _V4,  # no prefix
        "bot_" + _V4[:31],
        "bot_" + _V4.upper(),
        "bot_" + _V4 + "0",
        "bot_" + _V4[:12] + "1" + _V4[13:],  # a UUID of another version
        "bot_" + _V4[:16] + "0" + _V4[17:],  # not the RFC 4122 variant
        "bot_" + "0" * 32,
    ],
)
async def test_a_bot_id_this_build_did_not_write_is_unknown_and_never_written_over(
    value: Any,
) -> None:
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_bot_id("reviewer", value)
    assert current_owner(slug) is None
    assert await owner_at(address_of(slug)) is None
    with pytest.raises(Refused) as refused:
        await caller_owner(address_of(slug), subscribing=True)
    assert refused.value.code == "unavailable"
    assert _stored("reviewer") == value


@pytest.mark.asyncio
async def test_a_rename_or_an_edit_keeps_the_bot_id() -> None:
    """A rename, or any update written from a config read before the ``bot_id``, keeps it."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import persist_member_config

    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
        _set_bot_id("reviewer", ABSENT)
        stale = KiroCrewConfig.load()
        owner = await caller_owner(address_of(slug), subscribing=True)
        renamed = await client.put("/api/agents/reviewer", json={"display_name": "Reviewer 2"})
        assert renamed.status == 200, await renamed.text()
        _reload()
        assert current_owner(slug) == owner
        # The whole record of a snapshot that never saw the bot_id.
        await asyncio.to_thread(
            persist_member_config,
            stale,
            "reviewer",
            expected_store=stale.agents["reviewer"].memory_store,
        )
    _reload()
    assert current_owner(slug) == owner


@pytest.mark.asyncio
async def test_a_config_not_read_whole_answers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_id_mod, "_whole_config", lambda: None)
    assert current_owner("momo") is None
    assert await owner_at(address_of("momo")) is None
    # A list or a cancel acts as the session alone; a subscribe is refused.
    assert await caller_owner(address_of("momo")) == ""
    with pytest.raises(Refused) as refused:
        await caller_owner(address_of("momo"), subscribing=True)
    assert refused.value.code == "unavailable"


@pytest.mark.asyncio
async def test_a_chat_address_has_no_owner() -> None:
    assert await owner_at("inbox:chat") == ""
    assert await caller_owner("inbox:chat", subscribing=True) == ""


@pytest.mark.asyncio
async def test_two_entries_holding_one_bot_id_own_nothing() -> None:
    """A config entry copied by hand carries the other Bot's ``bot_id``: neither Bot is
    its owner, so both read as unknown (their rows wait) and neither may subscribe."""
    async with TestClient(TestServer(_app())) as client:
        first = (await (await _create(client, "reviewer")).json())["member_id"]
        second = (await (await _create(client, "scout")).json())["member_id"]
    _reload()
    shared = current_owner(first)
    assert shared is not None and current_owner(second) not in (None, shared)
    _set_bot_id("scout", shared)
    for slug in (first, second):
        assert current_owner(slug) is None
        assert stale(address_of(slug), shared) is None
        with pytest.raises(Refused):
            await caller_owner(address_of(slug), subscribing=True)
    _set_bot_id("scout", bot_id_mod.new_bot_id())
    assert current_owner(first) == shared


@pytest.mark.asyncio
async def test_the_address_tells_a_gone_bot_from_one_whose_bot_id_cannot_be_read() -> None:
    """The owner is the ``bot_id`` alone, so the row's address ``bot:<slug>`` names the Bot
    to compare it with: a Bot still there with no readable ``bot_id`` is unknown (its rows
    wait), a Bot that is gone, or another ``bot_id`` at that address, is stale."""
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        other = (await (await _create(client, "scout")).json())["member_id"]
        slug = made["member_id"]
        _reload()
        owner = current_owner(slug)
        assert owner is not None
        assert stale(address_of(slug), owner) is False
        # The right bot_id at another Bot's address is not that Bot's.
        assert stale(address_of(other), owner) is True
        _set_bot_id("reviewer", "")
        assert stale(address_of(slug), owner) is None
        assert (await client.delete("/api/agents/reviewer")).status == 200
    _reload()
    assert stale(address_of(slug), owner) is True
    assert stale("inbox:chat", owner) is True


def test_a_new_bot_id_is_bot_and_a_uuid_v4_and_never_repeats() -> None:
    made = {bot_id_mod.new_bot_id() for _ in range(1000)}
    assert len(made) == 1000
    for value in made:
        assert _FORM.fullmatch(value)
        part = uuid.UUID(hex=value.removeprefix("bot_"))
        assert part.version == 4 and part.hex == value.removeprefix("bot_")
        assert bot_id_mod._valid(value)
    # A hand-written UUID v4 in the same form is accepted too.
    assert bot_id_mod._valid(HAND_WRITTEN)


@pytest.mark.asyncio
async def test_a_standing_bot_id_fault_is_logged_once_per_bot_and_again_when_it_returns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every owner check reads the Bot's ``bot_id``, so a fault that lasts is logged once
    when it starts, not once per check; once the ``bot_id`` reads right, a fault that
    comes back is logged again. The answers are the same as with no log at all."""
    async with TestClient(TestServer(_app())) as client:
        first = (await (await _create(client, "reviewer")).json())["member_id"]
        second = (await (await _create(client, "scout")).json())["member_id"]
    _reload()
    own = current_owner(first)
    assert own is not None

    def said(word: str) -> int:
        return sum(word in r.getMessage() for r in caplog.records)

    with caplog.at_level("WARNING", logger="kiro_crew.channel_host.bot_id"):
        _set_bot_id("scout", own)  # shared
        assert [current_owner(first) for _ in range(5)] == [None] * 5
        assert said("shares its bot_id") == 1
        # The other Bot that holds it is its own fault, logged once too.
        assert [current_owner(second) for _ in range(3)] == [None] * 3
        assert said("shares its bot_id") == 2
        _set_bot_id("scout", bot_id_mod.new_bot_id())  # cleared
        assert current_owner(first) == own
        _set_bot_id("scout", own)  # back again
        current_owner(first)
        current_owner(first)
        assert said("shares its bot_id") == 3

        _set_bot_id("scout", bot_id_mod.new_bot_id())
        _set_bot_id("reviewer", "not-an-id")  # not written by this build
        for _ in range(4):
            assert current_owner(first) is None
        assert said("did not write") == 1

        _set_bot_id("reviewer", ABSENT)  # missing while it owns rows
        for _ in range(3):
            with pytest.raises(Refused):
                await caller_owner(address_of(first), subscribing=True, owns_rows=lambda: True)
        assert said("no bot_id but owns subscriptions") == 1
    mine = [r for r in caplog.records if r.name == "kiro_crew.channel_host.bot_id"]
    assert len(mine) == 5 and not any(r.exc_info for r in mine)


@pytest.mark.asyncio
async def test_a_good_read_on_the_subscribe_path_clears_a_fault_so_its_return_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A subscribe that reads the Bot's ``bot_id`` right forgets its fault, as an owner
    check does, so the same fault coming back is logged again; a subscribe that meets a
    fault logs it once, as an owner check does."""
    async with TestClient(TestServer(_app())) as client:
        first = (await (await _create(client, "reviewer")).json())["member_id"]
        await _create(client, "scout")
    _reload()
    own = current_owner(first)
    assert own is not None
    address = address_of(first)

    def said(word: str) -> int:
        return sum(word in r.getMessage() for r in caplog.records)

    with caplog.at_level("WARNING", logger="kiro_crew.channel_host.bot_id"):
        _set_bot_id("scout", own)  # shared
        for _ in range(3):
            with pytest.raises(Refused):
                await caller_owner(address, subscribing=True)
        assert current_owner(first) is None
        assert said("shares its bot_id") == 1
        _set_bot_id("scout", bot_id_mod.new_bot_id())
        assert await caller_owner(address, subscribing=True) == own  # the only good read
        _set_bot_id("scout", own)  # back again
        assert current_owner(first) is None
        assert said("shares its bot_id") == 2

        _set_bot_id("scout", bot_id_mod.new_bot_id())
        _set_bot_id("reviewer", "not-an-id")
        for _ in range(3):
            with pytest.raises(Refused):
                await caller_owner(address, subscribing=True)
        assert said("did not write") == 1

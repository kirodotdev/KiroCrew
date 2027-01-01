"""A Bot's remote (url) server under ``event_subscriptions.bot_bindings``: a pin covers only
servers this Kiro Crew runs on its own machine, so with the switch on a new subscribe is
refused and a row made while it was off waits, both saying why; with it off, as on main."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest
from test_remote_mcp_events_bot import (  # noqa: F401 - fixtures
    ARGS,
    BOT,
    COMMENTS,
    LATER,
    OWNER,
    SERVER,
    SESSION,
    _Inbox,
    _Owner,
    _owners_turn,
    _subscribe,
    owner,
    server,
)
from test_remote_mcp_events_subscribe import (  # noqa: F401 - fixtures
    Gateway,
    _a_signing_key,
    _no_leftover_links,
    _remote_names,
)

from kiro_crew.events.api import Refused
from kiro_crew.events.bot_bindings import BotBindings
from kiro_crew.testing.wait import async_wait_until

#: The words that would send the owner down a path that cannot work here.
_NO_WAY = ("approve", "resume", "restart it", "once it restarts", "subscribe again")


def _gateway(tmp_path: Path, fake: Any, inbox: _Inbox, owner_now: _Owner, switch: dict) -> Gateway:
    gw = Gateway(tmp_path, fake, inbox, owner_now=owner_now)

    async def launch_of(_session_key: str, _server: str) -> Optional[dict[str, str]]:
        return None  # As the gateway reads it: a url server has no launch on this machine.

    gw.source._bindings = BotBindings(launch_of, lambda: switch["on"])
    return gw


def _says_why(text: str) -> None:
    assert "remote server" in text and "its own machine" in text, text
    assert "will not help" in text and "with that switch off" in text, text
    lowered = text.lower()
    assert not any(word in lowered for word in _NO_WAY), text


@pytest.mark.asyncio
async def test_with_the_switch_on_a_bots_remote_subscribe_is_refused_saying_why(
    tmp_path: Path, server: Any, owner: _Owner  # noqa: F811 - fixtures
) -> None:
    inbox = _Inbox()
    gw = await _gateway(tmp_path, server, inbox, owner, {"on": True}).start()
    try:
        with pytest.raises(Refused) as refused:
            await gw.source.subscribe(
                SESSION,
                BOT,
                SERVER,
                COMMENTS,
                dict(ARGS),
                "read it",
                owner=OWNER,
                owner_turn=_owners_turn,
            )
        assert refused.value.code == "source_unproven"
        _says_why(refused.value.reason)
        assert (await gw.source.rows(LATER, BOT, owner=OWNER))["rows"] == []
    finally:
        await gw.stop()


@pytest.mark.asyncio
async def test_a_remote_row_made_with_the_switch_off_waits_while_it_is_on(
    tmp_path: Path, server: Any, owner: _Owner  # noqa: F811 - fixtures
) -> None:
    """Made with the switch off, it wakes the Bot. The switch goes on and the gateway
    restarts: it wakes nobody, unpinned, and says why. The switch off again: it wakes."""
    inbox = _Inbox()
    switch = {"on": False}
    first = await _gateway(tmp_path, server, inbox, owner, switch).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    server.emit_event(COMMENTS, ARGS, "ev-off")
    await async_wait_until(lambda: len(inbox.to(BOT)) == 1)
    await first.stop()

    switch["on"] = True
    second = await _gateway(tmp_path, server, inbox, owner, switch).start()
    try:
        await async_wait_until(
            lambda: "remote server" in (second.events.get(row_id) or {}).get("reason", ""),
            off_loop=True,
            describe=lambda: str(second.events.get(row_id)),
        )
        row = second.row(row_id)
        assert row["health"] == "retrying" and "pin" not in row["source"]
        _says_why(row["reason"])
        server.emit_event(COMMENTS, ARGS, "ev-on")
        assert len(inbox.to(BOT)) == 1
        # The owner's own subscribe of it, from the chat that made it or another of the
        # Bot's chats, is refused with the same reason.
        for session in (SESSION, LATER):
            with pytest.raises(Refused) as refused:
                await second.source.subscribe(
                    session,
                    BOT,
                    SERVER,
                    COMMENTS,
                    dict(ARGS),
                    "read it",
                    owner=OWNER,
                    owner_turn=_owners_turn,
                )
            assert refused.value.code == "source_unproven", session
            _says_why(refused.value.reason)
    finally:
        await second.stop()

    switch["on"] = False
    third = await _gateway(tmp_path, server, inbox, owner, switch).start()
    try:
        server.emit_event(COMMENTS, ARGS, "ev-off-again")
        await async_wait_until(lambda: len(inbox.to(BOT)) >= 2)
        assert "remote server" not in third.row(row_id)["reason"]
    finally:
        await third.stop()


@pytest.mark.asyncio
async def test_an_event_owed_when_the_switch_goes_on_wakes_nobody(
    tmp_path: Path, server: Any, owner: _Owner  # noqa: F811 - fixtures
) -> None:
    """Stored while the switch was off and still owed (the inbox was away) when the switch
    went on and the gateway restarted: it is dropped, saying why, and wakes nobody."""
    inbox = _Inbox()
    switch = {"on": False}
    first = await _gateway(tmp_path, server, inbox, owner, switch).start()
    row_id = await _subscribe(first)
    await async_wait_until(lambda: server.event_stream_count() == 1)
    inbox.down = True
    server.emit_event(COMMENTS, ARGS, "ev-owed")
    await async_wait_until(
        lambda: first.events.outbox_size(row_id) == 1,
        off_loop=True,
        describe=lambda: str(first.events.get(row_id)),
    )
    await first.stop()

    inbox.down = False
    switch["on"] = True
    second = await _gateway(tmp_path, server, inbox, owner, switch).start()
    try:
        await async_wait_until(
            lambda: second.events.outbox_size(row_id) == 0,
            off_loop=True,
            describe=lambda: str(second.events.get(row_id)),
        )
        assert inbox.to(BOT) == []
        _says_why(second.row(row_id)["reason"])
    finally:
        await second.stop()

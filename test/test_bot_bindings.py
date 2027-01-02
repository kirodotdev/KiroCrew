"""The owner's approval of a Bot's event source (``events/bot_bindings.py``).

Behind ``mcp_gateway.event_subscriptions.bot_bindings``. A Bot's row is made with the
owner's pin of its server (command and env fingerprints, the event type's schema), made by
the owner's own subscribe call and checked before every poll. Rows are driven as the
holder drives them: a page is read only after ``may_poll`` said yes.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from fake_pool_mcp_server import recorded
from test_events_mcp_source import SCHEMA, _Holder, _Holders, _Inbox, _page, _sent, _source

from kiro_crew.channel_host.bot_inbox import address_of
from kiro_crew.events import bot_bindings
from kiro_crew.events import local as local_events
from kiro_crew.events.api import Refused
from kiro_crew.events.bot_bindings import BotBindings
from kiro_crew.events.mcp_source import CHECK_SECS, McpSource
from kiro_crew.testing.wait import default_timeout

BOT, OTHER_BOT = address_of("momo"), address_of("nono")
FIRST, SECOND = "dashboard:member-momo", "slack:1798000000.000100"
OWNER = "bot_" + uuid.UUID(int=1, version=4).hex
OTHER = "bot_" + uuid.UUID(int=2, version=4).hex
CHAT, CHAT_INBOX = "dashboard:plain-chat", "inbox:plain-chat"
EVENT = "thing.happened"


class _Live(_Holder):
    """A holder on a live connection: its ``events/list`` is read as the server has it."""

    is_live = True


class _AnySession(_Holders):
    """Every session has the server attached; the gateway's ``holder`` peek answers too."""

    async def attached(self, session_key: str, server: str) -> bool:
        return server in self.servers

    async def ensure(self, session_key: str, server: str, **kwargs: Any) -> _Holder:
        return self.servers[server]

    async def release(self, session_key: str, server: str, **kwargs: Any) -> None:
        return None

    def holder(self, session_key: str, server: str) -> Optional[_Holder]:
        return self.servers.get(server)


OTHER_EVENT = "other.thing"


class _World:
    """One data home: the switch, the server's launch now, its listing, the clock."""

    def __init__(self, tmp_path: Path, *, on: bool = True) -> None:
        self.tmp_path = tmp_path
        self.on = on
        self.launch: Optional[dict[str, str]] = {"command": "c1", "env": "e1"}
        self.holder = _Live(
            [
                {"name": EVENT, "delivery": ["poll"], "inputSchema": SCHEMA},
                {"name": OTHER_EVENT, "delivery": ["poll"], "inputSchema": SCHEMA},
            ]
        )
        self.inbox = _Inbox()
        self.clock = [1000.0]

    def bindings(self) -> BotBindings:
        async def launch_of(session_key: str, server: str) -> Optional[dict[str, str]]:
            return dict(self.launch) if self.launch is not None else None

        return BotBindings(launch_of, lambda: self.on)

    def source(self, **kwargs: Any) -> McpSource:
        async def owner_now(address: str) -> str:
            return {BOT: OWNER, OTHER_BOT: OTHER}.get(address, "")

        return _source(
            self.tmp_path,
            self.inbox,
            _AnySession({"fake": self.holder}),
            owner_now=owner_now,
            bindings=self.bindings(),
            clock=lambda: self.clock[0],
            **kwargs,
        )

    def later(self) -> None:
        """Past the cached answer of the checks before a poll."""
        self.clock[0] += CHECK_SECS + 1


def _owners_turn() -> bool:
    return True


def _not_owners_turn() -> bool:
    return False


async def _subscribe(
    source: McpSource,
    session: str = FIRST,
    *,
    to: str = BOT,
    owner: str = OWNER,
    turn: Any = _owners_turn,
    event: str = EVENT,
) -> dict[str, Any]:
    return await source.subscribe(
        session, to, "fake", event, {"topic": "a"}, "Look.", owner=owner, owner_turn=turn
    )


async def _poll(source: McpSource, row: str, *ids: str, cursor: str = "c") -> bool:
    """One poll as the holder makes it: the page is read only after a yes."""
    if not await source.may_poll(row):
        return False
    await source.on_page(row, _page(*ids), cursor, False)
    await _sent(source)
    return True


def _pin_of(source: McpSource, row: str) -> Optional[dict[str, Any]]:
    return source._events.get(row)["source"].get("pin")


def _paused(source: McpSource, row: str) -> Optional[str]:
    return source._events.get(row)["state"].get("pin_paused")


@pytest.mark.asyncio
async def test_switch_off_a_bots_row_is_made_and_polled_as_before(tmp_path: Path) -> None:
    world = _World(tmp_path, on=False)
    source = world.source()
    held = await _subscribe(source)
    assert "approved" not in held
    assert _pin_of(source, held["id"]) is None
    world.launch = {"command": "other", "env": "e1"}
    assert await _poll(source, held["id"], "e1") is True
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_the_owners_subscribe_approves_the_source_and_one_event_wakes_once(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    held = await _subscribe(source)
    assert held["approved"] is True
    pin = _pin_of(source, held["id"])
    assert pin is not None and set(pin) == {"command", "env", "schema"}
    assert (pin["command"], pin["env"]) == ("c1", "e1")
    assert _paused(source, held["id"]) is None
    assert await _poll(source, held["id"], "e1") is True
    assert await _poll(source, held["id"], "e1") is True  # The same page again.
    assert [e["id"] for e in world.inbox.events] == [world.inbox.events[0]["id"]]
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["event-woken turn", "another chat's send", "cron", "teammate"])
async def test_no_turn_but_the_owners_makes_a_pin_or_a_row(tmp_path: Path, caller: str) -> None:
    """Each of these callers reaches the call with ``owner_turn`` answering no
    (``dashboard.owner_turn``, pinned in P2's tests); the refusal comes before any pin."""
    world = _World(tmp_path)
    source = world.source()
    with pytest.raises(Refused) as refused:
        await _subscribe(source, turn=_not_owners_turn)
    assert refused.value.code == "not_owner_turn"
    assert source._events.all_rows() == []
    assert (await source.rows(FIRST, BOT, owner=OWNER))["rows"] == []
    await source.close()


@pytest.mark.asyncio
async def test_after_a_restart_the_row_wakes_once_per_event(tmp_path: Path) -> None:
    world = _World(tmp_path)
    before = world.source()
    row = (await _subscribe(before))["id"]
    assert await _poll(before, row, "e1", cursor="c1") is True
    await before.close()
    after = world.source()
    await after.start()
    # The first page after the restart repeats e1: it is not sent again.
    assert await _poll(after, row, "e1", "e2", cursor="c2") is True
    assert len(world.inbox.events) == 2
    await after.close()


@pytest.mark.asyncio
async def test_a_new_chat_of_the_bot_lists_and_cancels_it_and_the_pin_goes_with_it(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    listed = await source.rows(SECOND, BOT, owner=OWNER)
    assert [r["id"] for r in listed["rows"]] == [row]
    assert await source.cancel(SECOND, BOT, row, owner=OWNER, owner_turn=_owners_turn) is True
    assert source._events.get(row) is None  # Its pin went with it.
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("part", ["command", "env", "events/list schema"])
async def test_a_changed_source_pauses_with_zero_wakes_until_put_back_and_approved(
    tmp_path: Path, part: str
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    assert await _poll(source, row, "e1") is True
    schema = world.holder.listed
    if part == "events/list schema":
        world.holder.listed = [{**schema[0], "inputSchema": {"type": "object"}}]
    else:
        world.launch = {**(world.launch or {}), part: "changed"}
    # Inside the policy answer's cache: the pin is still asked before this poll.
    assert await _poll(source, row, "e2") is False
    now = source._events.get(row)
    assert now["health"] == "retrying" and f"the {part} of 'fake'" in now["reason"]
    assert len(world.inbox.events) == 1
    # Put back: it stays paused until the owner's next subscribe resumes it.
    world.holder.listed, world.launch = schema, {"command": "c1", "env": "e1"}
    world.later()
    assert await _poll(source, row, "e2") is False
    assert (await _subscribe(source))["approved"] is True
    assert await _poll(source, row, "e2") is True
    assert len(world.inbox.events) == 2
    await source.close()


@pytest.mark.asyncio
async def test_the_owners_subscribe_never_approves_a_changed_source_in_silence(
    tmp_path: Path,
) -> None:
    """In the owner's own turn, where ``may_change`` says yes: the pin and the pause stay."""
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    pin = _pin_of(source, row)
    world.launch = {"command": "c1", "env": "secret-free-but-changed"}
    world.later()
    assert await _poll(source, row, "e1") is False
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "source_changed"
    assert "the env of 'fake'" in refused.value.reason
    assert "secret-free-but-changed" not in refused.value.reason
    assert _pin_of(source, row) == pin and _paused(source, row) == "env"
    world.later()
    assert await _poll(source, row, "e1") is False
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_to_accept_a_changed_source_the_owner_cancels_then_subscribes_again(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.launch = {"command": "c2", "env": "e1"}
    assert await source.cancel(FIRST, BOT, row, owner=OWNER, owner_turn=_owners_turn) is True
    again = await _subscribe(source)
    assert (_pin_of(source, again["id"]) or {})["command"] == "c2"
    assert await _poll(source, again["id"], "e1") is True
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_another_bot_neither_sees_nor_changes_the_pin_or_the_row(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    pin = _pin_of(source, row)
    world.launch = {"command": "c9", "env": "e9"}
    other = await _subscribe(source, "dashboard:member-nono", to=OTHER_BOT, owner=OTHER)
    assert _pin_of(source, row) == pin
    assert (_pin_of(source, other["id"]) or {})["command"] == "c9"
    assert (await source.rows("dashboard:member-nono", BOT, owner=OTHER))["rows"] == []
    assert (
        await source.cancel("dashboard:member-nono", BOT, row, owner=OTHER, owner_turn=_owners_turn)
        is False
    )
    # Its own row is its own; momo's is paused by momo's own pin.
    await source.cancel(
        "dashboard:member-nono", OTHER_BOT, other["id"], owner=OTHER, owner_turn=_owners_turn
    )
    assert _pin_of(source, row) == pin
    await source.close()


@pytest.mark.asyncio
async def test_a_plain_chats_row_is_never_pinned_or_paused(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    held = await source.subscribe(CHAT, CHAT_INBOX, "fake", EVENT, {"topic": "a"}, "Look.")
    assert "approved" not in held and _pin_of(source, held["id"]) is None
    world.launch = None  # Not even readable: a chat's row does not ask.
    assert await _poll(source, held["id"], "e1") is True
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_build_without_bindings_opens_the_store_and_reads_the_row(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    await source.close()
    db = sqlite3.connect(tmp_path / "events.db")
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        db.close()
    events = local_events.LocalEvents(tmp_path / "events.db", _Inbox())
    assert events.get(row)["source"]["owner"] == OWNER
    # The pin is one more key in the row's JSON: the earlier build's list reads the row.
    assert [r["id"] for r in events.page(owner=FIRST, to=BOT)["rows"]] == [row]
    assert McpSource(events).owns_rows(BOT) is True


@pytest.mark.asyncio
async def test_a_pin_grants_nothing_and_writes_nothing_but_itself(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    assert set(_pin_of(source, row) or {}) == {"command", "env", "schema"}
    written = {p.name for p in tmp_path.iterdir()}
    assert written - {"events.db", "events.db-wal", "events.db-shm"} == set()
    await source.close()


def test_with_emit_update_switched_off_the_bots_chat_lists_events_but_cannot_call_it(
    tmp_path: Path,
) -> None:
    """The real relay a harness starts for a spec whose ``disabledTools`` names
    ``emit_update`` (the mirrors' ``hidden_tools``, pinned in
    ``test_codex_session_mcp_projection.py``), in front of the real events server: what a
    subscribe reads passes, the action tool is neither listed nor run. The binding plays
    no part: this switch-off is the agent's configuration."""
    from kiro_crew.acp.mcp_relay_launch import relay_elements

    server = Path(__file__).with_name("fake_pool_mcp_server.py")
    element = {
        "name": "fake",
        "command": sys.executable,
        "args": [str(server), str(tmp_path / "launches.txt")],
        "env": [{"name": "FAKE_POOL_EVENTS_FILE", "value": str(tmp_path / "events.jsonl")}],
    }
    (relayed,) = relay_elements([element], backend="codex", hidden_tools={("fake", "emit_update")})
    args = relayed["args"]
    env = {**os.environ, **{pair["name"]: pair["value"] for pair in relayed["env"]}}
    relay = "import sys; from kiro_crew.acp.mcp_tool_relay import main; sys.exit(main())"
    asked = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "v9"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "emit_update"}},
        {"jsonrpc": "2.0", "id": 4, "method": "events/list", "params": {}},
    ]
    done = subprocess.run(
        [sys.executable, "-c", relay, *args[args.index("--") :]],
        input="".join(json.dumps(m) + "\n" for m in asked).encode(),
        capture_output=True,
        env=env,
        timeout=default_timeout(),
    )
    answers = {m["id"]: m for m in map(json.loads, done.stdout.splitlines()) if "id" in m}
    assert len(recorded(tmp_path / "launches.txt")) == 1  # The real server ran, once.
    assert answers[2]["result"]["tools"] == []
    refused = answers[3].get("error") or answers[3]["result"]
    assert "emitted" not in json.dumps(refused)
    assert [e["name"] for e in answers[4]["result"]["events"]] == [EVENT]


@pytest.mark.asyncio
async def test_the_reply_names_what_the_owner_approved_and_which_part_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_bot_inbox import BINDING, CHAT, _bound, _slot

    from kiro_crew.dashboard.mcp_event_sink import McpEvents, answer

    _bound(monkeypatch)
    world = _World(tmp_path)
    source = _source(
        tmp_path, world.inbox, _AnySession({"fake": world.holder}), bindings=world.bindings()
    )
    found = McpEvents(source, None, lambda: frozenset({"fake"}), events=source._events)
    state = SimpleNamespace(_mcp_events=found, _slots={}, get_slot={"member-momo": _slot()}.get)
    call = {"op": "subscribe", "to": "bot", "server": "fake", "event": EVENT}
    call.update(arguments={"topic": "a"}, text="Look.")
    said = await answer(state, FIRST, CHAT, call, binding=BINDING, owner_turn=_owners_turn)
    assert said.startswith("Subscribed.")
    assert f"The owner approved 'fake' as this Bot's source of '{EVENT}' events" in said
    world.launch = {"command": "c2", "env": "e1"}
    said = await answer(state, FIRST, CHAT, call, binding=BINDING, owner_turn=_owners_turn)
    assert said.startswith("Refused (source_changed)") and "the command of 'fake'" in said
    await source.close()


def _schema_changed(world: _World, event: str) -> list[dict[str, Any]]:
    kept = world.holder.listed
    world.holder.listed = [
        {**e, "inputSchema": {"type": "object"}} if e["name"] == event else e for e in kept
    ]
    return kept


@pytest.mark.asyncio
async def test_a_refused_subscribe_records_the_pause_before_any_poll(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    kept = _schema_changed(world, EVENT)
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert "events/list schema" in refused.value.reason
    world.holder.listed = kept  # Put back before any poll saw the change.
    assert await _poll(source, row, "e1") is False
    assert (await _subscribe(source))["approved"] is True
    assert await _poll(source, row, "e1") is True
    await source.close()


@pytest.mark.asyncio
async def test_another_events_subscribe_never_clears_a_schema_pause(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    await _subscribe(source, event=OTHER_EVENT)
    _schema_changed(world, EVENT)
    assert await _poll(source, row, "e1") is False
    assert (await _subscribe(source, event=OTHER_EVENT))["approved"] is True
    assert _paused(source, row) == "events/list schema"
    assert await _poll(source, row, "e1") is False
    await source.close()


@pytest.mark.asyncio
async def test_a_listing_that_cannot_be_told_waits_and_pauses_nothing(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]

    async def broken(**kwargs: Any) -> Any:
        raise RuntimeError("events/list was refused")

    world.holder.list_events = broken  # type: ignore[method-assign]
    assert await _poll(source, row, "e1") is False
    # Cut short before the event: not an absence.
    del world.holder.list_events
    world.holder.pages = [[{"name": "x.y"}], [{"name": "x.z"}]] * 20
    assert await _poll(source, row, "e1") is False
    # An empty page (a malformed reply) says nothing either.
    world.holder.pages = None
    world.holder.listed = []
    assert await _poll(source, row, "e1") is False
    assert _paused(source, row) is None
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_a_policy_no_between_schema_pages_sends_no_poll(tmp_path: Path) -> None:
    world = _World(tmp_path)
    answers = [True]

    async def permitted(*args: Any, **kwargs: Any) -> Optional[bool]:
        return answers[0]

    source = world.source(permitted=permitted)
    row = (await _subscribe(source))["id"]
    world.holder.pages = [[{"name": "x.y"}], world.holder.listed]

    async def revoke_then_list(**kwargs: Any) -> Any:
        answers[0] = False
        return await _Holder.list_events(world.holder, **kwargs)

    world.holder.list_events = revoke_then_list  # type: ignore[method-assign]
    assert await _poll(source, row, "e1") is False
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_with_no_live_holder_only_a_start_goes_on(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.holder.is_live = False  # type: ignore[misc]
    assert await source.may_poll(row, fresh=True) is True
    assert await source.may_poll(row) is False
    await source.close()


@pytest.mark.asyncio
async def test_a_holder_on_another_program_than_configured_waits(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.launch = {"command": "c1", "env": "e1", "stale": "1"}
    assert await _poll(source, row, "e1") is False
    assert _paused(source, row) is None
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "unavailable"
    await source.close()


@pytest.mark.asyncio
async def test_an_event_a_whole_listing_names_no_more_pauses_at_its_poll(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.holder.listed = [e for e in world.holder.listed if e["name"] != EVENT]
    # The owner's repeat finds no such event: refused, and it changes nothing itself.
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "bad_name" and _paused(source, row) is None
    assert await _poll(source, row, "e1") is False
    assert _paused(source, row) == "event"
    await source.close()


@pytest.mark.asyncio
async def test_from_another_session_of_the_bot_only_the_text_changes(tmp_path: Path) -> None:
    """The row polls on through the session that made it, so another session neither
    approves nor resumes it, and changed sources are said by the row's own poll."""
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    pin = _pin_of(source, row)
    world.launch = {"command": "c2", "env": "e1"}
    assert await _poll(source, row, "e1") is False
    world.launch = {"command": "c1", "env": "e1"}
    again = await _subscribe(source, SECOND)
    assert "approved" not in again
    assert _pin_of(source, row) == pin and _paused(source, row) == "command"
    assert await _poll(source, row, "e1") is False
    assert (await _subscribe(source))["approved"] is True
    assert await _poll(source, row, "e1") is True
    await source.close()


@pytest.mark.asyncio
async def test_a_page_read_while_the_row_paused_is_not_stored(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    assert await source.may_poll(row) is True
    world.launch = {"command": "c2", "env": "e1"}
    with pytest.raises(Refused):
        await _subscribe(source)  # Pauses the row while its page is on its way.
    from kiro_crew.mcp_gateway.event_holder import AGAIN

    assert await source.on_page(row, _page("e1"), "c", False) == AGAIN
    await _sent(source)
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_a_save_with_the_switch_off_keeps_the_rows_mark(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.on = False
    await _subscribe(source)
    world.on = True
    assert _pin_of(source, row) is not None
    world.launch = {"command": "c2", "env": "e1"}
    assert await _poll(source, row, "e1") is False
    await source.close()


@pytest.mark.asyncio
async def test_a_turn_that_stops_being_the_owners_before_the_save_saves_nothing(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    asked = [0]

    def ends_before_the_save() -> bool:
        asked[0] += 1
        return asked[0] <= 2  # The checks before the reads say yes, the last says no.

    with pytest.raises(Refused) as refused:
        await _subscribe(source, turn=ends_before_the_save)
    assert refused.value.code == "not_owner_turn"
    assert source._events.all_rows() == []
    await source.close()


def _spec(**register: Any) -> Any:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    base = {"command_args_hash": "h", "work_dir": "/w", "effective_env_hash": "e", "poolable": True}
    return HolderSpec(FIRST, "C", "fake", {**base, **register}, {})


def _declared(monkeypatch: pytest.MonkeyPatch, *, poolable: bool, secret: bool) -> None:
    from kiro_crew.mcp_gateway import holder_launch

    launch = {"command_args_hash": "h", "work_dir": "/w", "effective_env_hash": "e"}
    digest = "with-secret" if secret else "no-secret"
    monkeypatch.setattr(
        holder_launch, "_stub_now", lambda spec, overlay: (launch, poolable, digest, secret)
    )


@pytest.mark.parametrize(
    ("case", "running_pooled", "pooled_now", "secret", "unproven"),
    [
        # A shared backend never holds a key the pool hash leaves out: the env is shown.
        ("shared, no secret", True, True, False, False),
        # A secret reference changed while its private backend runs: not shown.
        ("secret changed while it runs", False, False, True, True),
        # The secret was removed, but the backend that runs still holds the old one.
        ("secret removed while the old backend runs", False, True, False, True),
        # Shared now, declares a secret key: such a key never reaches a shared backend.
        ("secret declared on a shared server", True, True, True, True),
    ],
)
def test_a_running_env_nothing_shows_is_unproven(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    running_pooled: bool,
    pooled_now: bool,
    secret: bool,
    unproven: bool,
    tmp_path: Path,
) -> None:
    from kiro_crew.mcp_gateway.holder_launch import pin_now

    _declared(monkeypatch, poolable=pooled_now, secret=secret)
    pin = pin_now(_spec(poolable=running_pooled), tmp_path)
    assert pin is not None and ("unproven" in pin) is unproven, case
    assert "stale" not in pin


@pytest.mark.asyncio
async def test_an_unproven_env_refuses_approval_and_wakes_nobody(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    # The same declaration, but nothing shows the running backend loaded it.
    world.launch = {"command": "c1", "env": "e1", "unproven": "1"}
    assert await _poll(source, row, "e1") is False
    assert _paused(source, row) is None
    with pytest.raises(Refused) as refused:
        await _subscribe(source, event=OTHER_EVENT)
    assert refused.value.code == "source_unproven" and "secret" in refused.value.reason
    assert [r["id"] for r in source._events.all_rows()] == [row]
    # A secret added after approval changes the declared env: the row pauses.
    world.launch = {"command": "c1", "env": "e2", "unproven": "1"}
    assert await _poll(source, row, "e1") is False
    assert _paused(source, row) == "env"
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_a_paused_row_keeps_its_pause_words_through_every_other_writer(
    tmp_path: Path,
) -> None:
    """The holder's report, a retry note read from a row before it paused, and the
    sender's all-clear all go through the store, which keeps the pause's health and
    reason; an end still ends the row."""
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    before = source._events.get(row)  # A report computed from the row before its pause.
    world.launch = {"command": "c2", "env": "e1"}
    assert await _poll(source, row, "e1") is False
    paused = source._events.get(row)
    assert paused["health"] == "retrying" and "the command of 'fake'" in paused["reason"]
    await source.on_trouble([row], "no subscription or call on this server may use it now")
    await source._say_retrying([before], "the launch of its server cannot be told now")
    source._events.set_health(row, "ok")
    source._events.set_state(row, dict(paused["state"]), health="ok")
    now = source._events.get(row)
    assert (now["health"], now["reason"]) == (paused["health"], paused["reason"])
    assert local_events.PAUSED is bot_bindings.PAUSED  # One key, read by the store.
    source._events.set_health(row, "denied", "the policy no longer lets it use 'fake'")
    assert source._events.get(row)["health"] == "denied"
    await source.close()


@pytest.mark.asyncio
async def test_a_server_the_gateway_does_not_run_refuses_and_its_row_waits_unpaused(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.launch = {"unserved": "1"}
    assert await _poll(source, row, "e1") is False
    now = source._events.get(row)
    assert _paused(source, row) is None and "does not run its server" in now["reason"]
    with pytest.raises(Refused) as refused:
        await _subscribe(source, event=OTHER_EVENT)
    assert refused.value.code == "source_unproven"
    assert "not run through the Kiro Crew gateway" in refused.value.reason
    # Back in the gateway as approved: the row polls again, it was never paused.
    world.launch = {"command": "c1", "env": "e1"}
    assert await _poll(source, row, "e1") is True
    assert world.inbox.events != []
    await source.close()


@pytest.mark.asyncio
async def test_another_sessions_subscribe_of_a_pin_paused_row_says_it_is_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer says it is paused, why, and what the owner does; it does not resume."""
    from test_bot_inbox import BINDING, CHAT, _bound, _slot

    from kiro_crew.dashboard.mcp_event_sink import McpEvents, answer

    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.launch = {"command": "c2", "env": "e1"}
    assert await _poll(source, row, "e1") is False
    held = await _subscribe(source, SECOND)
    assert held["started"] is False and "the command of 'fake'" in held["pin_paused"]
    assert _paused(source, row) == "command"
    _bound(monkeypatch)
    found = McpEvents(source, None, lambda: frozenset({"fake"}), events=source._events)
    state = SimpleNamespace(_mcp_events=found, _slots={}, get_slot={"member-momo": _slot()}.get)
    call = {"op": "subscribe", "to": "bot", "server": "fake", "event": EVENT}
    call.update(arguments={"topic": "a"}, text="Look.")
    said = await answer(state, SECOND, CHAT, call, binding=BINDING, owner_turn=_owners_turn)
    assert "from now on" not in said and "Paused: the command of 'fake'" in said
    await source.close()


@pytest.mark.asyncio
async def test_a_failed_listing_on_a_live_holder_says_the_row_waits_and_clears(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    assert await _poll(source, row, "e1") is True
    kept = world.holder.list_events

    async def broken(**kwargs: Any) -> Any:
        raise RuntimeError("events/list was refused")

    world.holder.list_events = broken  # type: ignore[method-assign]
    assert await _poll(source, row, "e2") is False
    now = source._events.get(row)
    assert now["health"] == "retrying" and "event list" in now["reason"]
    assert _paused(source, row) is None
    world.holder.list_events = kept  # type: ignore[method-assign]
    assert await _poll(source, row, "e2") is True
    assert source._events.get(row)["health"] == "ok"
    await source.close()


@pytest.mark.asyncio
async def test_from_a_new_chat_the_answer_tells_a_step_that_gets_the_row_working(
    tmp_path: Path,
) -> None:
    """The chat that made the row takes no more messages (its key changed): the pause
    words name a step any of the Bot's chats can take, and taking it works."""
    world = _World(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]  # FIRST: never used again below.
    world.launch = {"command": "c2", "env": "e1"}
    assert await _poll(source, row, "e1") is False
    step = "cancels this subscription and subscribes again, from any of the Bot's chats"
    assert step in source._events.get(row)["reason"]
    held = await _subscribe(source, SECOND)
    assert step in held["pin_paused"]
    with pytest.raises(Refused) as refused:
        await _subscribe(source, FIRST)
    assert "cancel it and subscribe again, from any of the Bot's chats" in refused.value.reason
    # Followed from the new chat:
    assert await source.cancel(SECOND, BOT, row, owner=OWNER, owner_turn=_owners_turn) is True
    again = (await _subscribe(source, SECOND))["id"]
    assert await _poll(source, again, "e2") is True
    assert len(world.inbox.events) == 1
    await source.close()

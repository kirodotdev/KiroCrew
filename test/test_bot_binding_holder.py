"""A Bot listens through its binding (``events/bot_bindings.py``, second P3 step).

Behind ``mcp_gateway.event_subscriptions.bot_bindings``. A Bot's pinned row polls through
one holder of its binding, keyed ``bot_bindings.holder_key`` with the server, whose
Register the gateway builds (``mcp_gateway/binding_sources.py``). The policy is still
asked as the row's approver. A server the Bot's chat does not have is a source only when
the owner defined it in the shared, user-level MCP configuration, and only in the owner's
own turn.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from test_bot_bindings import BOT, EVENT, FIRST, OTHER, OTHER_BOT, OWNER, SECOND, _Live, _World
from test_events_mcp_source import _Holder, _page, _sent

from kiro_crew.dashboard import mcp_event_sink
from kiro_crew.dashboard.mcp_event_sink import McpEvents, answer
from kiro_crew.events import bot_bindings
from kiro_crew.events.api import HEALTH_DENIED, Refused
from kiro_crew.events.bot_bindings import BotBindings
from kiro_crew.events.mcp_source import McpSource
from kiro_crew.mcp_gateway import binding_sources
from kiro_crew.mcp_gateway.binding_sources import BindingSpecs, Unreadable, user_launch
from kiro_crew.mcp_gateway.resource_holder import HolderSpec
from kiro_crew.scheduling.chat_wakes import Conversation

KEY = bot_bindings.holder_key(OWNER)


def _turn() -> bool:
    return True


def _no_turn() -> bool:
    return False


class _Keyed:
    """Holders keyed by (session, server), as the gateway's are: every key gets its own."""

    def __init__(self, listed: list[dict[str, Any]], mounted: frozenset[str] = frozenset()):
        self.listed = listed
        self.by_key: dict[tuple[str, str], _Live] = {}
        self.ensured: list[tuple[str, str]] = []
        self.kept: set[tuple[str, str]] = set()
        self.reconciled: Optional[set[tuple[str, str]]] = None
        #: The sessions whose chat has the server (describe-session answers them).
        self.mounted = mounted

    async def attached(self, session_key: str, server: str) -> bool:
        return session_key in self.mounted or session_key.startswith(bot_bindings.HOLDER_PREFIX)

    async def ensure(self, session_key: str, server: str, **kw: Any) -> _Holder:
        self.ensured.append((session_key, server))
        return self.by_key.setdefault((session_key, server), _Live(self.listed))

    async def release(self, session_key: str, server: str, **kw: Any) -> None:
        return None

    def holder(self, session_key: str, server: str) -> Optional[_Holder]:
        return self.by_key.get((session_key, server))

    def remove(self, row_id: str) -> None:
        for holder in self.by_key.values():
            holder.polls.pop(row_id, None)

    async def keep(self, session_key: str, server: str) -> None:
        self.kept.add((session_key, server))

    async def reconcile(self, live: set[tuple[str, str]]) -> None:
        self.reconciled = set(live)


class _KeyedWorld(_World):
    def __init__(self, tmp_path: Path, *, on: bool = True) -> None:
        super().__init__(tmp_path, on=on)
        self.keyed = _Keyed(self.holder.listed)
        self.asked: list[str] = []
        self.allowed: Optional[bool] = True
        self.user: Optional[bool] = True

    def bindings(self) -> BotBindings:
        async def launch_of(session_key: str, server: str) -> Optional[dict[str, str]]:
            return dict(self.launch) if self.launch is not None else None

        async def user_source(server: str) -> Optional[bool]:
            return self.user

        return BotBindings(launch_of, lambda: self.on, user_source)

    def source(self, **kwargs: Any) -> McpSource:
        async def owner_now(address: str) -> str:
            return {BOT: OWNER, OTHER_BOT: OTHER}.get(address, "")

        async def permitted(session_key: str, server: str, binding: Any, **kw: Any) -> Any:
            self.asked.append(session_key)
            return self.allowed

        from test_events_mcp_source import _source

        return _source(
            self.tmp_path,
            self.inbox,
            self.keyed,  # type: ignore[arg-type]
            owner_now=owner_now,
            bindings=self.bindings(),
            clock=lambda: self.clock[0],
            permitted=permitted,
            **kwargs,
        )


async def _subscribe(
    source: McpSource, session: str = FIRST, *, event: str = EVENT, **kw: Any
) -> dict[str, Any]:
    kw.setdefault("owner", OWNER)
    kw.setdefault("owner_turn", _turn)
    return await source.subscribe(session, BOT, "fake", event, {"topic": "a"}, "Look.", **kw)


async def _poll(source: McpSource, row: str, *ids: str, cursor: str = "c") -> bool:
    if not await source.may_poll(row):
        return False
    await source.on_page(row, _page(*ids), cursor, False)
    await _sent(source)
    return True


# -- one holder per binding --------------------------------------------------


@pytest.mark.asyncio
async def test_two_chats_of_one_bot_poll_through_one_holder_and_one_event_wakes_once(
    tmp_path: Path,
) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    first = (await _subscribe(source, FIRST))["id"]
    second = (await _subscribe(source, SECOND, event="other.thing"))["id"]
    assert {key for key, _ in world.keyed.ensured} == {KEY}
    assert world.keyed.kept == {(KEY, "fake")}
    holder = world.keyed.by_key[(KEY, "fake")]
    assert set(holder.polls) == {first, second}
    assert await _poll(source, first, "e1") is True
    assert await _poll(source, first, "e1") is True
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_switch_off_or_a_chats_own_row_keeps_its_sessions_holder(tmp_path: Path) -> None:
    world = _KeyedWorld(tmp_path, on=False)
    source = world.source()
    await _subscribe(source, FIRST)
    world.on = True
    await source.subscribe(FIRST, "inbox:chat", "fake", EVENT, {"topic": "a"}, "Look.")
    assert {key for key, _ in world.keyed.ensured} == {FIRST}
    await source.close()


# -- the policy subject ------------------------------------------------------


@pytest.mark.asyncio
async def test_the_policy_is_asked_as_the_approver_and_a_no_stops_the_row(tmp_path: Path) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    world.asked.clear()
    assert await source.may_poll(row, fresh=True) is True
    assert world.asked and set(world.asked) == {FIRST}  # Never the holder key.
    world.allowed = False
    assert await source.may_poll(row, fresh=True) is False
    assert source._events.get(row)["health"] == HEALTH_DENIED
    await source.close()


# -- restart, and rows pinned before this step -----------------------------


@pytest.mark.asyncio
async def test_after_a_restart_a_pinned_row_moves_to_its_binding_and_wakes_once(
    tmp_path: Path,
) -> None:
    """A row the first P3 step pinned has the same JSON as one made here: its cursor and
    the ids it saw are on the row, so the binding's holder reads on from them."""
    world = _KeyedWorld(tmp_path)
    before = world.source()
    row = (await _subscribe(before))["id"]
    assert await _poll(before, row, "e1", cursor="c1") is True
    await before.close()
    world.keyed = _Keyed(world.holder.listed)
    after = world.source()
    await after.start()
    # Each resume ends once its rows poll: waited on, never slept on.
    await asyncio.gather(*list(after._tasks))
    assert world.keyed.reconciled == {(KEY, "fake")}
    holder = world.keyed.by_key[(KEY, "fake")]
    assert holder.polls[row][2] == "c1"  # From the stored cursor.
    assert world.asked and FIRST in world.asked and KEY not in world.asked
    assert await _poll(after, row, "e1", "e2", cursor="c2") is True
    assert len(world.inbox.events) == 2
    await after.close()


@pytest.mark.asyncio
async def test_with_the_switch_off_the_pinned_row_is_grouped_by_its_maker(tmp_path: Path) -> None:
    world = _KeyedWorld(tmp_path)
    before = world.source()
    await _subscribe(before)
    await before.close()
    world.on = False
    world.keyed = _Keyed(world.holder.listed)
    after = world.source()
    await after.start()
    assert world.keyed.reconciled == {(FIRST, "fake")}
    await after.close()


# -- a new chat, another Bot ---------------------------------------------------


@pytest.mark.asyncio
async def test_a_new_chat_lists_updates_and_cancels_and_another_bot_learns_nothing(
    tmp_path: Path,
) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source))["id"]
    other = await source.rows("dashboard:member-nono", OTHER_BOT, owner=OTHER)
    assert other["rows"] == []
    assert not await source.cancel(
        "dashboard:member-nono", OTHER_BOT, row, owner=OTHER, owner_turn=_turn
    )
    listed = (await source.rows(SECOND, BOT, owner=OWNER))["rows"]
    assert [r["id"] for r in listed] == [row]
    done = await source.update(
        SECOND,
        BOT,
        row,
        listed[0]["revision"],
        "Look again.",
        named=("fake", EVENT),
        owner=OWNER,
        owner_turn=_turn,
    )
    assert done is not None
    assert await source.cancel(SECOND, BOT, row, owner=OWNER, owner_turn=_turn) is True
    assert source._events.get(row) is None
    await source.close()


# -- a server the Bot's chat does not have ----------------------------------


@pytest.mark.asyncio
async def test_a_user_level_source_is_pinned_as_such_and_rechecked_before_each_poll(
    tmp_path: Path,
) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert source._events.get(row)["source"]["pin"][bot_bindings.VIA] == bot_bindings.VIA_USER
    # Listed and polled on the binding's holder alone: the chat's session is never used.
    assert {key for key, _ in world.keyed.ensured} == {KEY}
    assert await _poll(source, row, "e1") is True
    world.user = None  # Unreadable: waits, pauses nothing.
    world.later()
    assert await source.may_poll(row) is False
    assert source._events.get(row)["state"].get(bot_bindings.PAUSED) is None
    world.user = False  # Left the user-level configuration: paused, with its reason.
    world.later()
    assert await _poll(source, row, "e2") is False
    state = source._events.get(row)
    assert state["state"][bot_bindings.PAUSED] == bot_bindings.USER_PART
    assert "user-level MCP configuration" in state["reason"]
    world.user = True
    world.later()
    assert await _poll(source, row, "e3") is False  # Stays paused until the owner again.
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_user_level_subscribe_needs_a_bot_and_the_switch(tmp_path: Path) -> None:
    world = _KeyedWorld(tmp_path, on=False)
    source = world.source()
    with pytest.raises(Refused) as refused:
        await _subscribe(source, via_user=True)
    assert refused.value.code == "server_not_attached"
    assert world.keyed.ensured == []
    await source.close()


# -- the gateway's Register for a binding --------------------------------------


def _spec(key: str, register: Optional[dict[str, Any]] = None) -> HolderSpec:
    return HolderSpec(key, "", "fake", register or {"agent_name": "a"}, {"method": "initialize"})


@pytest.mark.asyncio
async def test_a_binding_key_is_described_by_the_gateway_and_any_other_by_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[str] = []
    live = {FIRST}

    async def daemon(path: Path, session_key: str, server: str) -> dict[str, Any]:
        asked.append(session_key)
        if session_key in live:
            return {
                "type": "session-described",
                "channel_id": "C1",
                "register": {"agent_name": "momo"},
                "initialize": {},
            }
        return {"type": "session-undescribed", "reason": "none", "absent": True}

    stored: dict[tuple[str, str], HolderSpec] = {}
    approver = {KEY: FIRST}
    user: list[Any] = [None]
    monkeypatch.setattr(binding_sources, "user_launch", lambda server, d: user[0])
    bound = BindingSpecs(
        daemon,
        lambda key, server: stored.get((key, server)),
        lambda key, server: approver.get(key),
        lambda: tmp_path,
        lambda spec: spec,
        lambda server: True,
    )
    # Not a binding: the daemon, as before.
    assert (await bound.describe(tmp_path, SECOND, "fake"))["absent"] is True
    # The approver's chat has it: its stub's Register, with no channel.
    reply = await bound.describe(tmp_path, KEY, "fake")
    assert reply["register"] == {"agent_name": "momo"} and reply["channel_id"] == ""
    assert asked == [SECOND, FIRST]
    # The approver's chat is not running: the Register its holder saved.
    live.clear()
    stored[(FIRST, "fake")] = _spec(FIRST, {"agent_name": "saved"})
    assert (await bound.describe(tmp_path, KEY, "fake"))["register"] == {"agent_name": "saved"}
    # Nothing saved: only the owner's user-level source, else absent.
    stored.clear()
    assert (await bound.describe(tmp_path, KEY, "fake"))["absent"] is True
    user[0] = ({"agent_name": "default"}, {"method": "initialize"})
    assert (await bound.describe(tmp_path, KEY, "fake"))["register"] == {"agent_name": "default"}
    # The overlay of a binding is read as its approver, then keyed back.
    seen: list[str] = []
    bound._current = lambda spec: (seen.append(spec.session_key), spec)[1]
    assert bound.current(_spec(KEY)).session_key == KEY and seen == [FIRST]
    assert bound.as_approver(_spec(KEY)).session_key == FIRST


def _user_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, servers: dict[str, Any]) -> None:
    from kiro_crew import agent
    from kiro_crew.config import paths

    kiro = tmp_path / "kiro-mcp.json"
    kiro.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", kiro)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(paths, "data_home", lambda: home)


def _overlays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stubs: dict[str, dict[str, Any]]
) -> Path:
    """An overlay directory with one spec per agent, each stub's flags given directly."""
    from kiro_crew.mcp_gateway import (
        holder_launch,
        rewriter_launch,
        session_servers,
        stub,
        stub_register,
    )

    overlay = tmp_path / "overlays"
    overlay.mkdir(exist_ok=True)
    for agent in stubs:
        (overlay / f"{agent}.json").write_text(json.dumps({"name": agent}), encoding="utf-8")
    (overlay / "mates").mkdir(exist_ok=True)

    def pooled(d: Any, agent: str, **kw: Any) -> list[dict[str, Any]]:
        flags = stubs.get(agent, {})
        return [{"name": name, "args": (agent, name)} for name in flags]

    monkeypatch.setattr(session_servers, "pooled_session_servers", pooled)
    monkeypatch.setattr(
        stub,
        "read_stub_flags",
        lambda args: SimpleNamespace(**{"refuse": False, **stubs[args[0]][args[1]]}),
    )
    monkeypatch.setattr(stub, "current_launch", lambda f: {"command_args_hash": f.cmd})
    monkeypatch.setattr(stub_register, "_resolve_target_args", lambda f: f.args)
    monkeypatch.setattr(holder_launch, "declared_pairs", lambda f: f.env)
    monkeypatch.setattr(rewriter_launch, "_resolve_target_command", lambda c, e, n: "/bin/" + c)
    monkeypatch.setattr(
        binding_sources, "binding_register", lambda f: {"agent_name": f.agent, "cmd": f.cmd}
    )
    return overlay


def _flags(agent: str, *, cmd: str = "h1", env: Optional[dict[str, str]] = None, **kw: Any) -> Any:
    return {
        "agent": agent,
        "target_command": "/bin/fake",
        "args": ["--events"],
        "env": env or {},
        "poolable": True,
        "cmd": cmd,
        **kw,
    }


ENTRY = {"command": "fake", "args": ["--events"]}


def test_only_the_owners_user_level_server_is_a_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _user_files(monkeypatch, tmp_path, {"fake": ENTRY})
    overlay = _overlays(
        monkeypatch,
        tmp_path,
        {"default": {"fake": _flags("default")}, "nono": {"nonos": _flags("nono")}},
    )
    register, initialize = user_launch("fake", overlay)  # type: ignore[misc]
    assert register == {"agent_name": "default", "cmd": "h1"}
    assert initialize["method"] == "initialize"
    # Only another Bot's or agent's own definition has it: not a source.
    assert user_launch("nonos", overlay) is None
    assert user_launch("kirocrew-watch", overlay) is None  # The gateway's own.


@pytest.mark.parametrize(
    "entry, stubs",
    [
        ({**ENTRY, "env": {"TOKEN": "secret://vault/x"}}, None),  # A secret.
        ({**ENTRY, "disabled": True}, None),
        ({"url": "https://example.invalid/mcp"}, None),  # Remote.
        (ENTRY, {"a": {"fake": _flags("a")}, "b": {"fake": _flags("b", cmd="h2")}}),
        (ENTRY, {"a": {"fake": _flags("a", poolable=False)}}),  # Not shared.
        (ENTRY, {"a": {"fake": _flags("a", args=["--other"])}}),  # Another launch.
        (ENTRY, {"a": {"fake": _flags("a", env={"X": "1"})}}),  # Another env.
    ],
)
def test_anything_short_of_one_shared_secret_free_launch_is_no_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entry: dict[str, Any], stubs: Any
) -> None:
    _user_files(monkeypatch, tmp_path, {"fake": entry})
    overlay = _overlays(monkeypatch, tmp_path, stubs or {"a": {"fake": _flags("a")}})
    assert user_launch("fake", overlay) is None


def test_an_unreadable_user_level_file_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew import agent
    from kiro_crew.config import paths

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", bad)
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    with pytest.raises(Unreadable):
        user_launch("fake", tmp_path)


# -- the tool path ---------------------------------------------------------------


CHAT = Conversation("member-momo", "member-momo", "2026-12-28T00:00:00Z")
BINDING = ("momo", "")


class _ToolSource:
    def __init__(self, on: bool, user: frozenset[str]) -> None:
        self.on = on
        self.user = user
        self.subscribed: list[dict[str, Any]] = []
        self.listed: list[Any] = []
        self.looked: list[str] = []

    def _binds(self) -> bool:
        return self.on

    async def may_bind_unmounted(self, server: str) -> bool:
        self.looked.append(server)
        return server in self.user

    async def subscribe(self, session_key: str, to: str, server: str, *a: Any, **kw: Any):
        self.subscribed.append({"server": server, **kw})
        return {"id": "evs_000000000001", "started": True, "approved": True}

    async def sources(self, session_key: str, servers: Any, *a: Any, **kw: Any) -> dict:
        self.listed.append((sorted(servers), kw.get("held_as", {})))
        return {"servers": [], "next": None}


class _ToolHolders:
    def __init__(self) -> None:
        self.attached_asked: list[str] = []

    async def attached(self, session_key: str, server: str) -> bool:
        self.attached_asked.append(server)
        return server == "mounted"


def _tool_state(
    monkeypatch: pytest.MonkeyPatch, *, on: bool = True
) -> tuple[Any, _ToolSource, _ToolHolders]:
    from kiro_crew import members

    monkeypatch.setattr(
        members,
        "read_dm_binding_for_slot",
        lambda key: {"slot_key": key, "member": "Momo"} if key == "member-momo" else None,
    )

    async def caller_owner(address: str, **kw: Any) -> str:
        return OWNER if address == BOT else ""

    monkeypatch.setattr(mcp_event_sink, "caller_owner", caller_owner)
    source = _ToolSource(on, frozenset({"shared"}))
    holders = _ToolHolders()
    found = McpEvents(
        source,  # type: ignore[arg-type]
        holders,
        lambda: frozenset({"mounted", "shared", "nonos"}),
    )
    slot = SimpleNamespace(key="member-momo", mode="member", agent="Momo", executor="")
    state = SimpleNamespace(_mcp_events=found, _slots={}, get_slot={"member-momo": slot}.get)
    return state, source, holders


def _sub(server: str) -> dict[str, Any]:
    return {"op": "subscribe", "server": server, "event": "a.b", "text": "Look.", "to": "bot"}


@pytest.mark.asyncio
async def test_a_server_only_another_bots_agent_has_answers_as_an_unknown_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, source, _ = _tool_state(monkeypatch)
    unknown = await answer(state, "s1", CHAT, _sub("nowhere"), binding=BINDING, owner_turn=_turn)
    others = await answer(state, "s1", CHAT, _sub("nonos"), binding=BINDING, owner_turn=_turn)
    assert others == unknown.replace("'nowhere'", "'nonos'")
    assert source.subscribed == []
    listed = {"op": "list", "kind": "sources", "to": "bot"}
    await answer(state, "s1", CHAT, listed, binding=BINDING, owner_turn=_turn)
    ((names, held_as),) = source.listed
    assert held_as == {"shared": KEY}  # Only the owner's user-level source is read as such.
    one = {"op": "list", "kind": "event", "server": "nonos", "event": "a.b"}
    assert await answer(state, "s1", CHAT, one, binding=BINDING, owner_turn=_turn) == (
        await answer(state, "s1", CHAT, {**one, "server": "nowhere"}, binding=BINDING)
    ).replace("'nowhere'", "'nonos'")


@pytest.mark.asyncio
async def test_a_user_level_source_is_subscribed_through_its_binding_in_the_owners_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, source, _ = _tool_state(monkeypatch)
    said = await answer(state, "s1", CHAT, _sub("shared"), binding=BINDING, owner_turn=_turn)
    assert source.subscribed[0]["via_user"] is True
    assert "has none of that server's tools" in said
    # A server the chat has keeps today's path.
    await answer(state, "s1", CHAT, _sub("mounted"), binding=BINDING, owner_turn=_turn)
    assert source.subscribed[1]["via_user"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_a_woken_turn_or_the_switch_off_lists_and_starts_nothing_new(
    monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    state, source, holders = _tool_state(monkeypatch, on=on)
    turn = _no_turn if on else _turn
    listed = {"op": "list", "kind": "sources", "to": "bot"}
    await answer(state, "s1", CHAT, listed, binding=BINDING, owner_turn=turn)
    assert source.listed[0][1] == {}  # As before: no server read through a binding.
    await answer(state, "s1", CHAT, _sub("shared"), binding=BINDING, owner_turn=turn)
    assert source.subscribed[0]["via_user"] is False
    assert holders.attached_asked == [] and source.looked == []


def test_a_holder_key_names_its_bot_and_no_surface() -> None:
    assert bot_bindings.bot_of_key(KEY) == OWNER
    assert bot_bindings.bot_of_key(FIRST) == ""
    row = {"made_by": FIRST, "source": {"owner": OWNER, "pin": {"command": "c"}}}
    assert bot_bindings.holder_of(row) == KEY
    assert bot_bindings.subject(row) == FIRST
    assert bot_bindings.holder_of({"made_by": FIRST, "source": {"owner": OWNER}}) == FIRST


@pytest.mark.asyncio
async def test_an_approver_stub_with_no_agent_name_is_kept_as_is_and_its_launch_is_unknown(
    tmp_path: Path,
) -> None:
    """The daemon keeps a Register's ``agent_name`` empty when the gateway did not bind it
    to the stub's session. The binding passes that Register on unchanged (no name is made
    up), and its launch then cannot be read, so a subscribe waits instead of pinning."""
    from kiro_crew.mcp_gateway.holder_launch import pin_now

    async def daemon(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {
            "type": "session-described",
            "channel_id": "C1",
            "register": {"agent_name": "", "command_args_hash": "h"},
            "initialize": {},
        }

    bound = BindingSpecs(
        daemon,
        lambda key, server: None,
        lambda key, server: FIRST,
        lambda: tmp_path,
        lambda spec: spec,
        lambda server: True,
    )
    reply = await bound.describe(tmp_path, KEY, "fake")
    assert reply["register"]["agent_name"] == ""
    spec = HolderSpec(KEY, "", "fake", reply["register"], reply["initialize"])
    assert pin_now(bound.as_approver(spec), tmp_path) is None
    world = _KeyedWorld(tmp_path)
    world.launch = None  # What an empty agent_name gives the pin read.
    source = world.source()
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "unavailable" and "cannot be told now" in refused.value.reason
    assert source._events.all_rows() == []
    await source.close()

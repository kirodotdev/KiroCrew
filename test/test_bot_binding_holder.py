"""A Bot listens through its binding (``events/bot_bindings.py``, second P3 step).

Behind ``mcp_gateway.event_subscriptions.bot_bindings``. A Bot's pinned row polls through
one holder of its binding, keyed ``bot_bindings.holder_key`` with the server, whose
Register the gateway builds (``mcp_gateway/binding_sources.py``). The policy is still
asked as the row's approver. A server the Bot's chat does not have is a source only with
``event_subscriptions.bot_user_servers`` also on, when the owner defined it in the
user-level MCP configuration, and only in the owner's own turn.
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
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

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
        #: The user-level launch's pin now (``binding_sources.user_pin``): None unreadable,
        #: False not a source.
        self.user: Any = {"command": "c1", "env": "e1"}
        #: ``event_subscriptions.bot_user_servers``.
        self.users = True

    def bindings(self) -> BotBindings:
        async def launch_of(session_key: str, server: str) -> Optional[dict[str, str]]:
            return dict(self.launch) if self.launch is not None else None

        async def user_source(server: str) -> Any:
            return self.user

        return BotBindings(launch_of, lambda: self.on, user_source, users_on=lambda: self.users)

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
    # The approver's Register stays until the binding has saved one of its own.
    assert world.keyed.reconciled == {(KEY, "fake"), (FIRST, "fake")}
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
    world.user = {"command": "c1", "env": "e1"}
    world.later()
    assert await _poll(source, row, "e3") is False  # Stays paused until the owner again.
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("on", "users"), [(False, True), (True, False)])
async def test_a_user_level_subscribe_needs_a_bot_and_both_switches(
    tmp_path: Path, on: bool, users: bool
) -> None:
    world = _KeyedWorld(tmp_path, on=on)
    world.users = users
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
        via_user_of=lambda key, server: True,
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
    kiro = tmp_path / "kiro-mcp.json"
    kiro.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    _mcp_files(monkeypatch, tmp_path, kiro=kiro)


def _mcp_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, kiro: Path, extra: tuple[Path, ...] = ()
) -> Path:
    """kiro-cli's ``settings/mcp.json`` at *kiro*, Kiro Crew's store in a home of its own,
    and any edition provider-global files *extra*, as ``user_mcp_files`` lists them."""
    from kiro_crew import agent
    from kiro_crew.config import paths

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", kiro)
    monkeypatch.setattr(paths, "config_dir", lambda: home)
    monkeypatch.setattr(agent, "user_mcp_files", lambda: [home / "mcp.json", kiro, *extra])
    return home


def _overlays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stubs: dict[str, dict[str, Any]]
) -> Path:
    """An overlay directory with one spec per agent, each stub's flags given directly."""
    from kiro_crew.mcp_gateway import holder_launch, rewriter, session_servers, stub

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
    monkeypatch.setattr(stub, "_resolve_target_args", lambda f: f.args)
    monkeypatch.setattr(holder_launch, "declared_pairs", lambda f: f.env)
    monkeypatch.setattr(rewriter, "_resolve_target_command", lambda c, e, n: "/bin/" + c)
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
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    _mcp_files(monkeypatch, tmp_path, kiro=bad)
    with pytest.raises(Unreadable):
        user_launch("fake", tmp_path)


def test_comments_are_read_and_an_editions_unsealed_provider_file_is_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A provider-global file an edition contributes (``user_mcp_files``' third kind) is
    not sealed against writes, so a server only it defines is not a source."""
    kiro = tmp_path / "kiro-mcp.json"
    kiro.write_text('{\n  // the owner\'s\n  "mcpServers": {"fake": %s,},\n}' % json.dumps(ENTRY))
    provider = tmp_path / "provider.json"
    provider.write_text(json.dumps({"mcpServers": {"theirs": ENTRY}}), encoding="utf-8")
    home = _mcp_files(monkeypatch, tmp_path, kiro=kiro, extra=(provider,))
    assert binding_sources.sealed_user_mcp_files() == [home / "mcp.json", kiro]
    overlay = _overlays(monkeypatch, tmp_path, {"a": {"fake": _flags("a"), "theirs": _flags("a")}})
    assert user_launch("fake", overlay) is not None
    assert user_launch("theirs", overlay) is None


# -- the tool path ---------------------------------------------------------------


CHAT = Conversation("member-momo", "member-momo", "2026-12-28T00:00:00Z")
BINDING = ("momo", "")


class _ToolSource:
    def __init__(self, on: bool, user: frozenset[str], users: bool = True) -> None:
        self.on = on
        self.users = users
        self.user = user
        self.subscribed: list[dict[str, Any]] = []
        self.listed: list[Any] = []
        self.looked: list[str] = []
        self.described: list[str] = []

    def _binds(self) -> bool:
        return self.on

    def reaches_users(self) -> bool:
        return self.on and self.users

    unserved: frozenset[str] = frozenset()
    allowed: Any = True

    async def _permitted(self, session_key: str, server: str, binding: Any, **kw: Any) -> Any:
        return self.allowed

    async def may_bind_unmounted(self, server: str) -> str:
        self.looked.append(server)
        if server in self.unserved:
            return "unserved"
        return "yes" if server in self.user else ""

    async def subscribe(self, session_key: str, to: str, server: str, *a: Any, **kw: Any):
        self.subscribed.append({"server": server, **kw})
        return {"id": "evs_000000000001", "started": True, "approved": True}

    async def sources(self, session_key: str, servers: Any, *a: Any, **kw: Any) -> dict:
        self.listed.append((sorted(servers), kw.get("held_as", {})))
        return {"servers": [], "next": None}

    async def describe(self, session_key: str, server: str, event: str, **kw: Any) -> dict:
        self.described.append(kw.get("held_as", ""))
        return {"server": server, "event": event}


class _ToolHolders:
    def __init__(self) -> None:
        self.attached_asked: list[str] = []
        #: A server whose attachment cannot be told now (the daemon away).
        self.unknown: frozenset[str] = frozenset()

    async def attached(self, session_key: str, server: str) -> bool:
        self.attached_asked.append(server)
        if server in self.unknown:
            raise RuntimeError("the daemon is away")
        return server == "mounted"


def _tool_state(
    monkeypatch: pytest.MonkeyPatch, *, on: bool = True, users: bool = True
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
    source = _ToolSource(on, frozenset({"shared"}), users)
    holders = _ToolHolders()
    found = McpEvents(
        source,  # type: ignore[arg-type]
        holders,
        lambda: frozenset({"mounted", "shared", "nonos", "secretive"}),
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
    # Only the owner's user-level source is read as such, on a holder of the read's own.
    assert list(held_as) == ["shared"]
    assert held_as["shared"].startswith(bot_bindings.HOLDER_PREFIX + bot_bindings.READ_PREFIX)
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


@pytest.mark.asyncio
async def test_a_user_level_launch_other_than_the_pinned_one_pauses(tmp_path: Path) -> None:
    """The same name with another launch in the user-level file is another server: the
    holder may still run the pinned one, but it is not the owner's source now."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert await _poll(source, row, "e1") is True
    world.user = {"command": "c2", "env": "e1"}
    world.later()
    assert await _poll(source, row, "e2") is False
    assert source._events.get(row)["state"][bot_bindings.PAUSED] == "command"
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_the_user_level_register_is_used_only_for_a_binding_bound_that_way(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def daemon(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-undescribed", "reason": "none", "absent": True}

    via = [False]
    monkeypatch.setattr(
        binding_sources,
        "user_launch",
        lambda server, d: ({"agent_name": "default"}, {"method": "initialize"}),
    )
    bound = BindingSpecs(
        daemon,
        lambda key, server: None,
        lambda key, server: FIRST,
        lambda: tmp_path,
        lambda spec: spec,
        lambda server: True,
        via_user_of=lambda key, server: via[0],
    )
    assert (await bound.describe(tmp_path, KEY, "fake"))["absent"] is True
    via[0] = True
    assert (await bound.describe(tmp_path, KEY, "fake"))["register"] == {"agent_name": "default"}


@pytest.mark.asyncio
async def test_a_bots_first_subscribe_resolves_its_id_before_choosing_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Bot with no ``bot_id`` yet gets one from its subscribe; the source is chosen with
    it, so a user-level source is recorded as such on the first subscription too."""
    state, source, _ = _tool_state(monkeypatch)

    async def caller_owner(address: str, *, subscribing: bool = False, **kw: Any) -> str:
        return OWNER if address == BOT and subscribing else ""

    monkeypatch.setattr(mcp_event_sink, "caller_owner", caller_owner)
    await answer(state, "s1", CHAT, _sub("shared"), binding=BINDING, owner_turn=_turn)
    assert source.subscribed[0]["via_user"] is True
    assert source.subscribed[0]["owner"] == OWNER


@pytest.mark.asyncio
async def test_only_a_discovery_list_of_the_owners_own_open_call_gets_the_owners_answer() -> None:
    from test_bot_row_changes import _turn_slot

    from kiro_crew.dashboard.owner_turn import call_asker, read_asker

    slot, task = _turn_slot()

    async def found() -> bool:
        return True

    async def missing() -> bool:
        return False

    for kind in ("sources", "event"):
        call = {"op": "list", "kind": kind}
        assert (await read_asker(slot, task, call, "list", found))() is True
        assert (await read_asker(slot, task, call, "list", missing))() is False
        assert (await read_asker(slot, task, call, "subscribe", found))() is False
    assert (
        await read_asker(slot, task, {"op": "list", "kind": "subscriptions"}, "list", found)
    )() is False
    other, other_task = _turn_slot(owner=False)
    assert (
        await read_asker(other, other_task, {"op": "list", "kind": "sources"}, "list", found)
    )() is False
    # The changes keep their own asker, and a list is never one of them.
    assert (await call_asker(slot, task, "list", "list", found))() is False


_LIST_ARGS = {"kind": "sources", "to": "bot"}


def _claude_list_open() -> Any:
    """A claude turn's own open discovery ``list`` call, under harness id ``toolu_1_1``."""
    from test_claude_schedule_open_call import _provider, _Runtime

    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import JsonRpcMessage
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE

    runtime = _Runtime(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
    meta = {"claudeCode": {"toolName": "mcp__kirocrew-core__list"}}
    for kind in ("tool_call", "tool_call_update"):
        update = {
            "_meta": meta,
            "rawInput": _LIST_ARGS,
            "sessionUpdate": kind,
            "toolCallId": "toolu_1_1",
        }
        params = {"sessionId": "sA", "update": update}
        handle._handle_update_frame(JsonRpcMessage(method="session/update", params=params))
    return _provider(handle)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_call_id", "owners"),
    [("toolu_1_1", True), ("toolu_turn_before", False), (None, False)],
    ids=["own_id", "other_id", "no_id"],
)
async def test_a_claude_turns_own_bound_discovery_list_is_the_owners(
    monkeypatch: pytest.MonkeyPatch, tool_call_id: Any, owners: bool
) -> None:
    """A discovery ``list`` on claude is proven as a change is: through the one shared
    ``_is_its_call``, under its own harness id; another id, or none, is not the owner's."""
    from member_memory_helpers import make_request

    from kiro_crew.dashboard import owner_turn
    from kiro_crew.dashboard.handlers import automation as handler

    provider = _claude_list_open()
    loop = asyncio.get_running_loop()
    task = loop.create_future()
    slot = SimpleNamespace(key="tab-1", linked_session_key="", turn_running=True, task=task)
    state = SimpleNamespace(
        _slots={"tab-1": slot},
        get_slot={"tab-1": slot}.get,
        _wakes=object(),
        sessions=SimpleNamespace(get_provider=lambda key: provider),
    )
    seen: dict[str, Any] = {}

    async def conversation(state: Any, slot: Any, op: object) -> Any:
        return CHAT

    async def fake_answer(state: Any, key: str, chat: Any, call: Any, **kw: Any) -> str:
        seen["owners"] = kw["owner_turn"]()
        return "ok"

    monkeypatch.setattr(handler, "_conversation", conversation)
    monkeypatch.setattr(handler, "_OPEN_CALL_LOOKS", 1)
    monkeypatch.setattr(owner_turn, "owners_own_turn", lambda slot, task: True)
    monkeypatch.setattr(mcp_event_sink, "answer", fake_answer)
    monkeypatch.setattr(mcp_event_sink, "binding_of", lambda slot: BINDING)
    body: dict[str, Any] = {"op": "list", "tool": "list", "args": dict(_LIST_ARGS)}
    if tool_call_id is not None:
        body["tool_call_id"] = tool_call_id
    request = make_request(
        state, "/api/automation", body=body, internal=True, session="dashboard:tab-1", attested=True
    )
    answer_ = await handler.api_automation(request)
    assert json.loads(answer_.body)["text"] == "ok"
    assert seen["owners"] is owners
    task.cancel()


# -- the same answers as a server the chat has ------------------------------------


@pytest.mark.asyncio
async def test_a_user_level_rows_pause_keeps_naming_the_changed_command(tmp_path: Path) -> None:
    """A paused row keeps its reason through the holder's retries, on a source its chat
    does not have too; a subscribe from another of the Bot's chats says it is paused."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert await _poll(source, row, "e1") is True
    world.launch = {"command": "c2", "env": "e1"}
    world.user = {"command": "c2", "env": "e1"}
    world.later()
    assert await _poll(source, row, "e2") is False
    await source.on_trouble([row], "the holder retries")
    kept = source._events.get(row)
    assert kept["state"][bot_bindings.PAUSED] == "command"
    assert "command" in kept["reason"] and "retries" not in kept["reason"]
    again = await _subscribe(source, SECOND, via_user=True)
    assert "command" in again["pin_paused"]  # Said with its reason.
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_user_level_row_whose_server_gains_a_secret_waits_with_a_true_reason(
    tmp_path: Path,
) -> None:
    """A secret added to the owner's file takes the server out of the gateway's stubs:
    the row waits, as a server the chat has does, and names that, never a pause."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    world.launch = {"unserved": "1"}
    world.user = {"unserved": "1"}
    world.later()
    assert await source.may_poll(row, fresh=True) is False
    kept = source._events.get(row)
    assert kept["state"].get(bot_bindings.PAUSED) is None
    assert "does not run its server" in kept["reason"]
    await source.close()


def test_a_user_level_server_with_a_secret_reads_as_unserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _user_files(monkeypatch, tmp_path, {"fake": {**ENTRY, "env": {"TOKEN": "secret://v/x"}}})
    overlay = _overlays(monkeypatch, tmp_path, {"a": {"fake": _flags("a")}})
    assert user_launch("fake", overlay) is None
    assert binding_sources.user_pin("fake", overlay) == {"unserved": "1"}


@pytest.mark.asyncio
async def test_a_bots_subscribe_to_a_user_level_server_with_a_secret_is_refused_as_unserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, source, _ = _tool_state(monkeypatch)
    source.unserved = frozenset({"secretive"})
    said = await answer(state, "s1", CHAT, _sub("secretive"), binding=BINDING, owner_turn=_turn)
    assert said.startswith("Refused (source_unproven)")
    assert "is not run through the Kiro Crew gateway" in said
    assert source.subscribed == []


# -- owner-proved reads, per-call selections, legacy rows, policy --------------------


@pytest.mark.asyncio
async def test_an_owner_proved_read_before_any_row_uses_the_user_level_register(
    tmp_path: Path,
) -> None:
    """A discovery read on a binding's holder marks the server as the owner's user-level
    source for that call alone, so the Register can be built with no row or subscribe."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    seen: list[bool] = []
    ensure = world.keyed.ensure

    async def watching(session_key: str, server: str, **kw: Any) -> Any:
        seen.append(source.via_user_of(session_key, server))
        return await ensure(session_key, server, **kw)

    world.keyed.ensure = watching  # type: ignore[method-assign]
    assert source.via_user_of(KEY, "fake") is False
    await source.describe(FIRST, "fake", EVENT, held_as=KEY)
    assert seen == [True]
    assert source.via_user_of(KEY, "fake") is False  # Only for that call.
    await source.sources(FIRST, {"fake"}, held_as={"fake": KEY})
    assert seen[-1] is True and source.via_user_of(KEY, "fake") is False
    await source.close()


@pytest.mark.asyncio
async def test_one_calls_end_never_clears_another_calls_selection(tmp_path: Path) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    first = source._approve(KEY, "fake", FIRST, True)
    second = source._approve(KEY, "fake", SECOND, True)
    source._unapprove(KEY, "fake", first)
    assert source.via_user_of(KEY, "fake") is True
    assert source.approver_of(KEY, "fake") == SECOND
    source._unapprove(KEY, "fake", second)
    assert source.via_user_of(KEY, "fake") is False
    await source.close()


@pytest.mark.asyncio
async def test_a_legacy_row_that_changes_after_the_holder_was_chosen_is_refused(
    tmp_path: Path,
) -> None:
    """The holder is chosen on one read of the legacy row; when that row came or went
    since, the subscribe is refused and no owner is switched."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    entry = {"name": EVENT, "delivery": ["poll"]}
    with pytest.raises(Refused) as refused:
        await source._subscribe(
            FIRST,
            BOT,
            "fake",
            EVENT,
            entry,
            {"topic": "a"},
            "Look.",
            "",
            None,
            owner=OWNER,
            owner_turn=_turn,
            held=KEY,
            legacy_own=True,
        )
    assert refused.value.code == "unavailable"
    assert source._events.all_rows() == []
    await source.close()


@pytest.mark.asyncio
async def test_a_policy_denied_user_level_server_with_a_secret_reads_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, source, _ = _tool_state(monkeypatch)
    source.unserved = frozenset({"secretive"})
    source.allowed = False
    said = await answer(state, "s1", CHAT, _sub("secretive"), binding=BINDING, owner_turn=_turn)
    unknown = await answer(state, "s1", CHAT, _sub("nowhere"), binding=BINDING, owner_turn=_turn)
    assert said == unknown.replace("'nowhere'", "'secretive'")
    one = {"op": "list", "kind": "event", "server": "secretive", "event": "a.b"}
    looked = await answer(state, "s1", CHAT, one, binding=BINDING, owner_turn=_turn)
    looked_unknown = await answer(
        state, "s1", CHAT, {**one, "server": "nowhere"}, binding=BINDING, owner_turn=_turn
    )
    assert looked == looked_unknown.replace("'nowhere'", "'secretive'")


@pytest.mark.asyncio
async def test_a_read_uses_a_holder_of_its_own_and_needs_no_saved_bot_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A discovery read never lists on a binding's live holder (which it could register
    anew), so each read gets its own key, and a Bot with no saved ``bot_id`` can read."""
    state, source, _ = _tool_state(monkeypatch)

    async def no_id(address: str, **kw: Any) -> str:
        return ""

    monkeypatch.setattr(mcp_event_sink, "caller_owner", no_id)
    listed = {"op": "list", "kind": "sources", "to": "bot"}
    await answer(state, "s1", CHAT, listed, binding=BINDING, owner_turn=_turn)
    await answer(state, "s1", CHAT, listed, binding=BINDING, owner_turn=_turn)
    first, second = source.listed[0][1]["shared"], source.listed[1][1]["shared"]
    assert first != second and KEY not in (first, second)
    assert bot_bindings.bot_of_key(first).startswith(bot_bindings.READ_PREFIX)


@pytest.mark.asyncio
async def test_a_policy_denied_user_level_server_reads_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, source, _ = _tool_state(monkeypatch)
    source.allowed = False
    one = {"op": "list", "kind": "event", "server": "shared", "event": "a.b"}
    looked = await answer(state, "s1", CHAT, one, binding=BINDING, owner_turn=_turn)
    unknown = await answer(
        state, "s1", CHAT, {**one, "server": "nowhere"}, binding=BINDING, owner_turn=_turn
    )
    assert looked == unknown.replace("'nowhere'", "'shared'")
    said = await answer(state, "s1", CHAT, _sub("shared"), binding=BINDING, owner_turn=_turn)
    assert source.subscribed == [] and said.startswith("Refused (server_not_attached)")


# -- a pinned row's saved Register across the move to its binding --------------------


class _RealishHolder:
    """A holder as ``EventHolders`` builds one, recording the spec it registers with."""

    made: list[Any] = []

    def __init__(self, spec: Any, socket_path: Any, listener: Any) -> None:
        self.spec = spec
        self._polls: dict[str, Any] = {}
        self.is_live = False
        _RealishHolder.made.append(spec)

    @property
    def rows(self) -> list[str]:
        return list(self._polls)

    def start(self) -> None:
        return None

    def kick(self) -> None:
        return None

    def add(self, row_id: str, name: str, arguments: Any, cursor: Any, **kw: Any) -> Any:
        self._polls[row_id] = SimpleNamespace(name=name, arguments=arguments, cursor=cursor)
        done = asyncio.Event()
        done.set()
        return done

    def remove(self, row_id: str) -> None:
        self._polls.pop(row_id, None)

    async def close(self) -> None:
        return None


def _real_holders(tmp_path: Path, source: McpSource, specs: Any) -> Any:
    from kiro_crew.mcp_gateway.event_holder import EventHolders

    async def daemon(path: Path, session_key: str, server: str) -> dict[str, Any]:
        # No live stub of the approver (the chat that made the row is not running).
        return {"type": "session-undescribed", "reason": "none", "absent": True}

    bound = BindingSpecs(
        daemon,
        lambda key, server: specs.load(key, server, {"shared": True}),
        source.approver_of,
        lambda: tmp_path,
        lambda spec: spec,
        lambda server: True,
        via_user_of=source.via_user_of,
    )
    return EventHolders(
        lambda: tmp_path / "gateway.sock",
        specs,
        source,
        describe=bound.describe,
        holder_factory=_RealishHolder,
        current=bound.current,
    )


@pytest.mark.asyncio
async def test_a_row_pinned_before_the_move_keeps_its_approvers_register_until_the_binding_has_one(
    tmp_path: Path,
) -> None:
    """The real spec store, holder set and binding specs, with no live stub of the
    approver: the start keeps the Register the approver's holder saved, the binding
    registers with it and saves its own, and only the next start drops the old one."""
    from kiro_crew.mcp_gateway.event_holder import HolderSpecStore

    world = _KeyedWorld(tmp_path)
    before = world.source()
    row = (await _subscribe(before))["id"]
    await before.close()
    specs = HolderSpecStore(tmp_path / "holders.json")
    saved = {"agent_name": "momo", "command_args_hash": "h1"}
    specs.save(HolderSpec(FIRST, "", "fake", saved, {"method": "initialize"}), {"shared": True})

    async def register_saved(session_key: str, server: str) -> bool:
        return specs.load(session_key, server, {"shared": True}) is not None

    def source_with_real_holders() -> McpSource:
        source = world.source()
        assert source._bindings is not None
        source._bindings.register_saved = register_saved
        source.bind(_real_holders(tmp_path, source, specs))
        return source

    _RealishHolder.made = []
    after = source_with_real_holders()
    await after.start()
    await asyncio.gather(*list(after._tasks))
    assert [spec.register for spec in _RealishHolder.made] == [saved]
    assert _RealishHolder.made[0].session_key == KEY
    assert specs.load(KEY, "fake", {"shared": True}) is not None  # The binding's own now.
    assert after.holders.holder(KEY, "fake").rows == [row]
    await after.close()
    # The next start: the binding has its own, so the approver's old one goes.
    again = source_with_real_holders()
    await again.start()
    await asyncio.gather(*list(again._tasks))
    assert specs.load(FIRST, "fake", {"shared": True}) is None
    assert specs.load(KEY, "fake", {"shared": True}) is not None
    await again.close()


@pytest.mark.asyncio
async def test_a_failed_first_resume_keeps_the_approvers_register_for_the_next_start(
    tmp_path: Path,
) -> None:
    from kiro_crew.mcp_gateway.event_holder import HolderSpecStore

    world = _KeyedWorld(tmp_path)
    before = world.source()
    await _subscribe(before)
    await before.close()
    specs = HolderSpecStore(tmp_path / "holders.json")
    saved = {"agent_name": "momo", "command_args_hash": "h1"}
    specs.save(HolderSpec(FIRST, "", "fake", saved, {"method": "initialize"}), {"shared": True})

    async def register_saved(session_key: str, server: str) -> bool:
        return specs.load(session_key, server, {"shared": True}) is not None

    world.allowed = None  # The policy cannot be read: the resume waits, nothing starts.
    source = world.source()
    assert source._bindings is not None
    source._bindings.register_saved = register_saved
    source.bind(_real_holders(tmp_path, source, specs))
    await source.start()
    await source.close()
    assert specs.load(FIRST, "fake", {"shared": True}) is not None
    assert specs.load(KEY, "fake", {"shared": True}) is None


def test_a_user_level_edit_the_overlay_has_not_caught_up_with_is_settling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The owner's file names a new command while every overlay still holds the old one:
    the name is still defined, so it is a wait (settling), never "left the configuration"."""
    _user_files(monkeypatch, tmp_path, {"fake": {"command": "fake2", "args": ["--events"]}})
    overlay = _overlays(monkeypatch, tmp_path, {"a": {"fake": _flags("a")}})
    assert user_launch("fake", overlay) is None
    assert binding_sources.user_pin("fake", overlay) == {"settling": "1"}
    # A name really gone is still no source at all.
    assert binding_sources.user_pin("gone", overlay) is None


@pytest.mark.asyncio
async def test_a_row_waits_while_its_user_level_edit_settles_then_names_the_command(
    tmp_path: Path,
) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert await _poll(source, row, "e1") is True
    world.user = {"settling": "1"}  # mcp.json edited, overlay not yet rewritten.
    world.later()
    assert await _poll(source, row, "e2") is False
    kept = source._events.get(row)
    assert kept["state"].get(bot_bindings.PAUSED) is None
    assert "being applied" in kept["reason"]
    world.launch = {"command": "c2", "env": "e1"}  # The overlay caught up.
    world.user = {"command": "c2", "env": "e1"}
    world.later()
    assert await _poll(source, row, "e3") is False
    assert source._events.get(row)["state"][bot_bindings.PAUSED] == "command"
    world.user = False  # Then the name really left the file: the pause keeps its part.
    world.later()
    assert await _poll(source, row, "e4") is False
    assert len(world.inbox.events) == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_row_whose_name_left_the_file_pauses_with_the_configuration_words(
    tmp_path: Path,
) -> None:
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    world.user = False
    world.later()
    assert await _poll(source, row, "e1") is False
    assert source._events.get(row)["state"][bot_bindings.PAUSED] == bot_bindings.USER_PART
    assert world.inbox.events == []
    await source.close()


# -- the reach to a server the chat lacks: its own switch ------------------------

_PAIRS = [(False, False), (False, True), (True, False), (True, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("on", "users"), _PAIRS)
async def test_a_server_the_chat_lacks_is_reached_only_with_both_switches_on(
    tmp_path: Path, on: bool, users: bool
) -> None:
    """``bot_bindings`` alone keeps pins, checks and the binding's holder for a server the
    chat has; only with ``bot_user_servers`` too is a server it lacks a source."""
    world = _KeyedWorld(tmp_path, on=on)
    world.users = users
    source = world.source()
    both = on and users
    assert source.reaches_users() is both
    assert await source.may_bind_unmounted("fake") == ("yes" if both else "")
    if both:
        row = (await _subscribe(source, via_user=True))["id"]
        assert bot_bindings.via_user(source._events.get(row))
    else:
        with pytest.raises(Refused) as refused:
            await _subscribe(source, via_user=True)
        assert refused.value.code == "server_not_attached"
        assert world.keyed.ensured == []
    # A server the chat has: pinned through the binding's holder with bot_bindings on,
    # whatever the new switch says, and plain with it off.
    plain = (await _subscribe(source, event="other.thing"))["id"]
    kept = source._events.get(plain)
    assert (bot_bindings.pin_of(kept) is not None) is on
    assert not bot_bindings.via_user(kept)
    assert world.keyed.ensured[-1][0] == (KEY if on else FIRST)
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("on", "users"), _PAIRS)
async def test_the_tool_lists_describes_and_subscribes_a_lacking_server_only_with_both(
    monkeypatch: pytest.MonkeyPatch, on: bool, users: bool
) -> None:
    state, source, holders = _tool_state(monkeypatch, on=on, users=users)
    both = on and users
    listed = {"op": "list", "kind": "sources", "to": "bot"}
    await answer(state, "s1", CHAT, listed, binding=BINDING, owner_turn=_turn)
    assert list(source.listed[0][1]) == (["shared"] if both else [])
    one = {"op": "list", "kind": "event", "server": "shared", "event": "a.b"}
    await answer(state, "s1", CHAT, one, binding=BINDING, owner_turn=_turn)
    assert bool(source.described[0]) is both
    said = await answer(state, "s1", CHAT, _sub("shared"), binding=BINDING, owner_turn=_turn)
    unknown = await answer(state, "s1", CHAT, _sub("nowhere"), binding=BINDING, owner_turn=_turn)
    if both:
        assert source.subscribed[0]["via_user"] is True
        assert "has none of that server's tools" in said
    elif on:
        # Bindings alone: a server the chat lacks reads as an unknown name, and nothing
        # reaches the binding's holder.
        assert said == unknown.replace("'nowhere'", "'shared'")
        assert source.subscribed == [] and source.looked == []
    else:
        # Both off, or only the new one on: today's path, nothing asked about it.
        assert source.subscribed[0]["via_user"] is False
        assert holders.attached_asked == [] and source.looked == []
    # A server the chat has keeps today's path in every pair.
    await answer(state, "s1", CHAT, _sub("mounted"), binding=BINDING, owner_turn=_turn)
    assert source.subscribed[-1]["via_user"] is False
    assert source.subscribed[-1]["server"] == "mounted"


@pytest.mark.asyncio
async def test_a_user_level_row_waits_while_its_switch_is_off_and_goes_on_after(
    tmp_path: Path,
) -> None:
    """Off: zero wakes, no pause, the cursor kept; on again, it reads on from there. A row
    on a server the chat has is not touched by the switch."""
    from kiro_crew.mcp_gateway.event_holder import AGAIN

    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    plain = (await _subscribe(source, event="other.thing"))["id"]
    assert await _poll(source, row, "e1", cursor="c1") is True
    world.users = False
    world.later()
    assert await source.may_poll(row) is False
    kept = source._events.get(row)
    assert kept["state"].get(bot_bindings.PAUSED) is None  # A wait, never a pause.
    assert "chat lacks is off" in kept["reason"]
    # A page read as it went off is not stored: no event lost, none woken.
    assert await source.on_page(row, _page("e2"), "c2", False) == AGAIN
    await _sent(source)
    assert len(world.inbox.events) == 1
    assert source._events.get(row)["state"]["cursor"] == "c1"
    assert await _poll(source, plain, "p1") is True  # The chat's own server: unchanged.
    world.users = True
    world.later()
    assert await _poll(source, row, "e1", "e2", cursor="c2") is True
    assert len(world.inbox.events) == 3  # e1, p1, then e2 once.
    await source.close()


def test_the_reach_switch_has_the_same_owner_protection_as_bot_bindings() -> None:
    """Owner only on a Shared Crew, a change card an agent proposes reads as a widening
    that the owner must click, and no generic Settings row edits it."""
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.config.schema import SCHEMA_REGISTRY
    from kiro_crew.dashboard import config_all_settings
    from kiro_crew.dashboard.core_config_schema import _EDITABLE_CONFIG
    from kiro_crew.shared_crew.teammate_rules import owner_rule_for_config_key

    bindings = "mcp_gateway.event_subscriptions.bot_bindings"
    users = "mcp_gateway.event_subscriptions.bot_user_servers"
    rule = owner_rule_for_config_key(users)
    assert rule is not None and rule == owner_rule_for_config_key(bindings)
    assert rule.action == "config.security"
    preview = catalog.build_preview
    on = preview("setting.change", {"path": users, "value": True}, {"value": False}, {})
    off = preview("setting.change", {"path": users, "value": False}, {"value": True}, {})
    assert (on["risk"], off["risk"]) == ("widen", "tighten")
    assert _EDITABLE_CONFIG[users] == _EDITABLE_CONFIG[bindings] == {"type": "bool"}
    (entry,) = [e for e in SCHEMA_REGISTRY if e.path == users]
    assert config_all_settings.descriptor(entry)["mode"] == "readonly"
    assert entry.default_value is False


@pytest.mark.parametrize(
    ("raw", "want"), [(True, True), ("true", False), (1, False), (None, False)]
)
def test_the_reach_switch_is_read_from_config_only_when_true(raw: Any, want: bool) -> None:
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    got = _build_mcp_gateway_config({"event_subscriptions": {"bot_user_servers": raw}})
    assert got.event_subscriptions.bot_user_servers is want
    assert got.event_subscriptions.bot_bindings is False


@pytest.mark.asyncio
async def test_bindings_off_holds_a_live_user_level_row_too(tmp_path: Path) -> None:
    """A live binding holder outlasts the switch until the next start: a ``via: "user"``
    row still waits with zero wakes, and a page read then is not stored."""
    from kiro_crew.mcp_gateway.event_holder import AGAIN

    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert await _poll(source, row, "e1", cursor="c1") is True
    world.on = False  # bot_user_servers stays on.
    world.later()
    assert await source.may_poll(row) is False
    assert await source.on_page(row, _page("e2"), "c2", False) == AGAIN
    await _sent(source)
    assert len(world.inbox.events) == 1
    assert source._events.get(row)["state"]["cursor"] == "c1"
    assert source._events.get(row)["state"].get(bot_bindings.PAUSED) is None
    world.on = True
    world.later()
    assert await _poll(source, row, "e1", "e2", cursor="c2") is True
    assert len(world.inbox.events) == 2
    await source.close()


@pytest.mark.asyncio
async def test_with_bindings_alone_a_subscribe_needs_proof_the_chat_has_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A live binding holder would answer for any chat, so a lacking server, or one whose
    attachment cannot be told, reads as an unknown name and never reaches it."""
    state, source, holders = _tool_state(monkeypatch, on=True, users=False)
    holders.unknown = frozenset({"nonos"})
    unknown = await answer(state, "s1", CHAT, _sub("nowhere"), binding=BINDING, owner_turn=_turn)
    for server in ("shared", "nonos"):
        said = await answer(state, "s1", CHAT, _sub(server), binding=BINDING, owner_turn=_turn)
        assert said == unknown.replace("'nowhere'", f"'{server}'")
    assert source.subscribed == []
    await answer(state, "s1", CHAT, _sub("mounted"), binding=BINDING, owner_turn=_turn)
    assert [s["server"] for s in source.subscribed] == ["mounted"]


def _real_state(monkeypatch: pytest.MonkeyPatch, source: McpSource, holders: Any) -> Any:
    """``answer``'s state over a real source and the world's holders (``_tool_state``'s)."""
    from kiro_crew import members

    monkeypatch.setattr(
        members,
        "read_dm_binding_for_slot",
        lambda key: {"slot_key": key, "member": "Momo"} if key == "member-momo" else None,
    )

    async def caller_owner(address: str, **kw: Any) -> str:
        return OWNER if address == BOT else ""

    monkeypatch.setattr(mcp_event_sink, "caller_owner", caller_owner)
    found = McpEvents(source, holders, lambda: frozenset({"fake"}), events=source._events)
    slot = SimpleNamespace(key="member-momo", mode="member", agent="Momo", executor="")
    return SimpleNamespace(_mcp_events=found, _slots={}, get_slot={"member-momo": slot}.get)


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_with_the_reach_off_a_live_binding_holder_takes_no_new_subscribe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    """The gateway check's point 5: a live ``via: "user"`` row keeps its binding's holder up,
    which would answer any chat's subscribe. With ``bot_user_servers`` off, a new
    subscribe from a chat that lacks the server reads as an unknown name, also after a
    restart, and makes no row and no wake."""
    world = _KeyedWorld(tmp_path)
    source = world.source()
    row = (await _subscribe(source, via_user=True))["id"]
    assert (KEY, "fake") in world.keyed.by_key  # Its holder is live.
    world.users = False
    if restart:
        await source.close()
        source = world.source()
        await source.start()
    state = _real_state(monkeypatch, source, world.keyed)
    body = {**_sub("fake"), "event": "other.thing"}
    said = await answer(state, "s1", CHAT, body, binding=BINDING, owner_turn=_turn)
    unknown = await answer(
        state, "s1", CHAT, {**body, "server": "nowhere"}, binding=BINDING, owner_turn=_turn
    )
    assert said == unknown.replace("'nowhere'", "'fake'")
    assert [r["id"] for r in await asyncio.to_thread(source._events.rows_of_kind, "mcp")] == [row]
    assert world.inbox.events == []
    await source.close()


@pytest.mark.asyncio
async def test_bindings_off_at_a_start_then_on_again_resumes_with_no_restart(
    tmp_path: Path,
) -> None:
    """The check's follow-up: off through a start, the row stays on its binding and waits
    naming the switch; turned on again, the next try starts its holder, no restart."""
    tries: list[asyncio.Event] = []

    async def sleep(secs: float) -> None:
        # The resume loop's wait, released by the test instead of a clock.
        tries.append(asyncio.Event())
        await tries[-1].wait()

    world = _KeyedWorld(tmp_path)
    before = world.source()
    row = (await _subscribe(before, via_user=True))["id"]
    await before.close()
    world.on = False
    world.keyed = _Keyed(world.holder.listed)
    after = world.source(sleep=sleep)
    await after.start()
    await asyncio.wait_for(_until(lambda: bool(tries)), FALLBACK_TIMEOUT_SECS)
    assert world.keyed.ensured == []  # No holder while off, on the chat or the binding.
    assert after._events.get(row)["reason"] == bot_bindings.REACH_OFF
    world.on = True
    tries[-1].set()
    await asyncio.wait_for(
        _until(lambda: (KEY, "fake") in world.keyed.by_key), FALLBACK_TIMEOUT_SECS
    )
    assert row in world.keyed.by_key[(KEY, "fake")].polls
    await after.close()


async def _until(done: Any) -> None:
    while not done():
        await asyncio.sleep(0)


class _RemoteSide:
    """The remote half of ``RoutedHolders``: *server* is a url server of *session*."""

    def __init__(self, session: str, server: str) -> None:
        self.session, self.server = session, server

    async def holds(self, session_key: str, server: str) -> bool:
        return (session_key, server) == (self.session, self.server)


@pytest.mark.asyncio
@pytest.mark.parametrize("users", [False, True])
async def test_a_bots_remote_server_is_refused_with_bindings_on_whatever_the_reach(
    tmp_path: Path, users: bool
) -> None:
    """Main's rule for a url server (``bot_bindings.REMOTE``) holds on the binding path:
    the subscribe is refused before anything is read through the binding's holder, and
    ``bot_user_servers`` does not change it."""
    world = _KeyedWorld(tmp_path)
    world.users = users
    world.keyed.remote = _RemoteSide(FIRST, "fake")  # type: ignore[attr-defined]
    source = world.source()
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "source_unproven"
    assert refused.value.reason == bot_bindings.REMOTE.format(server="fake")
    assert world.keyed.ensured == []
    assert (await source.rows(FIRST, BOT, owner=OWNER))["rows"] == []
    await source.close()

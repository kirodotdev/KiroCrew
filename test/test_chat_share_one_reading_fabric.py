"""A chat's engine is chosen from one reading of its facts, with the Runtime Fabric on.

The reading is one worker call (``chat_share_fabric.resolve_chat_share``). It holds for a
moment: a start that joins a running engine within it is placed on it, and asks for the
account alone. A start that anything held for longer is read again first, and so is one whose
engine was opened for it, so a setting or an agent file that changed meanwhile counts.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import os
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from chat_runtime_sharing_helpers import SessionPlacementProvider, StandInEngine

import kiro_crew.runtime_ownership as ro
from kiro_crew import engine_heap_fabric
from kiro_crew import runtime_ownership_leases_fabric as rof
from kiro_crew.acp import chat_runtime_sharing, kas_mcp_json_legacy
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.fabric_session_verdict import Tri
from kiro_crew.providers import chat_share_fabric
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _key(n: int) -> str:
    return f"dashboard:chat-{n}-179000000{n}"


def _run(start: Any) -> Any:
    return asyncio.run(finished(start, "the start"))


class _Engine(StandInEngine):
    """An engine whose killed process ends as soon as :attr:`may_end` is set."""

    def __init__(self, pid: int) -> None:
        super().__init__(pid)
        self._process = SimpleNamespace(returncode=None, pid=pid)
        self.killed, self.may_end = asyncio.Event(), asyncio.Event()
        self.may_end.set()

    async def kill(self, *, expected: bool, reason: str) -> None:
        self.alive = False
        self.killed.set()
        await self.may_end.wait()
        self._process.returncode = -9


class _Host:
    """Starts chats of one agent through the real reading, placement and lease table.

    ``tier`` stands for a setting, ``account`` is the one signed in, and :meth:`opt_in` edits
    the agent's file. ``masked`` holds the chats with folders hidden from them. ``now`` is the
    placement's clock, and ``during`` what happens, once, at a point a start waits at.
    ``trips`` names what went to a worker thread, and ``facts_read`` how often the facts were
    read.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, work_dir: Any) -> None:
        self.tier, self.account, self.facts_read = "auto", "acct-A", 0
        self.hard_limits = False
        self.now = 0.0
        self.during: dict[str, Callable[[], None]] = {}
        self.trips: list[str] = []
        self.masked: set[str] = set()
        self.work_dir = work_dir
        self.launch: Any = None
        self.launched_with: Callable[[], frozenset[str]] = frozenset
        self._pids = itertools.count(UNALLOCATABLE_PID + 1)
        folder = kiro_agents_dir()
        folder.mkdir(parents=True, exist_ok=True)
        # No agent here had the servers of ``mcp.json`` before an agent had to ask for them.
        kas_mcp_json_legacy._record(folder, kas_mcp_json_legacy.list_path())
        self._spec = folder / "mine.json"
        self._write(includeMcpJson=False)
        config = SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={}),
            agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
        )
        facts, to_thread = chat_share_fabric.fabric_session_verdict, asyncio.to_thread
        facts_at_placement = facts.facts_at_placement
        read_histories = engine_heap_fabric._read_histories
        count_servers = chat_share_fabric.count_declared_servers

        def counted_facts(*args: Any, **kwargs: Any) -> Any:
            self.facts_read += 1
            self._at("the facts")
            return facts_at_placement(*args, **kwargs)

        async def counted(func: Any, *args: Any, **kwargs: Any) -> Any:
            self.trips.append(getattr(func, "__name__", repr(func)))
            got = await to_thread(func, *args, **kwargs)
            if self.trips[-1] == "_read_once":
                self._at("the loop")
            return got

        def servers(*args: Any) -> Any:
            self._at("its servers")
            return count_servers(*args)

        def histories(*args: Any) -> Any:
            self._at("its history")
            return read_histories(*args)

        monkeypatch.setattr(chat_share_fabric, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(engine_heap_fabric, "_read_histories", histories)
        monkeypatch.setattr(chat_share_fabric, "count_declared_servers", servers)
        monkeypatch.setattr(
            "kiro_crew.shared_crew.containment.hard_limits_on", lambda: self.hard_limits
        )
        monkeypatch.setattr(facts, "facts_at_placement", counted_facts)
        monkeypatch.setattr(
            facts, "read_masks", lambda key: Tri.YES if key in self.masked else Tri.NO
        )
        monkeypatch.setattr(asyncio, "to_thread", counted)
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: config)
        monkeypatch.setattr("kiro_crew.sandbox.effective_sandbox_mode", lambda mode: self.tier)
        monkeypatch.setattr("kiro_crew.agent.require_fork_governance", lambda *_a: None)
        # A server Kiro Crew cannot declare itself, so the engine starts it.
        monkeypatch.setattr("kiro_crew.acp.kas_file_servers_fabric._entries", lambda *_a: None)
        monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
        for name in [n for n in os.environ if n.startswith("CODER_AGENT_")]:
            monkeypatch.delenv(name)
        monkeypatch.setattr(chat_share_fabric, "kas_chat_sharing_ready", lambda *_a: True)
        monkeypatch.setattr(chat_share_fabric, "member_scope_of", lambda _key: ("", ""))

    def _write(self, *, includeMcpJson: bool) -> None:
        spec = {"name": "mine", "description": "mine", "prompt": "p", "mcpServers": {}}
        spec |= {"tools": ["read"], "includeMcpJson": includeMcpJson}
        self._spec.write_text(json.dumps(spec), encoding="utf-8")

    def opt_in(self) -> None:
        """The agent has the engine start the ``mcp.json`` servers: a process of its own."""
        self._write(includeMcpJson=True)

    def turn_on_hard_limits(self) -> None:
        self.hard_limits = True

    def hide_folders_from_the_second(self) -> None:
        self.masked.add(_key(2))

    def raise_the_tier(self) -> None:
        self.tier = "strict"

    def sign_in_again(self) -> None:
        self.account = "acct-B"

    def _at(self, point: str) -> None:
        self.during.pop(point, lambda: None)()

    def _read_account(self) -> str:
        account = self.account
        self._at("the account")
        return account

    async def _signed_in(self) -> str:
        return await asyncio.to_thread(self._read_account)

    async def spawn(self) -> _Engine:
        if self.launch is not None:
            await self.launch()
        engine = _Engine(next(self._pids))
        engine._child_env_names = self.launched_with()
        return engine

    def provider(self, n: int) -> SessionPlacementProvider:
        """The start of chat *n* as the session layer hands it over: the account is read."""
        provider = SessionPlacementProvider(_key(n))
        provider.pre_spawn_identity = self.account
        provider.spawn_identity_reader = self._signed_in
        return provider

    async def read(self, provider: Any) -> chat_share_fabric.ChatSharePlacement | None:
        return await chat_share_fabric.resolve_chat_share(
            provider,
            work_dir=self.work_dir,
            agent="mine",
            sandbox_mode="auto",
            extra_env={},
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
            configured_model="",
            launch_agent="",
            remote_workspace=False,
        )

    async def start(
        self, n: int, resumes: str = ""
    ) -> tuple[chat_share_fabric.ChatSharePlacement, Any]:
        provider = self.provider(n)
        provider._client._resume_session_id = resumes
        share = await self.read(provider)
        assert share is not None
        return share, await share.place(self.spawn)


@pytest.fixture
def host(tmp_path, monkeypatch):
    ro._reset_for_tests()
    # One engine takes a burst of starts; the next start stands in line.
    monkeypatch.setattr(rof, "burst_processes", lambda: 1)
    yield _Host(monkeypatch, tmp_path)
    ro._reset_for_tests()


async def _at_a_point(point: str, host: _Host, change: Any) -> Any:
    """What a start waits for before it is placed: the event loop that comes to its reading
    late, the store of its account, its own history in the lease table's look at it."""
    await host.start(1)
    host.during[point] = change
    placed = await host.start(2, resumes="sess_returning")
    assert not host.during
    return placed


async def _before_its_placement(host: _Host, change: Any) -> Any:
    """Its session is prepared first, or its recorded scratch folder is held."""
    await host.start(1)
    share = await host.read(host.provider(2))
    assert share is not None
    change()
    return share, await share.place(host.spawn)


async def _under_its_load(host: _Host, change: Any) -> Any:
    """The engine it was placed on ended, and it is placed again."""
    _first, engine = await host.start(1)
    share, same = await host.start(2)
    assert same is engine
    change()
    return share, await share.replace_dead(host.spawn)


async def _in_its_own_launch(host: _Host, change: Any, n: int = 1) -> Any:
    """The engine was opened for it."""

    async def launch() -> None:
        host.launch = None
        change()

    host.launch = launch
    return await host.start(n)


async def _behind_another_launch(host: _Host, change: Any) -> Any:
    """Another chat's start is opening the engine it will join."""
    opened = asyncio.Event()

    async def launch() -> None:
        host.launch = None
        await opened.wait()

    host.launch = launch
    first = asyncio.ensure_future(host.start(1))
    await async_wait_until(lambda: ro.table()._foundings)
    [founding] = ro.table()._foundings
    second = asyncio.ensure_future(host.start(2))
    await async_wait_until(lambda: _key(2) in founding.sessions)
    change()
    opened.set()
    await first
    return await second


async def _in_line_for_a_place(host: _Host, change: Any) -> Any:
    """The one engine is starting as many chats as it may."""
    starting = [await host.start(n) for n in range(1, rof.START_BURST + 1)]
    late = asyncio.ensure_future(host.start(9))
    await async_wait_until(lambda: ro.table()._place_waiters)
    change()
    ro.table().mark_started(starting[0][0].lease)
    return await late


async def _behind_the_reap_of_its_dead_engine(host: _Host, change: Any) -> Any:
    """Its last engine is dead with its process still there, and another one runs."""
    _share, dead = await host.start(1)
    ro.table().close_to_joins(dead.pid)
    await host.start(2)
    dead.may_end.clear()
    dead.alive = False
    back = asyncio.ensure_future(host.start(1))
    await finished(dead.killed.wait(), "the reap of the dead engine")
    change()
    dead.may_end.set()
    return await back


_HOLDS = [
    *(
        pytest.param(functools.partial(_at_a_point, point), id=f"by-{point.replace(' ', '-')}")
        for point in ("the loop", "the account", "its history")
    ),
    _before_its_placement,
    _under_its_load,
    _in_its_own_launch,
    _behind_another_launch,
    _in_line_for_a_place,
    _behind_the_reap_of_its_dead_engine,
]


@pytest.mark.parametrize("held", _HOLDS, ids=lambda held: held.__name__[1:].replace("_", "-"))
class TestWhatChangedWhileTheStartWasHeld:
    @staticmethod
    def _start(host, held, change):
        def a_second_later() -> None:
            host.now += 1.0
            change()

        return _run(held(host, a_second_later))

    def test_a_setting_counts(self, host, held):
        share, engine = self._start(host, held, host.raise_the_tier)
        assert share.key.sandbox_mode == "strict"
        [key] = ro.table().lease_keys_on_runtime(engine)
        assert key == share.key

    def test_the_agents_file_counts(self, host, held):
        share, engine = self._start(host, held, host.opt_in)
        assert not share.joinable
        assert ro.table().leases_on_runtime(engine) == 1

    def test_another_account_counts(self, host, held):
        share, engine = self._start(host, held, host.sign_in_again)
        assert share.key.spawn_identity == "acct-B"
        [key] = ro.table().lease_keys_on_runtime(engine)
        assert key == share.key


def test_a_start_that_moves_is_judged_by_what_it_read_last(host, monkeypatch):
    """Folders were hidden from it while its engine was launched: it goes on to the engine of
    its own tree, which runs with them hidden, however short all of it was."""
    monkeypatch.setattr(
        chat_runtime_sharing,
        "_tree_placement_reader",
        lambda key: (_key(8) if key == _key(9) else key, True),
    )
    host.masked.add(_key(8))

    async def scenario():
        _root, masked = await host.start(8)
        share, engine = await _in_its_own_launch(host, lambda: host.masked.add(_key(9)), n=9)
        assert engine is masked and share.joined
        return share

    share = _run(scenario())
    assert share._provider._session_facts.masks is Tri.YES


@pytest.mark.parametrize(
    ("point", "moments", "readings"),
    [("its history", 0.9, 1), ("its history", 1.0, 2), ("the facts", 9.0, 1)],
    ids=["within", "past", "counted-from-its-end"],
)
def test_a_reading_holds_for_a_moment(host, point, moments, readings):
    def passes() -> None:
        host.now += moments * chat_share_fabric._READING_HOLDS_SECS

    async def scenario():
        _first, engine = await host.start(1)
        host.trips.clear()
        host.during[point], host.facts_read = passes, 0
        share, same = await host.start(2, resumes="sess_returning")
        assert same is engine and share.joined

    _run(scenario())
    assert (host.facts_read, host.trips.count("_read_account")) == (readings, 1)


@pytest.mark.parametrize("masked", [False, True], ids=["plain", "with-folders-hidden"])
def test_a_chat_placed_at_once_is_read_once(host, monkeypatch, masked):
    if masked:  # both chats are one tree's, whose engine runs with the folders hidden
        monkeypatch.setattr(
            chat_runtime_sharing, "_tree_placement_reader", lambda _chat: (_key(1), True)
        )
        host.masked |= {_key(1), _key(2)}

    async def scenario():
        _first, engine = await host.start(1)
        host.trips.clear()
        host.facts_read = 0
        share, same = await host.start(2)
        assert same is engine and share.joined
        return share

    share = _run(scenario())
    # The reading, the account, and the joiner's own admission, which may wait for a refresh.
    assert len(host.trips) == 3, host.trips
    assert host.facts_read == 1
    assert share._provider._session_facts is not None


@pytest.mark.parametrize("when", ["before the reading", "after it"])
def test_another_account_counts_however_short_it_all_was(host, when):
    """The session layer reads the account before the start, which may also be a second try,
    so it is asked for again once the start has its engine."""

    async def scenario():
        _first, engine = await host.start(1)
        prepared = host.provider(2)
        if when == "before the reading":
            host.sign_in_again()
        share = await host.read(prepared)
        host.account = "acct-B"
        assert await share.place(host.spawn) is not engine
        return share

    assert _run(scenario()).key.spawn_identity == "acct-B"


@pytest.mark.parametrize("allowed", [True, False], ids=["allowed", "withdrawn"])
@pytest.mark.parametrize("when", ["before the reading", "after it"])
def test_the_owners_change_about_the_coder_variables_counts(host, monkeypatch, when, allowed):
    """An engine keeps the variables of a Coder workspace it was launched with, so the next
    chat goes to another one, however short it all was, and the chats after it join that."""
    monkeypatch.setenv("CODER_AGENT_TOKEN", "made-up-token")
    grant = SimpleNamespace(held=not allowed)
    monkeypatch.setattr(
        "kiro_crew.ssh_auth_sock_consent.coder_agent_env_granted", lambda: grant.held
    )
    host.launched_with = lambda: frozenset({"CODER_AGENT_TOKEN"} if grant.held else ())

    async def scenario():
        _first, before = await host.start(1)
        prepared = host.provider(2)
        if when == "before the reading":
            grant.held = allowed
        share = await host.read(prepared)
        assert ("coder_agent_env" in share.key.sandbox_mode) is grant.held
        grant.held = allowed
        engine = await share.place(host.spawn)
        _third, same = await host.start(3)
        assert engine is not before and same is engine
        return share

    assert ("coder_agent_env" in _run(scenario()).key.sandbox_mode) is allowed


@pytest.mark.parametrize("by", ["the session layer", "the placement"])
def test_an_account_that_could_not_be_read_shares_no_engine(host, by):
    """The other read may name another account than the one the chat signs in with."""

    async def scenario():
        _first, engine = await host.start(1)
        provider = host.provider(2)
        if by == "the session layer":
            provider.pre_spawn_identity = ""
        else:
            host.account = ""
        share = await host.read(provider)
        assert await share.place(host.spawn) is not engine

    _run(scenario())


@pytest.mark.parametrize(
    "change",
    [_Host.opt_in, _Host.turn_on_hard_limits, _Host.hide_folders_from_the_second],
    ids=["its agent opts in", "hard limits", "hidden folders"],
)
def test_what_keeps_a_chat_apart_counts_while_its_start_still_reads(host, change):
    """However long the reading takes: no second one follows when the chat joins at once."""

    async def scenario():
        _first, engine = await host.start(1)
        host.during["its servers"] = lambda: change(host)
        share = await host.read(host.provider(2))
        # Refused a shared engine, or keyed for one of its own kind.
        assert share is None or await share.place(host.spawn) is not engine

    _run(scenario())


#: Each rule that needs a read, in the order they refuse.
_RULES = [
    "kas_engine_not_shareable",
    "member_session",
    "native_subagents",
    "shared_crew_hard_limits",
    "session_engine_native",
]


@pytest.mark.parametrize("first", range(len(_RULES)), ids=_RULES)
def test_the_rules_refuse_in_their_order(host, monkeypatch, first):
    """Every rule from *first* on refuses: the code is that one's, nothing is read past a
    rule the session's facts do not decide, and the agent budget is told whether the engine
    shares either way."""
    provider = host.provider(1)
    provider.member_context = first < 2
    host.opt_in()
    refuses = _RULES[first:]
    ready = "kas_engine_not_shareable" not in refuses
    noted: dict[str, bool] = {}
    monkeypatch.setattr(chat_share_fabric, "note_kas_ready", noted.__setitem__)
    monkeypatch.setattr(chat_share_fabric, "kas_chat_sharing_ready", lambda *_a: ready)
    monkeypatch.setattr(
        chat_share_fabric, "_refuses_native_subagents", lambda *_a: "native_subagents" in refuses
    )
    host.hard_limits = "shared_crew_hard_limits" in refuses
    if first < 3:
        host.during["its servers"] = lambda: pytest.fail("read past the refusal")

    assert _run(host.read(provider)) is None
    assert provider._join_refusal == _RULES[first]
    assert host.facts_read == (first >= 3)
    assert noted == {"": ready}
    assert len(host.trips) == 1

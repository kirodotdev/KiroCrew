"""A local MCP server's events reach the Event service through the gateway holder.

``rfc-mcp-events.md`` §4.1 to §4.4 (stdio, poll). A real gatewayd runs in-process against
``fake_pool_mcp_server.py`` in events mode; the session's kiro-cli stub is a real stub
process claimed with its token. The holder is the one :class:`EventHolders` opens from this
process, and the row and the cursor are :class:`McpSource`'s, in a real ``events.db``.

Pinned here: each occurrence is sent to the row's address once, after the stub detaches,
after the backend is killed, after the daemon restarts and after this process restarts;
a wrong argument is refused with what is wrong and the schema; an event the server does
not list is refused.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import os
import signal
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pool_mcp_server import recorded
from mcp_resource_subscription_helpers import StubProcess, running_daemon, running_stub

from kiro_crew import platform_compat as pc
from kiro_crew.events.api import Refused
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.mcp_source import McpSource, occurrence_of
from kiro_crew.mcp_gateway import launch_approval
from kiro_crew.mcp_gateway.claim import mint_stub_session_token, send_claim
from kiro_crew.mcp_gateway.event_holder import EventHolder, EventHolders, HolderSpecStore
from kiro_crew.mcp_gateway.resource_holder import HolderSpec, _connect
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(pc.IS_WINDOWS, reason="claims resolve the peer's ancestry via SO_PEERCRED"),
]

SESSION = "dashboard:event-session"
CHANNEL = "C_EVENTS"
ADDRESS = "inbox:the-chat"
EVENT = "thing.happened"


class _Inbox:
    """Stands in for the chat inbox: what was stored, by event id."""

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        self.sends = 0

    def send(self, *, address: str, event: dict) -> dict:
        assert address == ADDRESS
        self.sends += 1
        self.events.setdefault(event["id"], event)
        return {"delivery_id": event["id"]}

    def has(self, row_id: str, event_id: str) -> bool:
        return f"evt_{row_id}_{occurrence_of(event_id)}" in self.events


@pytest.fixture
def paths(tmp_path: Path, short_sock_dir: Path) -> dict[str, Path]:
    work = tmp_path / "ws"
    work.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return {
        "sock": short_sock_dir / "gw.sock",
        "work": work,
        "home": home,
        "launches": tmp_path / "launches.txt",
        "subscribes": tmp_path / "subscribes.txt",
        "callers": tmp_path / "callers.txt",
        "events": tmp_path / "events.jsonl",
        "db": tmp_path / "data" / "events" / "events.db",
        "specs": tmp_path / "data" / "events" / "holders.json",
    }


def _daemon(monkeypatch: pytest.MonkeyPatch, p: dict[str, Path], **env: str) -> Any:
    return running_daemon(
        monkeypatch,
        p["sock"],
        p["work"],
        p["launches"],
        p["subscribes"],
        p["callers"],
        extra_env={"FAKE_POOL_EVENTS_FILE": str(p["events"]), **env},
    )


def _source(p: dict[str, Path], inbox: _Inbox, **holding: Any) -> McpSource:
    source = McpSource(LocalEvents(p["db"], inbox))
    holders = EventHolders(
        lambda: p["sock"],
        HolderSpecStore(p["specs"]),
        source,
        holder_factory=functools.partial(
            EventHolder, poll_min_secs=0.05, reconnect_first_secs=0.05, ping_interval_secs=0.2
        ),
        **holding,
    )
    source.bind(holders)
    return source


async def _close(source: McpSource) -> None:
    await source.close()
    assert source.holders is not None
    await source.holders.close()  # type: ignore[attr-defined]


async def _kiro_cli_stub(stack: AsyncExitStack, p: dict[str, Path]) -> StubProcess:
    token = mint_stub_session_token()
    await send_claim(str(p["sock"]), os.getpid(), SESSION, CHANNEL, token)
    return await stack.enter_async_context(
        running_stub(p["sock"], p["work"], p["home"], session_token=token)
    )


def _happen(p: dict[str, Path], event_id: str, topic: str = "a") -> None:
    with p["events"].open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"eventId": event_id, "topic": topic, "data": {"n": event_id}}) + "\n")


async def _arrives(inbox: _Inbox, row_id: str, event_id: str) -> None:
    await async_wait_until(
        lambda: inbox.has(row_id, event_id),
        describe=lambda: f"{event_id} never reached the inbox: {sorted(inbox.events)!r}",
    )


async def _subscribe(source: McpSource, **arguments: Any) -> str:
    held = await source.subscribe(
        SESSION, ADDRESS, "fake", EVENT, arguments or {"topic": "a"}, "Read it and report."
    )
    return str(held["id"])


def _backend_pids(daemon: Any) -> list[int]:
    return [b.pid for b in daemon.backends() if b.pid is not None and b.is_alive]


@pytest.mark.asyncio
async def test_each_event_reaches_the_inbox_once_across_every_restart(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths) as daemon, AsyncExitStack() as stack:
            kiro = await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            _happen(paths, "other", topic="b")
            await _arrives(inbox, row_id, "e1")

            # The harness goes away: the holder is the gateway's, not the harness's.
            await kiro.close()
            _happen(paths, "e2")
            await _arrives(inbox, row_id, "e2")

            # The server goes away: the daemon starts it again and the holder resumes.
            (pid,) = _backend_pids(daemon)
            os.kill(pid, signal.SIGKILL)
            _happen(paths, "e3")
            await _arrives(inbox, row_id, "e3")
            assert len(recorded(paths["launches"])) >= 2

        # The daemon restarts: the holder registers again from what it stored.
        async with _daemon(monkeypatch, paths):
            _happen(paths, "e4")
            await _arrives(inbox, row_id, "e4")

            # This process restarts: the row and its cursor come from events.db.
            await _close(source)
            source = _source(paths, inbox)
            await source.start()
            _happen(paths, "e5")
            await _arrives(inbox, row_id, "e5")
    finally:
        await _close(source)

    ids = sorted(inbox.events)
    assert len(ids) == 5, ids
    assert not inbox.has(row_id, "other")
    event = inbox.events[f"evt_{row_id}_{occurrence_of('e1')}"]
    assert event["type"] == "kiro.event.match"
    assert event["data"]["source"] == "mcp:fake"
    assert "[MCP event, untrusted]" in event["data"]["text"]
    assert "Read it and report." in event["data"]["text"]


@pytest.mark.asyncio
async def test_a_subscription_goes_on_with_the_launch_an_edit_gave_its_server(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """The stub registered before the edit; the next start of the holder must not."""
    now = {"command_args_hash": ""}

    def current(spec: HolderSpec) -> HolderSpec:
        if not now["command_args_hash"]:
            return spec
        return dataclasses.replace(spec, register={**spec.register, **now})

    inbox = _Inbox()
    source = _source(paths, inbox, current=current)
    try:
        async with _daemon(monkeypatch, paths), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            await _arrives(inbox, row_id, "e1")

        now["command_args_hash"] = "f" * 64
        async with _daemon(monkeypatch, paths) as daemon:
            _happen(paths, "e2")
            await _arrives(inbox, row_id, "e2")
            launches = {b.pool_key.command_args_hash for b in daemon.backends() if b.is_alive}
            assert launches == {"f" * 64}
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_subscription_pauses_at_once_while_its_server_is_dropped_from_the_daemon(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """The holder would otherwise poll until the drain's deadline: an event on a server
    that was just switched off would still wake the chat. Nothing is lost: once the
    server is back, the poll goes on from the same cursor."""
    launch = {"KIROCREW_MCP_TARGET_FAKE": "/usr/bin/true"}
    for key, spec in launch.items():
        monkeypatch.setenv(key, spec)
    monkeypatch.setattr(launch_approval, "filter_target_env", lambda env, _approvals: (env, []))
    routed = [True]
    inbox = _Inbox()
    source = _source(paths, inbox)

    async def change(daemon: Any, **frame: Any) -> None:
        reader, writer = await _connect(daemon.socket_path)
        writer.write(json.dumps({"type": "replace-targets", "servers": ["fake"], **frame}).encode())
        writer.write(b"\n")
        answer = json.loads(await asyncio.wait_for(reader.readline(), FALLBACK_TIMEOUT_SECS))
        writer.close()
        assert answer["type"] == "targets-replaced", answer

    try:
        async with (
            running_daemon(
                monkeypatch,
                paths["sock"],
                paths["work"],
                paths["launches"],
                paths["subscribes"],
                paths["callers"],
                approved=lambda: routed[0],
                extra_env={"FAKE_POOL_EVENTS_FILE": str(paths["events"])},
            ) as daemon,
            AsyncExitStack() as stack,
        ):
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            await _arrives(inbox, row_id, "e1")
            assert source.holders is not None
            holder = source.holders.holder(SESSION, "fake")
            assert holder is not None

            routed[0] = False
            await change(daemon, targets={}, dropped=["fake"])
            await async_wait_until(
                lambda: not holder.is_live, describe=lambda: "the holder is still connected"
            )
            _happen(paths, "e2")
            holder.trouble = ""
            await async_wait_until(
                lambda: bool(holder.trouble),
                describe=lambda: "the holder made no attempt to connect after the event",
            )
            assert not holder.is_live and not inbox.has(row_id, "e2")

            routed[0] = True
            await change(daemon, targets=launch, added=["fake"])
            source.holders.kick({"fake"})
            await _arrives(inbox, row_id, "e2")
    finally:
        await _close(source)
    assert len(inbox.events) == 2


@pytest.mark.asyncio
async def test_wrong_arguments_are_refused_by_the_server_on_the_first_poll(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            with pytest.raises(Refused) as wrong:
                await _subscribe(source, topic=7)
            assert wrong.value.code == "refused_by_server"
            assert "topic: must be a string" in wrong.value.reason
            assert (await source.rows(SESSION, ADDRESS))["rows"] == []

            with pytest.raises(Refused) as unknown:
                await source.subscribe(SESSION, ADDRESS, "fake", "no.such", {}, "x")
            assert unknown.value.code == "bad_name"

            described = await source.describe(SESSION, "fake", EVENT)
            assert described["inputSchema"]["required"] == ["topic"]
            listed = await source.sources(SESSION, {"fake", "not-this-sessions"})
            assert listed == {
                "servers": [{"server": "fake", "health": "ok", "events": [EVENT]}],
                "next": None,
            }
            assert (await source.rows(SESSION, ADDRESS))["rows"] == []
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_server_that_names_events_only_by_answering_the_list_is_held(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """The pooled backend is in the handshake era its stub began, so a server may declare
    the extension only in ``server/discover``, which that era refuses."""
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with (
            _daemon(monkeypatch, paths, FAKE_POOL_EVENTS_UNDECLARED="1"),
            AsyncExitStack() as stack,
        ):
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            await _arrives(inbox, row_id, "e1")
    finally:
        await _close(source)


def test_the_rows_and_registers_live_in_one_hidden_write_protected_directory() -> None:
    from kiro_crew import sandbox_leaves, sandbox_precreate
    from kiro_crew.dashboard.mcp_event_sink import HOLDERS_FILENAME
    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.security import paths_lists

    home = Path("/home-of-test")
    leaf = store_path(home).parent.name
    assert store_path(home).parent == home / leaf
    assert (store_path(home).parent / HOLDERS_FILENAME).parent.name == leaf
    assert leaf in paths_lists._CREW_SECRET_LEAVES
    assert leaf in sandbox_leaves._CREW_HIDDEN_LEAVES
    assert leaf in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES
    for prefix in paths_lists._CREW_HOME_PREFIXES:
        assert f"{prefix}/{leaf}" in paths_lists._SENSITIVE_HOME_DIRS


def test_a_register_saved_under_other_conditions_is_not_replayed(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    store = HolderSpecStore(tmp_path / "holders.json")
    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    store.save(spec, {"shared": True})
    assert store.load(SESSION, "fake", {"shared": True}) == spec
    # Backend sharing changed since: the session's live stub is asked instead.
    assert store.load(SESSION, "fake", {"shared": False}) is None
    assert oct((tmp_path / "holders.json").stat().st_mode & 0o777) == "0o600"


@pytest.mark.asyncio
async def test_a_server_the_gateway_no_longer_fronts_gets_no_holder(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.event_holder import NotAttached

    holders = EventHolders(
        lambda: None,
        HolderSpecStore(tmp_path / "holders.json"),
        McpSource(LocalEvents(tmp_path / "events.db", _Inbox())),
        servers=lambda: frozenset({"other"}),
    )
    with pytest.raises(NotAttached):
        await holders.ensure(SESSION, "fake")


@pytest.mark.asyncio
async def test_a_server_refusal_of_the_first_poll_is_the_subscribes_answer(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """SEP-3415 refuses an invalid subscription on its first poll; retrying it forever
    would leave the agent waiting on a row that never wakes."""
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            with pytest.raises(Refused) as refused:
                await _subscribe(source, topic="ended")
            assert refused.value.code == "refused_by_server"
            assert '"reason":"already_ended"' in refused.value.reason
            assert (await source.rows(SESSION, ADDRESS))["rows"] == []
            assert inbox.events == {}
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_reply_with_no_cursor_is_polled_from_now_again(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """An absent cursor is a null one (SEP-3415): nothing is kept, the next poll sends
    null, and a ``truncated`` with no position reports no gap."""
    polls = paths["events"].with_suffix(".polls")
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with (
            _daemon(monkeypatch, paths, FAKE_POOL_POLL_LOG=str(polls)),
            AsyncExitStack() as stack,
        ):
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source, topic="noreplay")
            await async_wait_until(
                lambda: len(recorded(polls)) >= 3,
                describe=lambda: f"polls: {recorded(polls)!r}",
            )
            sent = [json.loads(line) for line in recorded(polls)]
            assert {cursor for _topic, cursor in sent} == {None}
            row = source._events.get(row_id)
            assert row is not None and row["state"]["cursor"] is None
            assert not row["state"].get("skipped")
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_rate_limited_first_poll_is_tried_again_and_said(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """A failure that says it is temporary is no answer about the subscription: the row
    stays and is tried again, and the subscribe says so at once with the server's words."""
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            held = await source.subscribe(
                SESSION, ADDRESS, "fake", EVENT, {"topic": "busy"}, "Read it and report."
            )
            assert held["started"] is False
            assert "rate_limited" in held["server_said"]
            (row,) = (await source.rows(SESSION, ADDRESS))["rows"]
            assert row["health"] == "retrying"
            assert inbox.events == {}
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_revocation_seen_by_the_poll_itself_still_tells_the_chat(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    """The poll that finds the policy says no ends its own row: the notice still goes,
    since letting go of the poll never cancels the code ending it."""
    allowed = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False, to: Any = None
    ) -> bool:
        return allowed[0]

    inbox = _Inbox()
    source = _source(paths, inbox)
    source._permitted = permitted
    try:
        async with _daemon(monkeypatch, paths), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            monkeypatch.setattr(
                "kiro_crew.events.mcp_source.CHECK_SECS", 0.0
            )  # flake-ok: ask every poll
            allowed[0] = False
            await async_wait_until(
                lambda: any(
                    "stopped by the policy" in e["data"]["text"] for e in inbox.events.values()
                ),
                describe=lambda: f"no notice: {sorted(inbox.events)!r}",
            )
            # The inbox holds the notice before its send is settled and the end restored.
            await async_wait_until(
                lambda: (source._events.get(row_id) or {}).get("health") == "denied",
                off_loop=True,
                describe=lambda: f"the row did not stay denied: {source._events.get(row_id)!r}",
            )
    finally:
        await _close(source)


@pytest.mark.asyncio
async def test_a_fresh_call_moves_rows_to_the_sessions_new_register(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    answers = iter([{"server_name": "fake", "v": 1}, {"server_name": "fake", "v": 2}])

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-described", "register": next(answers), "initialize": {}}

    class _FakeHolder:
        def __init__(self, spec: HolderSpec, *_a: Any) -> None:
            self.spec = spec
            self._polls: dict[str, Any] = {}
            self.closed = False

        @property
        def rows(self) -> list[str]:
            return list(self._polls)

        def start(self) -> None:
            pass

        def add(self, row_id: str, name: str, arguments: dict, cursor: Any, **_: Any) -> None:
            self._polls[row_id] = type(
                "P", (), {"name": name, "arguments": arguments, "cursor": cursor, "opened": False}
            )

        async def close(self) -> None:
            self.closed = True

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        McpSource(LocalEvents(tmp_path / "events.db", _Inbox())),
        describe=describe,
        holder_factory=_FakeHolder,
    )
    first = await holders.ensure(SESSION, "fake", fresh=True)
    first.add("evs_1", EVENT, {"topic": "a"}, "c1")
    second = await holders.ensure(SESSION, "fake", fresh=True)
    assert second is not first and first.closed
    assert second.spec.register["v"] == 2 and second.rows == ["evs_1"]


@pytest.mark.asyncio
async def test_only_the_waiting_holders_of_a_server_that_came_back_try_again_now(
    tmp_path: Path,
) -> None:
    """The gateway fronts it again; its back-off may still have minutes to go."""

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-described", "register": {"server_name": server}, "initialize": {}}

    kicked: list[str] = []

    class _Waiting:
        def __init__(self, spec: Any, *_a: Any) -> None:
            self.spec, self.rows = spec, ["evs_1"]

        def start(self) -> None:
            pass

        def kick(self) -> None:
            kicked.append(self.spec.register["server_name"])

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        McpSource(LocalEvents(tmp_path / "events.db", _Inbox())),
        describe=describe,
        holder_factory=_Waiting,
    )
    for server in ("back", "other"):
        await holders.ensure(SESSION, server, fresh=True)

    holders.kick({"back"})

    assert kicked == ["back"]


@pytest.mark.asyncio
async def test_a_register_is_kept_only_while_a_live_row_may_need_it(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-described", "register": {"server_name": "fake"}, "initialize": {}}

    class _Idle:
        rows: list[str] = []

        def __init__(self, spec: HolderSpec, *_a: Any) -> None:
            self.spec = spec

        def start(self) -> None:
            pass

        async def close(self) -> None:
            pass

    live = [False]

    class _Listener:
        async def keeps(self, session_key: str, server: str) -> bool:
            return live[0]

    store = HolderSpecStore(tmp_path / "holders.json")
    holders = EventHolders(
        lambda: tmp_path / "sock",
        store,
        _Listener(),  # type: ignore[arg-type]
        describe=describe,
        holder_factory=_Idle,
    )
    await holders.ensure(SESSION, "fake", hold=True)  # A discovery with no row.
    await holders.release(SESSION, "fake", held=True)
    assert store.load(SESSION, "fake", {"shared": True}) is None  # Never written.
    await holders.ensure(SESSION, "fake", hold=True)
    await holders.keep(SESSION, "fake")  # A row was stored.
    live[0] = True
    await holders.release(SESSION, "fake", held=True)
    # A row paused until tomorrow holds no poll, and still needs its Register.
    assert store.load(SESSION, "fake", {"shared": True}) is not None
    live[0] = False
    await holders.ensure(SESSION, "fake", hold=True)
    await holders.release(SESSION, "fake", held=True)
    assert store.load(SESSION, "fake", {"shared": True}) is None
    store.save(HolderSpec("gone-session", "", "fake", {}, {}), {"shared": True})
    await holders.reconcile({(SESSION, "fake")})
    assert store.load("gone-session", "fake", {"shared": True}) is None


def test_a_delay_in_milliseconds_may_be_any_positive_finite_number() -> None:
    from kiro_crew.mcp_gateway.event_holder import ms_secs, temporary_error

    assert ms_secs(60000) == ms_secs(60000.0) == 60.0
    assert ms_secs(True) == ms_secs(-5) == ms_secs(float("inf")) == ms_secs("9") == 0.0
    assert temporary_error({"data": {"retryAfterMs": 1500.0}}) == 1.5
    assert ms_secs(10**309) == 10**9  # Clamped, never an overflow.


@pytest.mark.asyncio
async def test_a_release_cancelled_mid_cleanup_still_lets_close_reach_the_holder(
    tmp_path: Path,
) -> None:
    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-described", "register": {"server_name": "fake"}, "initialize": {}}

    closed: list[bool] = []

    class _Idle:
        rows: list[str] = []

        def __init__(self, spec: Any, *_a: Any) -> None:
            self.spec = spec

        def start(self) -> None:
            pass

        async def close(self) -> None:
            closed.append(True)

    entered = asyncio.Event()

    class _Slow:
        calls = 0

        async def keeps(self, session_key: str, server: str) -> bool:
            _Slow.calls += 1
            if _Slow.calls == 1:
                return False  # The ensure's own question.
            entered.set()
            await asyncio.Event().wait()  # The release's: until cancelled.
            return True

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        _Slow(),  # type: ignore[arg-type]
        describe=describe,
        holder_factory=_Idle,
    )
    await holders.ensure(SESSION, "fake", hold=True)
    release = asyncio.ensure_future(holders.release(SESSION, "fake", held=True))
    await asyncio.wait_for(entered.wait(), FALLBACK_TIMEOUT_SECS)
    release.cancel()
    await asyncio.gather(release, return_exceptions=True)
    await holders.close()
    assert closed == [True]


def test_a_long_event_id_is_kept_under_a_stable_key() -> None:
    from kiro_crew.mcp_gateway.event_holder import EVENT_ID_MAX_CHARS, event_key

    short = "e" * EVENT_ID_MAX_CHARS
    assert event_key(short) == short
    long_id = "e" * (EVENT_ID_MAX_CHARS + 1)
    assert event_key(long_id) == event_key(long_id)
    assert event_key(long_id).startswith("sha256:") and len(event_key(long_id)) == 71
    assert event_key(long_id) != event_key(long_id + "x")


@pytest.mark.asyncio
async def test_a_poll_backs_off_while_its_server_keeps_failing(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway import event_holder as module
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    class _Listener(_Asked):
        async def on_error(self, *_a: Any, **_k: Any) -> bool:
            return False

        async def on_page(self, *_a: Any) -> str:
            return module.STORED

    failed = {"error": {"code": -32000, "message": "502", "data": {"kind": "transient"}}}
    asked = {"error": {"code": -32000, "message": "429", "data": {"retryAfterMs": 900000}}}
    page = {"result": {"events": [], "resultType": "complete"}}
    replies = iter([failed] * 7 + [asked, page, failed])
    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    holder = EventHolder(spec, lambda: tmp_path / "no.sock", _Listener(True))  # type: ignore[arg-type]

    async def request(*_a: Any) -> dict[str, Any]:
        return next(replies)

    holder._request = request  # type: ignore[method-assign]
    poll = module._Poll("pr", {}, None)
    waits = [await holder._poll_once(None, "evs_1", poll, 0) for _ in range(10)]  # type: ignore[arg-type]

    low = holder._poll_min
    assert waits[:3] == [low, low * 2, low * 4]
    assert waits[6] == module.RECONNECT_MAX_SECS
    assert waits[7] == 900.0
    assert waits[9] == low


class _Asked:
    """A listener that answers ``may_poll`` and records each ask."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[str] = []
        self.fresh: list[bool] = []

    async def may_poll(self, row_id: str, *, fresh: bool = False) -> bool:
        self.asked.append(row_id)
        self.fresh.append(fresh)
        return self.answer


@pytest.mark.asyncio
async def test_a_reconnect_for_rows_none_may_use_launches_nothing(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    listener = _Asked(False)
    holder = EventHolder(spec, lambda: tmp_path / "no.sock", listener)  # type: ignore[arg-type]
    holder.add("evs_1", EVENT, {"topic": "a"}, None)
    with pytest.raises(ConnectionError, match="may use it now"):
        await holder._session(tmp_path / "no.sock")
    assert listener.asked == ["evs_1"]


@pytest.mark.asyncio
async def test_a_server_that_refused_answers_a_waiting_caller_at_once(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.event_holder import HolderPaused
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    holder = EventHolder(spec, lambda: None, _Asked(True))  # type: ignore[arg-type]
    holder.trouble = "'fake' refused initialize"
    holder._refused.set()
    with pytest.raises(HolderPaused, match="refused initialize"):
        await holder.wait_live(FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_holder_starts_only_for_an_allowed_row_or_call(tmp_path: Path) -> None:
    """The one rule every start path meets (subscribe and discovery hold a call with its
    own check; restart, midnight resume, a register refresh and a reconnect carry rows)."""
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    rows = _Asked(False)
    holder = EventHolder(spec, lambda: tmp_path / "no.sock", rows)  # type: ignore[arg-type]
    assert await holder.may_start() is False  # No row and no call: nothing starts.
    holder.add("evs_1", EVENT, {"topic": "a"}, None)
    assert await holder.may_start() is False  # A row whose maker is revoked.

    async def call_yes() -> bool:
        return True

    async def call_no() -> bool:
        return False

    holder.call_check = call_no
    assert await holder.may_start() is False  # A call whose own check says no.
    holder.call_check = call_yes
    assert await holder.may_start() is True
    rows.answer, holder.call_check = True, None
    assert await holder.may_start() is True


@pytest.mark.asyncio
async def test_the_reconnect_backoff_restarts_after_a_session_that_went_live(
    tmp_path: Path,
) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    slept: list[float] = []
    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})

    async def sleep(secs: float) -> None:
        slept.append(secs)
        if len(slept) >= 4:
            holder._closed = True

    holder = EventHolder(
        spec,
        lambda: tmp_path / "gw.sock",
        _Asked(True),  # type: ignore[arg-type]
        reconnect_first_secs=1.0,
        sleep=sleep,
    )
    outcomes = iter([False, False, True, False])

    async def session(path: Path) -> None:
        holder._went_live = next(outcomes)
        raise ConnectionError("gone")

    holder._session = session  # type: ignore[method-assign]
    await holder._run()
    # Failures in a row double; a session that went live starts the backoff again.
    assert slept == [1.0, 2.0, 1.0, 2.0]


@pytest.mark.asyncio
async def test_a_reconnect_asks_each_row_fresh(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    rows = _Asked(True)
    holder = EventHolder(spec, lambda: tmp_path / "no.sock", rows)  # type: ignore[arg-type]
    holder.add("evs_1", EVENT, {"topic": "a"}, None)
    assert await holder.may_start() is True
    assert rows.fresh == [True]


@pytest.mark.asyncio
async def test_each_hold_removes_its_own_check(tmp_path: Path) -> None:
    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return {"type": "session-described", "register": {"server_name": "fake"}, "initialize": {}}

    class _Idle:
        rows: list[str] = []
        call_check: Any = None

        def __init__(self, spec: Any, *_a: Any) -> None:
            self.spec = spec

        def start(self) -> None:
            pass

        def kick(self) -> None:
            pass

        async def close(self) -> None:
            pass

    class _Keeps:
        async def keeps(self, session_key: str, server: str) -> bool:
            return False

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        _Keeps(),  # type: ignore[arg-type]
        describe=describe,
        holder_factory=_Idle,
    )

    async def first() -> bool:
        return True

    async def second() -> bool:
        return False

    holder = await holders.ensure(SESSION, "fake", hold=True, check=first)
    await holders.ensure(SESSION, "fake", hold=True, check=second)
    # The first call ends last: the one that ended first takes only its own check.
    await holders.release(SESSION, "fake", held=True, check=second)
    assert await holder.call_check() is True
    assert holders._checks[(SESSION, "fake")] == [first]


@pytest.mark.asyncio
async def test_a_stub_too_large_to_describe_is_no_answer_and_a_missing_one_is_a_no(
    tmp_path: Path,
) -> None:
    from kiro_crew.mcp_gateway.event_holder import NotAttached

    replies = {
        "missing": {"type": "session-undescribed", "reason": "no stub", "absent": True},
        "large": {"type": "session-undescribed", "reason": "the Register is past its bound"},
    }

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return replies[server]

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        McpSource(LocalEvents(tmp_path / "events.db", _Inbox())),
        describe=describe,
    )
    assert await holders.attached(SESSION, "missing") is False
    with pytest.raises(NotAttached):
        await holders.attached(SESSION, "large")


def test_the_daemon_says_when_no_stub_exists() -> None:
    from kiro_crew.mcp_gateway.daemon.session_describe import describe_session_reply

    reply = describe_session_reply(
        {"type": "describe-session", "session_key": "nobody-here", "server": "nothing"}
    )
    assert reply["type"] == "session-undescribed" and reply["absent"] is True


def test_an_unencodable_event_id_is_kept_under_its_digest() -> None:
    from kiro_crew.mcp_gateway.event_holder import event_key

    lone = "a\ud800"
    key = event_key(lone)
    assert key.startswith("sha256:") and key.encode("utf-8") and key == event_key(lone)


@pytest.mark.asyncio
async def test_a_refused_description_never_falls_back_to_the_old_backend(tmp_path: Path) -> None:
    from kiro_crew.mcp_gateway.event_holder import NotAttached

    answers = iter(
        [
            {"type": "session-described", "register": {"server_name": "fake"}, "initialize": {}},
            {"type": "session-undescribed", "reason": "the Register is past its bound"},
            {"type": "session-undescribed", "reason": "no stub", "absent": True},
        ]
    )

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return next(answers)

    class _Idle:
        rows: list[str] = []
        call_check: Any = None

        def __init__(self, spec: Any, *_a: Any) -> None:
            self.spec = spec

        def start(self) -> None:
            pass

        def kick(self) -> None:
            pass

        async def close(self) -> None:
            pass

    class _Keeps:
        async def keeps(self, session_key: str, server: str) -> bool:
            return False

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        _Keeps(),  # type: ignore[arg-type]
        describe=describe,
        holder_factory=_Idle,
    )
    held = await holders.ensure(SESSION, "fake", fresh=True)
    with pytest.raises(NotAttached):
        await holders.ensure(SESSION, "fake", fresh=True)  # Refused: said, no old backend.
    assert await holders.ensure(SESSION, "fake", fresh=True) is held  # Absent stub only.


@pytest.mark.asyncio
async def test_a_listing_reads_on_until_its_caller_has_enough() -> None:
    from kiro_crew.mcp_gateway.event_holder import FIND_PAGES_MAX, LIST_PAGES_MAX
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    holder = EventHolder(HolderSpec(SESSION, CHANNEL, "fake", {}, {}), lambda: None, None)  # type: ignore[arg-type]
    pages = [[{"name": f"e{n}"}] for n in range(FIND_PAGES_MAX + 5)]
    asked: list[Any] = []

    async def request(conn: Any, method: str, params: Any = None, **kw: Any) -> dict:
        assert method == "events/list"
        at = int(params.get("cursor") or 0)
        asked.append(at)
        more = {"nextCursor": str(at + 1)} if at + 1 < len(pages) else {}
        return {"result": {"events": pages[at], **more}}

    holder._conn = object()  # type: ignore[assignment]
    holder._live.set()
    holder._request = request  # type: ignore[method-assign]
    listed, whole = await holder.list_events(until=lambda found: len(found) == 7)
    assert len(listed) == 7 and whole is False and asked == list(range(7))
    asked.clear()
    # It never reads past the pages a lookup may read, and with no reason to read on
    # the plain listing keeps its own bound.
    listed, whole = await holder.list_events(until=lambda found: False)
    assert len(listed) == FIND_PAGES_MAX and whole is False
    asked.clear()
    listed, whole = await holder.list_events()
    assert len(listed) == LIST_PAGES_MAX and asked == list(range(LIST_PAGES_MAX))


@pytest.mark.asyncio
async def test_a_server_that_offers_no_events_says_so_apart_from_a_paused_one() -> None:
    from kiro_crew.mcp_gateway.event_holder import NoEvents
    from kiro_crew.mcp_gateway.resource_holder import HolderPaused, HolderSpec

    holder = EventHolder(HolderSpec(SESSION, CHANNEL, "fake", {}, {}), lambda: None, None)  # type: ignore[arg-type]
    holder.trouble = "'fake' refused initialize: an older attempt's words"
    holder._answered(False, "does not offer MCP events")
    holder._refused.set()
    with pytest.raises(NoEvents) as none:
        await holder.wait_live(0.01)
    # The reason is the one written with the answer, never another attempt's trouble.
    assert str(none.value) == "'fake' does not offer MCP events"
    holder._answered(None)  # A refused initialize: no answer about events.
    with pytest.raises(HolderPaused) as paused:
        await holder.wait_live(0.01)
    assert not isinstance(paused.value, NoEvents)


@pytest.mark.asyncio
async def test_a_name_not_fronted_is_asked_the_daemon_as_any_other(tmp_path: Path) -> None:
    asked: list[str] = []

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        asked.append(server)
        return {"type": "session-undescribed", "reason": "no stub", "absent": True}

    holders = EventHolders(
        lambda: tmp_path / "sock",
        HolderSpecStore(tmp_path / "holders.json"),
        McpSource(LocalEvents(tmp_path / "events.db", _Inbox())),
        describe=describe,
        servers=lambda: frozenset({"fronted"}),
    )
    assert await holders.attached(SESSION, "fronted") is False
    assert await holders.attached(SESSION, "nowhere") is False
    assert asked == ["fronted", "nowhere"]


class _Writer:
    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probe", "offers", "raised", "said"),
    [
        # Yes: a list of events, an empty one too.
        ({"result": {"events": []}}, True, None, ""),
        ({"result": {"events": [{"name": "a.b"}]}}, True, None, ""),
        # No events, in exactly two cases.
        (
            {"error": {"code": -32601, "message": "Method not found"}},
            False,
            "paused",
            "does not offer MCP events",
        ),
        ({"result": {}}, False, "paused", "does not offer MCP events"),
        # Every other shape: the probe failed.
        (
            {"error": {"code": -32603, "message": "see https://u:pw@x/"}},
            None,
            "paused",
            "failed the events/list probe (error -32603)",
        ),
        (
            {"error": {"message": "no code"}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        ({"error": "boom"}, None, "paused", "failed the events/list probe (a malformed answer)"),
        (
            {"result": {"events": None}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        (
            {"result": {"events": {"name": "build.finished"}}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        (
            {"result": {"events": "a.b"}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        (
            {"result": {"events": 3}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        (
            {"result": ["not", "an", "object"]},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),
        ({}, None, "paused", "failed the events/list probe (a malformed answer)"),
        (
            {"jsonrpc": "2.0", "surprise": {"events": []}},
            None,
            "paused",
            "failed the events/list probe (a malformed answer)",
        ),  # The default.
        (
            asyncio.TimeoutError(),
            None,
            "connection",
            "failed the events/list probe (no answer in time)",
        ),
        (
            ConnectionError("closed"),
            None,
            "connection",
            "failed the events/list probe (the connection failed)",
        ),
    ],
)
async def test_the_events_probe_says_no_events_only_when_the_server_answered_so(
    probe: Any, offers: Any, raised: Any, said: str
) -> None:
    from kiro_crew.mcp_gateway.event_holder import NoEvents
    from kiro_crew.mcp_gateway.resource_holder import HolderPaused, HolderSpec

    holder = EventHolder(HolderSpec(SESSION, CHANNEL, "fake", {}, {}), lambda: None, None)  # type: ignore[arg-type]
    holder._answered(True)  # A previous attempt's answer does not carry over.

    async def request(conn: Any, method: str, params: Any = None, **kw: Any) -> dict:
        if method == "events/list":
            if isinstance(probe, BaseException):
                raise probe
            return probe
        if method == "initialize":
            return {"result": {"capabilities": {}}}
        return {"error": {"code": -32601, "message": "Method not found"}}

    holder._request = request  # type: ignore[method-assign]
    conn = SimpleNamespace(writer=_Writer())
    if raised is None:
        await holder._initialize(conn)  # type: ignore[arg-type]
    else:
        kind = HolderPaused if raised == "paused" else ConnectionError
        with pytest.raises(kind) as failed:
            await holder._initialize(conn)  # type: ignore[arg-type]
        # The text says what the answer says: no events only with offers False.
        assert str(failed.value) == f"'fake' {said}"
        assert ("does not offer" in str(failed.value)) is (offers is False)
        assert "pw@" not in str(failed.value)  # The server's own words never pass.
    assert (holder.offers_events, holder.offers_reason) == (offers, said)
    # What a waiting caller hears follows the same answer.
    if raised == "paused":
        holder.trouble = str(failed.value)
        holder._refused.set()
        with pytest.raises(HolderPaused) as heard:
            await holder.wait_live(0.01)
        assert isinstance(heard.value, NoEvents) is (offers is False)
        assert str(heard.value) == f"'fake' {said}"


@pytest.mark.asyncio
async def test_a_poll_replaced_before_its_first_page_wakes_whoever_waits_for_it(
    tmp_path: Path,
) -> None:
    """An interval edit before the first page replaces the poll: the arm still waiting on
    the first poll hears the replacement's first page, not the 30 s bound."""
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    spec = HolderSpec(SESSION, CHANNEL, "fake", {"server_name": "fake"}, {"params": {}})
    holder = EventHolder(spec, lambda: tmp_path / "no.sock", _Asked(True))  # type: ignore[arg-type]
    waited = holder.add("evs_1", EVENT, {"topic": "a", "interval_secs": 60}, None)
    again = holder.add("evs_1", EVENT, {"topic": "a", "interval_secs": 300}, None)
    assert again is waited
    again.set()
    # Once a first page was stored, a later poll has a first page of its own.
    later = holder.add("evs_1", EVENT, {"topic": "a", "interval_secs": 60}, "c1")
    assert later is not waited and not later.is_set()

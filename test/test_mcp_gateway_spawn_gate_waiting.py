"""The spawn gate's ``waiting`` list: who is queued, where, and for which session.

The daemon's ``stats`` reply carries the gate snapshot, and the KAS readiness
barrier reads it to name where each of its own servers stood when it timed out.
These tests pin the list itself (serve order, the same one-based position a
``queued`` keepalive reports, the cap, the tags) and that a stub's spawn is
tagged with its server's name and a digest of the session the daemon attested
for its connection, read when the list is, so a claim that names the connection
while it queues is seen and the register frame's own word never is.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_mcp_gateway_spawn_gate import peer_ok  # noqa: F401 - the confirmed-peer fixture
from test_mcp_gateway_spawn_gate import (
    _admission,
    _fake_pool,
    _FakeWriter,
    _handle,
    _register_frame,
    _resolver,
    _ScriptedReader,
    _within_ceiling,
)

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import admission as adm
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.hashing import queue_session_digest
from kiro_crew.mcp_gateway.pool import BackendPool, PoolAtCapacity, PoolKey
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def _drain(gate: adm.SpawnGate, held: adm.Permit, tasks: list[asyncio.Task[Any]]) -> None:
    """Hand every queued waiter its permit and release it, then the holder's."""
    held.release()
    for task in tasks:
        (await _within_ceiling(task, "a queued waiter's grant")).release()
    assert gate.queued == 0


@pytest.mark.asyncio
async def test_the_list_is_the_queue_in_serve_order_with_each_waiters_tag() -> None:
    clock = _Clock()
    gate = adm.SpawnGate(1, clock=clock)
    held = await gate.acquire(label="held")
    background = asyncio.create_task(
        gate.acquire(label="bg", tag=adm.QueueTag(server="kirocrew-cron", session=lambda: "s-one"))
    )
    await _settle()
    clock.now += 5.0
    person = asyncio.create_task(
        gate.acquire(
            label="fg",
            tag=adm.QueueTag(server="kirocrew-core", session=lambda: "s-two"),
            priority=StartPriority.FOREGROUND,
        )
    )
    await _settle()
    clock.now += 2.5

    assert gate.snapshot()["waiting"] == [
        {
            "position": 1,
            "waited_secs": 2.5,
            "priority": "fg",
            "server": "kirocrew-core",
            "session": "s-two",
        },
        {
            "position": 2,
            "waited_secs": 7.5,
            "priority": "bg",
            "server": "kirocrew-cron",
            "session": "s-one",
        },
    ]
    await _drain(gate, held, [person, background])
    assert gate.snapshot()["waiting"] == []


@pytest.mark.asyncio
async def test_a_listed_position_is_the_one_the_waiters_keepalive_reports() -> None:
    gate = adm.SpawnGate(1)
    held = await gate.acquire(label="held")
    reported: dict[str, int] = {}

    def record(server: str) -> Any:
        async def on_queued(position: adm.QueuePosition) -> None:
            reported[server] = position.position

        return on_queued

    tasks = [
        asyncio.create_task(
            gate.acquire(
                label=server,
                tag=adm.QueueTag(server=server),
                on_queued=record(server),
                keepalive_secs=0.01,
            )
        )
        for server in ("first", "second", "third")
    ]
    await async_wait_until(lambda: len(reported) == 3, describe=lambda: "every waiter reported")
    listed = {entry["server"]: entry["position"] for entry in gate.snapshot()["waiting"]}
    assert listed == reported == {"first": 1, "second": 2, "third": 3}
    await _drain(gate, held, tasks)


@pytest.mark.asyncio
async def test_a_waiter_that_leaves_the_queue_leaves_the_list_and_those_behind_move_up() -> None:
    gate = adm.SpawnGate(1)
    held = await gate.acquire(label="held")
    tasks = [
        asyncio.create_task(gate.acquire(label=name, tag=adm.QueueTag(server=name)))
        for name in ("a", "b", "c")
    ]
    await _settle()
    tasks[0].cancel()
    await asyncio.gather(tasks[0], return_exceptions=True)
    assert [(e["position"], e["server"]) for e in gate.snapshot()["waiting"]] == [
        (1, "b"),
        (2, "c"),
    ]
    await _drain(gate, held, tasks[1:])


@pytest.mark.asyncio
async def test_a_deep_queue_lists_only_its_front() -> None:
    gate = adm.SpawnGate(1)
    held = await gate.acquire(label="held")
    depth = adm.SNAPSHOT_WAITING_CAP + 6
    tasks = [
        asyncio.create_task(gate.acquire(label=f"w{i}", tag=adm.QueueTag(server=f"w{i}")))
        for i in range(depth)
    ]
    await _settle()
    snapshot = gate.snapshot()
    assert snapshot["queued"] == depth
    waiting = snapshot["waiting"]
    assert len(waiting) == adm.SNAPSHOT_WAITING_CAP
    assert [e["position"] for e in waiting] == list(range(1, adm.SNAPSHOT_WAITING_CAP + 1))
    assert waiting[-1]["server"] == f"w{adm.SNAPSHOT_WAITING_CAP - 1}"
    await _drain(gate, held, tasks)


@pytest.mark.asyncio
async def test_a_waiters_session_is_read_when_the_list_is() -> None:
    gate = adm.SpawnGate(1)
    held = await gate.acquire(label="held")
    attested = {"digest": ""}

    def session() -> str:
        if attested["digest"] == "broken":
            raise RuntimeError("identity unreadable")
        return attested["digest"]

    task = asyncio.create_task(
        gate.acquire(label="stub", tag=adm.QueueTag(server="kirocrew-core", session=session))
    )
    await _settle()
    assert gate.snapshot()["waiting"][0]["session"] == ""
    attested["digest"] = "c1a1med"
    assert gate.snapshot()["waiting"][0]["session"] == "c1a1med"
    attested["digest"] = "broken"
    (entry,) = gate.snapshot()["waiting"]
    assert (entry["server"], entry["session"]) == ("kirocrew-core", "")
    await _drain(gate, held, [task])


@pytest.mark.asyncio
async def test_a_waiter_with_no_tag_is_listed_with_empty_names() -> None:
    gate = adm.SpawnGate(1)
    held = await gate.acquire(label="held")
    task = asyncio.create_task(gate.acquire(label="prewarm"))
    await _settle()
    (entry,) = gate.snapshot()["waiting"]
    assert (entry["server"], entry["session"]) == ("", "")
    await _drain(gate, held, [task])


def test_the_session_digest_is_short_stable_and_names_no_session_for_no_key() -> None:
    digest = queue_session_digest("dashboard:chat-1")
    assert digest == queue_session_digest("dashboard:chat-1")
    assert digest != queue_session_digest("dashboard:chat-2")
    assert len(digest) == 16 and "chat" not in digest
    assert queue_session_digest("") == ""


@pytest.mark.asyncio
async def test_acquire_backend_tags_its_spawn_with_the_server_and_the_session() -> None:
    admission = _admission(capacity=1, max_procs=2)
    blocker = await admission.gate.acquire(label="blocker")
    key = PoolKey.from_register(_register_frame(server_name="kirocrew-core"))
    spawn = asyncio.create_task(
        gw._acquire_backend(
            BackendPool(max_backends=4),
            key,
            _resolver,
            admission=admission,
            queue_session=lambda: "d1g35t",
        )
    )
    await async_wait_until(lambda: admission.gate.queued == 1, describe=lambda: "the spawn queued")
    (entry,) = admission.gate.snapshot()["waiting"]
    assert (entry["server"], entry["session"]) == ("kirocrew-core", "d1g35t")
    spawn.cancel()
    await asyncio.gather(spawn, return_exceptions=True)
    blocker.release()
    await admission.close()


#: The first frame a stub sends: the ``ensure_backend`` pre-flight, or, from a stub
#: that predates it, a real MCP frame the daemon spawns lazily for.
_PREFLIGHT = {"type": "ensure_backend"}
_FIRST_FRAME = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


async def _queue_session_named(
    monkeypatch: pytest.MonkeyPatch, first: dict[str, Any] = _PREFLIGHT
) -> str:
    """What the session tag a stub's spawn passes answers while queued."""
    named: list[str] = []

    async def acquire(*_args: Any, **kwargs: Any) -> Any:
        named.append(kwargs["queue_session"]())
        raise PoolAtCapacity("full")

    monkeypatch.setattr(gw, "_acquire_backend", acquire)
    await _handle(
        _ScriptedReader(_register_frame(session_key="dashboard:chat-7"), first),
        _FakeWriter(),
        _fake_pool(),
        _admission(),
    )
    (session,) = named
    return session


@pytest.mark.parametrize("first", [_PREFLIGHT, _FIRST_FRAME], ids=["preflight", "lazy"])
@pytest.mark.asyncio
async def test_the_daemon_names_a_stubs_spawn_by_the_session_it_attested(
    peer_ok, monkeypatch, first  # noqa: F811 - the imported fixture, requested by name
) -> None:
    attested = CallerContext(session_key="dashboard:chat-9", from_gateway=True)
    monkeypatch.setattr(gw, "_token_caller", lambda *_a: attested)
    named = await _queue_session_named(monkeypatch, first)
    assert named == queue_session_digest("dashboard:chat-9")


@pytest.mark.asyncio
async def test_a_register_frames_own_session_key_names_no_session(
    peer_ok, monkeypatch  # noqa: F811 - the imported fixture, requested by name
) -> None:
    # The frame says dashboard:chat-7, but nothing attests it: the stub's
    # connection has no caller, so its queued spawn is named for no session.
    assert await _queue_session_named(monkeypatch) == ""

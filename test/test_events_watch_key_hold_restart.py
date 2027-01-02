"""A watch wake held for the signing key, then sent after a restart, on the path the gateway runs.

The key is read once per process (``token_secret``), so a wake held because it cannot be
read goes only after a restart with a readable key. While it is owed the holder reads no
page (``McpSource.may_poll`` answers no), so no tick can end the watch; after the restart
the outbox drains first and the next page ticks. However long the hold, the wake's
completion deadline counts from the moment the inbox took it, so that page does not stop
the watch and the chat's turn lands on it, for a typed and a gated watch. A gated watch
whose own runtime budget ran out meanwhile stops before its wake is sent. The real
``events.db`` and the turn observer of ``test_events_watch_turn_limits``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import _halt, _sent, _source
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    SERVER,
    _AnyHolders,
    _events_started_on,
    _gated_defaults,
    _restart,
    _settled,
    _slot,
    _took,
    _World,
)
from test_monitor_start_events import _change

from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.dashboard.mcp_event_sink import signed_event
from kiro_crew.events.api import HEALTH_GONE, HEALTH_OK
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.monitoring.models import MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS, MonitorState

#: Longer than the completion deadline, as a gateway left up on an unreadable key for hours.
LONG = MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS + 600.0
SHORT = 300.0


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the persisted signing key reads now; flip ``key[0]`` to change it."""
    readable = [False]

    def secret() -> bytes:
        if not readable[0]:
            raise OSError("the key file cannot be read")
        return b"k" * 32

    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", secret)
    return readable


class _Signed(_World):
    """:class:`_World` signing as the gateway does. A sender's wait ends it: a held wake is
    tried again when the test says, not in a loop."""

    def start(self) -> Any:
        async def told(row: dict[str, Any], monitor: MonitorState) -> None:
            self.stopped.append(monitor)

        return _source(
            self.tmp_path,
            self.inbox,
            _AnyHolders({SERVER: self.holder}),
            wall=self.wall,
            sleep=_halt,
            on_watch_stop=told,
            fetch_reading=self.forge,
            turn_running=mcp_watch_turns.holds,
            on_watch_ended=mcp_watch_turns.watch_ended,
            build_event=signed_event,
        )

    def wakes(self) -> list[dict[str, Any]]:
        return [e for e in self.inbox.events if "watch" in (e["data"].get("payload") or {})]

    async def restart(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        mcp_watch_turns.unbind(self.source)
        await self.source.close()
        _restart(monkeypatch, name)
        self.source = self.start()
        await self.bind()
        await self.source.start()
        await _sent(self.source)

    async def next_page(self, row_id: str, kind: str) -> None:
        """The holder's next page, read only when the source lets it poll."""
        assert await self.source.may_poll(row_id, fresh=True)
        self.wall[0] += 120
        events = _change() if kind == "gated" else []
        await self.source.on_page(row_id, events, f"c{self.wall[0]}", False)
        await _sent(self.source)


async def _held(world: _Signed, kind: str, **loop: Any) -> tuple[str, str]:
    await world.bind()
    row_id = await (world.arm_typed() if kind == "typed" else world.arm_gated(**loop))
    occurrence = await world.wake(kind, row_id)
    assert world.wakes() == [] and world.source._events.outbox_size(row_id) == 1
    return row_id, occurrence


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["typed", "gated"])
@pytest.mark.parametrize("hold", [SHORT, LONG], ids=["short", "past-deadline"])
async def test_a_held_wake_sent_after_a_restart_runs_and_the_watch_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: list[bool], kind: str, hold: float
) -> None:
    world = _Signed(tmp_path)
    row_id, occurrence = await _held(world, kind)
    world.wall[0] += hold
    assert not await world.source.may_poll(row_id, fresh=True), "no page while it is owed"
    key[0] = True
    await world.restart(monkeypatch, "second")
    [wake] = world.wakes()
    assert "mac" in wake["data"] and wake["id"] == f"evt_{row_id}_{occurrence}"
    # The holder reads again once the outbox drained: that page keeps the wake.
    await world.next_page(row_id, kind)
    assert world.stopped == [] and world.row(row_id)["health"] == HEALTH_OK
    assert world.source.wake_live(row_id, occurrence) is True
    slot = _slot(generation=3)
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    mcp_watch_turns.retired(slot)
    await _settled()
    await mcp_watch_turns.flush(wait=True)
    assert FLIGHT not in world.row(row_id)["state"], "its turn's start and end reached the row"
    if kind == "typed":
        assert world.watch(row_id).agent_turns == 1
    else:
        assert world.loop(row_id).cycle_count == 1
    assert world.row(row_id)["health"] == HEALTH_OK and world.stopped == []


@pytest.mark.asyncio
async def test_a_gated_watch_whose_runtime_budget_ran_out_while_held_stops_unsent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: list[bool]
) -> None:
    from test_events_watch_arming_limits import _clocks

    world = _Signed(tmp_path)
    clock, awake = _clocks(monkeypatch, world.wall[0])
    row_id, occurrence = await _held(world, "gated", max_runtime_secs=3600)
    world.wall[0] += LONG
    clock.advance(LONG)
    awake[0] += LONG  # Awake the whole hold: the budget is spent.
    key[0] = True
    await world.restart(monkeypatch, "second")
    # Stopped before the wake is sent, so no turn can take it, as the loop's next tick
    # stops it before a retried fire.
    assert world.wakes() == [] and world.source._events.outbox_size(row_id) == 0
    assert world.row(row_id)["health"] == HEALTH_GONE and len(world.stopped) == 1
    assert world.source.wake_live(row_id, occurrence) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["typed", "gated"])
async def test_a_watch_the_person_cancelled_while_held_sends_nothing_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: list[bool], kind: str
) -> None:
    from test_events_watch_turn_limits import ADDRESS, SESSION

    world = _Signed(tmp_path)
    row_id, _ = await _held(world, kind)
    assert await world.source.cancel(SESSION, ADDRESS, row_id)
    key[0] = True
    await world.restart(monkeypatch, "second")
    assert world.wakes() == []

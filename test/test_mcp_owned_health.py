"""The owner is told once when a server the gateway owns keeps failing
(``dashboard.mcp_owned_health``, deaths counted by the daemon in ``owned_targets``)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import mcp_owned_health
from kiro_crew.dashboard.mcp_owned_health import FAILURES, WINDOW_SECS, OwnedServerHealth
from kiro_crew.mcp_gateway import owned_targets

WATCH = "kirocrew-watch"


class _Bus:
    def __init__(self) -> None:
        self.pushed: list[Any] = []

    def push(self, payload: Any) -> dict[str, Any]:
        self.pushed.append(payload)
        return {}


def _health() -> tuple[OwnedServerHealth, _Bus, list[float]]:
    bus = _Bus()
    now = [10_000.0]
    health = OwnedServerHealth(lambda: SimpleNamespace(notification_bus=bus), clock=lambda: now[0])
    return health, bus, now


def test_three_deaths_in_ten_minutes_tell_the_owner_once() -> None:
    health, bus, now = _health()
    deaths: list[float] = []
    for _ in range(FAILURES - 1):
        deaths.append(now[0])
        assert health.observe({WATCH: deaths}) == []
        now[0] += 60
    deaths.append(now[0])
    assert health.observe({WATCH: deaths}) == [WATCH]
    (note,) = bus.pushed
    assert note.channel == "system.monitor"
    assert note.key == "mcp-owned-server-failing:" + WATCH
    assert WATCH in note.title
    for _ in range(5):  # more deaths, and the same list read again, tell no one
        now[0] += 60
        deaths.append(now[0])
        assert health.observe({WATCH: deaths}) == []
        assert health.observe({WATCH: deaths}) == []
    assert len(bus.pushed) == 1


def test_deaths_spread_past_the_window_tell_no_one() -> None:
    health, bus, now = _health()
    for _ in range(FAILURES * 2):
        health.observe({WATCH: [now[0]]})
        now[0] += WINDOW_SECS / (FAILURES - 1) + 1
    assert bus.pushed == []


def test_a_new_run_after_a_quiet_window_is_told_again() -> None:
    health, bus, now = _health()
    health.observe({WATCH: [now[0] - 120, now[0] - 60, now[0]]})
    now[0] += WINDOW_SECS + 1
    health.observe({})  # a quiet read re-arms the note
    health.observe({WATCH: [now[0] - 2, now[0] - 1, now[0]]})
    assert len(bus.pushed) == 2


def test_no_bell_tells_no_one() -> None:
    health = OwnedServerHealth(lambda: None, clock=lambda: 100.0)
    assert health.observe({WATCH: [98.0, 99.0, 100.0]}) == []


def test_the_daemon_counts_only_an_owned_servers_deaths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(owned_targets.OFFER_ENV, WATCH)
    owned_targets._DEATHS.clear()
    try:
        owned_targets.note_death("slack-mcp", now=1000.0)
        owned_targets.note_death(WATCH, now=1000.0)
        owned_targets.note_death(WATCH, now=1100.0)
        assert owned_targets.recent_deaths(now=1200.0) == {WATCH: [1000.0, 1100.0]}
        assert owned_targets.recent_deaths(now=1000.0 + owned_targets.DEATH_WINDOW_SECS + 50) == {
            WATCH: [1100.0]
        }
        assert owned_targets.recent_deaths(now=99_999.0) == {}
    finally:
        owned_targets._DEATHS.clear()


def test_a_name_the_daemon_does_not_offer_is_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(owned_targets.OFFER_ENV, raising=False)
    owned_targets._DEATHS.clear()
    owned_targets.note_death(WATCH, now=1.0, pid=1)
    assert owned_targets.recent_deaths(now=2.0) == {}


def test_one_death_named_twice_counts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(owned_targets.OFFER_ENV, WATCH)
    owned_targets._DEATHS.clear()
    owned_targets._LAST_PID.clear()
    try:
        owned_targets.note_death(WATCH, now=1.0, pid=11)
        owned_targets.note_death(WATCH, now=2.0, pid=11)
        owned_targets.note_death(WATCH, now=3.0, pid=12)
        assert list(owned_targets._DEATHS[WATCH]) == [1.0, 3.0]
    finally:
        owned_targets._DEATHS.clear()
        owned_targets._LAST_PID.clear()


@pytest.mark.asyncio
async def test_the_watch_reads_the_daemon_only_while_an_owned_server_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[Path] = []

    async def read(path: Path) -> dict[str, list[float]]:
        reads.append(path)
        return {WATCH: [1.0, 2.0, 3.0], "other": [1.0]}

    monkeypatch.setattr(mcp_owned_health, "read_owned_deaths", read)
    seen: list[Any] = []
    health = SimpleNamespace(observe=lambda deaths: seen.append(deaths))

    class _Registry(dict):  # type: ignore[type-arg]
        """Counts the watch's looks at the holders, so a test can wait for one."""

        looks = 0

        def __iter__(self) -> Any:
            _Registry.looks += 1
            return super().__iter__()

    holders = SimpleNamespace(_holders=_Registry({("dash:s1", "eventsfake"): object()}))
    task = asyncio.ensure_future(
        mcp_owned_health.watch_owned_servers(
            health,  # type: ignore[arg-type]
            lambda: Path("gw.sock"),
            holders,
            frozenset({WATCH}),
            poll_secs=0.01,
        )
    )
    from kiro_crew.testing.wait import async_wait_until

    # Two looks with no holder of an owned server: neither read the daemon.
    await async_wait_until(lambda: _Registry.looks >= 2)
    assert reads == []
    holders._holders[("dash:s1", WATCH)] = object()
    await async_wait_until(lambda: bool(seen))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert seen[0] == {WATCH: [1.0, 2.0, 3.0]}

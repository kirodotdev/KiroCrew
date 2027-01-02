"""A pull request watch's wake while this process cannot read the signing key.

The wake is built by the gateway's own signer (``mcp_event_sink.signed_event``) and sent by
a real ``McpSource`` on a real ``events.db``, the doubles of ``test_events_pr_watch``. While
the key cannot be read the wake is not sent and stays owed in the row's outbox, as a Bot's
is; once the key reads it goes once, signed, so the chat can drop a stopped watch's wake
and tell the row its turn. Every other row sends as before, and none waits on a held one.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import LISTED as EVENT_LISTED
from test_events_mcp_source import _halt, _Holder, _Holders, _sent, _source
from test_events_pr_watch import SERVER, SESSION, _event, _monitor, _wake, _World
from test_kirocrew_watch_observation import facts

from kiro_crew.channel_host import bot_inbox
from kiro_crew.dashboard.mcp_event_sink import signed_event
from kiro_crew.events import mcp_source
from kiro_crew.events.api import HEALTH_DENIED, HEALTH_OK, HEALTH_RETRYING, SOURCE_WATCH
from kiro_crew.monitoring.models import MonitorActionDisposition
from kiro_crew.portable_events.api import Fault

ADDRESS = "inbox:chat"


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
    """:class:`_World` whose source signs as the gateway does, and also holds a plain
    MCP event server (``fake``)."""

    def start(self, *, sleep: Any = _halt) -> mcp_source.McpSource:
        async def told(row: dict[str, Any], monitor: Any) -> None:
            self.stopped.append((row["id"], monitor))

        if not hasattr(self, "plain"):
            self.plain = _Holder(EVENT_LISTED)
        return _source(
            self.tmp_path,
            self.inbox,
            _Holders({SERVER: self.holder, "fake": self.plain}),
            wall=self.wall,
            sleep=sleep,
            on_watch_stop=told,
            build_event=signed_event,
        )

    def owed(self, row_id: str) -> int:
        return self.source._events.outbox_size(row_id)

    async def again(self, row_id: str) -> None:
        """What the sender's next try does, once its wait is over."""
        self.source._send_soon(row_id)
        await _sent(self.source)


async def _held_wake(world: _Signed) -> str:
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    return row_id


@pytest.mark.asyncio
async def test_a_held_wake_is_sent_once_signed_and_its_turn_reaches_the_row(
    tmp_path: Path, key: list[bool]
) -> None:
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    assert world.wakes() == [] and world.owed(row_id) == 1, "nothing sent, still owed"
    await world.again(row_id)
    assert world.wakes() == [] and world.owed(row_id) == 1
    held = world.row(row_id)
    assert held["health"] == HEALTH_RETRYING and "signing key" in held["reason"]
    key[0] = True
    await world.again(row_id)
    [wake] = world.wakes()
    assert "mac" in wake["data"] and world.owed(row_id) == 0
    assert (world.row(row_id)["health"], world.row(row_id)["reason"]) == (HEALTH_OK, "")
    await world.source.watch_turn(*_wake(wake), billed=(10, 10))
    await world.source.watch_turn(*_wake(wake), ended=(MonitorActionDisposition.SUCCESS, 30, 20))
    monitor = world.watch(row_id)
    assert monitor.agent_turns == 1 and not monitor.wake_in_flight
    assert (monitor.input_tokens, monitor.output_tokens) == (20, 10)


@pytest.mark.asyncio
async def test_a_watch_cancelled_while_its_wake_is_held_never_sends_it(
    tmp_path: Path, key: list[bool]
) -> None:
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    assert await world.source.cancel(SESSION, ADDRESS, row_id)
    key[0] = True
    await world.again(row_id)
    assert world.wakes() == []


@pytest.mark.asyncio
async def test_a_restart_while_held_sends_the_wake_once(tmp_path: Path, key: list[bool]) -> None:
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    await world.source.close()
    world.source = world.start()
    await world.source.start()
    await _sent(world.source)
    assert world.wakes() == [] and world.owed(row_id) == 1, "kept across the restart"
    key[0] = True
    await world.source.close()
    world.source = world.start()
    await world.source.start()
    await _sent(world.source)
    [wake] = world.wakes()
    assert "mac" in wake["data"] and world.owed(row_id) == 0
    await world.source.close()
    world.source = world.start()
    await world.source.start()
    await _sent(world.source)
    assert len(world.wakes()) == 1
    await world.source.close()


@pytest.mark.asyncio
async def test_a_held_wake_is_retried_at_the_resume_wait_and_spends_nothing(
    tmp_path: Path, key: list[bool]
) -> None:
    waits: list[float] = []

    async def wait(secs: float) -> None:
        waits.append(secs)
        if len(waits) == 3:
            raise asyncio.CancelledError

    world = _Signed(tmp_path)
    await world.source.close()
    world.source = world.start(sleep=wait)
    row_id = await _held_wake(world)
    assert waits == [mcp_source.RESUME_RETRY_SECS] * 3
    row = world.row(row_id)
    assert row["health"] == HEALTH_RETRYING and "signing key" in row["reason"]
    day = mcp_source.utc_day(world.wall[0])
    wake_key = mcp_source._wake_key(row)
    assert world.source._events.wakes([wake_key], day).get(wake_key, 0) == 0
    monitor = world.watch(row_id)
    assert monitor.agent_turns == 0 and monitor.wake_in_flight
    assert world.stopped == []


@pytest.mark.asyncio
async def test_a_held_watch_row_does_not_delay_a_plain_rows_event(
    tmp_path: Path, key: list[bool]
) -> None:
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    held = await world.source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a"}, "Check it."
    )
    plain = str(held["id"])
    await world.source.on_page(
        plain, [{"name": "thing.happened", "eventId": "p1", "data": {}}], "c1", False
    )
    await _sent(world.source)
    [sent] = [e for e in world.inbox.events if e["id"].startswith(f"evt_{plain}_")]
    assert "mac" not in sent["data"], "a plain row sends unsigned, as on main"
    assert world.row(plain)["health"] == HEALTH_OK
    assert world.owed(row_id) == 1 and world.wakes() == []


def _row(to: str, kind: str = SOURCE_WATCH) -> dict[str, Any]:
    return {"id": "evs_0123456789ab", "to": to, "source": {"kind": kind, "server": SERVER}}


@pytest.mark.parametrize(
    "payload",
    [
        {"server": SERVER, "event": "pull_request.changed", "notice": "gone"},
        {"server": "fake", "event": "thing.happened", "eventId": "e1"},
        # Another row's id in the payload is not this row's wake.
        {"server": SERVER, "event": "pull_request.changed", "watch": "evs_ffffffffffff"},
    ],
    ids=["watch-notice", "plain-event", "other-row"],
)
def test_every_other_event_is_built_unsigned_as_on_main(key: list[bool], payload: dict) -> None:
    event = signed_event(_row(ADDRESS), "o1", "text", payload, 1.0)
    assert "mac" not in event["data"] and event["data"]["payload"] == payload


@pytest.mark.parametrize("watch", [False, True])
def test_a_bots_address_is_held_as_on_main(key: list[bool], watch: bool) -> None:
    payload: dict[str, Any] = {"server": SERVER, "event": "thing.happened", "eventId": "e1"}
    if watch:
        payload = {"server": SERVER, "event": "pull_request.changed", "watch": _row("")["id"]}
    with pytest.raises(Fault) as fault:
        signed_event(_row(f"{bot_inbox.PREFIX}momo"), "o1", "text", payload, 1.0)
    assert fault.value.code == "unavailable"


@pytest.mark.asyncio
async def test_a_watch_that_ended_while_held_drops_its_wake_and_sends_its_notice(
    tmp_path: Path, key: list[bool]
) -> None:
    """The key stays unreadable and the policy stops the row (``_resume_verdict`` after a
    restart, ``_may``): the wake can never run, so it goes, uncounted, and the stop notice
    queued behind it is sent."""
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    async with world.source._lock(row_id):
        await world.source._stop(world.row(row_id), HEALTH_DENIED, "denied")
    await world.again(row_id)
    assert world.wakes() == [] and world.owed(row_id) == 0
    notices = [e for e in world.inbox.events if "notice" in (e["data"].get("payload") or {})]
    assert len(notices) == 1 and world.row(row_id)["health"] == HEALTH_DENIED
    row = world.row(row_id)
    day = mcp_source.utc_day(world.wall[0])
    wake_key = mcp_source._wake_key(row)
    assert world.source._events.wakes([wake_key], day).get(wake_key, 0) == 0


@pytest.mark.asyncio
async def test_the_key_reason_comes_back_after_a_holders_trouble(
    tmp_path: Path, key: list[bool]
) -> None:
    world = _Signed(tmp_path)
    row_id = await _held_wake(world)
    await world.source.on_trouble([row_id], "the server is away")
    assert world.row(row_id)["reason"] == "the server is away"
    await world.again(row_id)
    row = world.row(row_id)
    assert row["health"] == HEALTH_RETRYING and "signing key" in row["reason"]


@pytest.mark.asyncio
async def test_a_held_wake_is_logged_once_with_no_traceback(
    tmp_path: Path, key: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    waits: list[float] = []

    async def wait(secs: float) -> None:
        waits.append(secs)
        if len(waits) == 5:
            raise asyncio.CancelledError

    world = _Signed(tmp_path)
    await world.source.close()
    world.source = world.start(sleep=wait)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.events.mcp_source"):
        await _held_wake(world)
    mine = [r for r in caplog.records if r.name == "kiro_crew.events.mcp_source"]
    assert [r for r in mine if r.exc_info] == []
    assert sum("signing key cannot be read" in r.getMessage() for r in mine) == 1

"""A config stat that blocks must not freeze the event loop.

``KiroCrewConfig.load()`` stats ``config.json`` and ``config.local.json`` on every
call. On a disk whose scanner holds a just-written file one such stat can take tens
of seconds, and a load on the loop thread then freezes every task until the loop
watchdog ends the gateway. The heartbeat's beat, the instances routes, the crew reads
gate and the pane-relay checks each load the config. These tests hold the first config
stat until a coroutine on the loop releases it, which it can do only while the loop is
free.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from instances_helpers import _FakeReq, _State

import kiro_crew.heartbeat as hb_mod
from kiro_crew.config.loader_locations import config_local_path, config_path
from kiro_crew.dashboard import (
    handlers_instances,
    handlers_instances_crew_reads,
    instance_pane_doc_relay,
    instance_pane_relay_route,
)
from kiro_crew.heartbeat import HeartbeatService
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

#: How long the held stat waits for the loop. Ample for a loop that is free; a stat
#: held on the loop thread itself cannot be released, so it gives up after this.
_HOLD_SECS = 10.0


class _HeldConfigStat:
    """Holds the first stat of a config file until a coroutine on the loop releases it.

    Records, for every stat of a config file, whether it ran on the loop's thread.
    Built inside the test, so the thread it calls the loop's is the one running it.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.on_loop: list[bool] = []
        self.waiting = threading.Event()
        self.released = False
        self._release = threading.Event()
        self._first = threading.Lock()
        targets = {config_path(), config_local_path()}
        loop_thread = threading.get_ident()
        real_stat = Path.stat

        def stat(path: Path, *args, **kwargs):
            if path in targets:
                self.on_loop.append(threading.get_ident() == loop_thread)
                if self._first.acquire(blocking=False):
                    self.waiting.set()
                    self.released = self._release.wait(_HOLD_SECS)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)

    async def release_once_held(self) -> None:
        await async_wait_until(self.waiting.is_set, describe=lambda: "a held config stat")
        self._release.set()

    def assert_off_loop(self) -> None:
        assert self.on_loop, "nothing stat'ed a config file"
        assert not any(self.on_loop), f"config stats on the loop thread: {self.on_loop}"
        assert self.released, "the loop did not release the held stat"


async def test_a_held_config_stat_leaves_the_loop_free_through_a_beat(tmp_path, monkeypatch):
    """The prune tick's config read and the idle sweep's write switch both load the config."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    consolidator = HistoryConsolidator(
        log=log, memory=MagicMock(), migrated=True, history_idle_secs=60
    )
    consolidator._activity_seeded = True  # no restart seed
    svc = HeartbeatService(memory=MagicMock(), on_task=None, consolidator=consolidator)
    svc._processing = True  # no HEARTBEAT.md pass
    svc._memory_backup_started = True
    svc._tick = hb_mod._PRUNE_OFFSET  # the daily prune tick
    monkeypatch.setattr(hb_mod, "sel", lambda: MagicMock())
    held = _HeldConfigStat(monkeypatch)

    await asyncio.gather(svc._beat(), held.release_once_held())

    held.assert_off_loop()


async def test_a_held_config_stat_leaves_the_loop_free_through_the_instances_list(monkeypatch):
    """The owner gate and the list route both load the config; the answer is unchanged."""
    registry = MagicMock()
    registry.list.return_value = []

    def request() -> _FakeReq:
        return _FakeReq(_State(registry))

    expected = await handlers_instances.api_instances_list(request())
    held = _HeldConfigStat(monkeypatch)

    resp, _ = await asyncio.gather(
        handlers_instances.api_instances_list(request()), held.release_once_held()
    )

    held.assert_off_loop()
    assert (resp.status, json.loads(resp.body)) == (expected.status, json.loads(expected.body))


async def test_a_held_config_stat_leaves_the_loop_free_through_the_crew_reads_gate(monkeypatch):
    """The gate reads ``instances.crew_reads_enabled`` first; the answer is unchanged."""

    def request() -> _FakeReq:
        return _FakeReq(_State(MagicMock()))

    gate = handlers_instances_crew_reads._authorize_crew_read
    expected = await gate(request(), "search")
    held = _HeldConfigStat(monkeypatch)

    resp, _ = await asyncio.gather(gate(request(), "search"), held.release_once_held())

    held.assert_off_loop()
    assert (resp.status, json.loads(resp.body)) == (expected.status, json.loads(expected.body))


async def test_a_held_config_stat_leaves_the_loop_free_through_the_pane_relay_checks(monkeypatch):
    """The relay and document routes and their watchdog checks read ``instances.pane_relay``."""

    def request() -> _FakeReq:
        return _FakeReq(_State(MagicMock()), match={"tail": "cap/"})

    held = _HeldConfigStat(monkeypatch)

    relay, doc, capability, doc_capability, _ = await asyncio.gather(
        instance_pane_relay_route.api_instance_pane_relay(request()),
        instance_pane_doc_relay.api_instance_doc_relay(request()),
        instance_pane_relay_route._valid_capability(request(), "cap"),
        instance_pane_doc_relay._valid_doc(request(), "cap"),
        held.release_once_held(),
    )

    held.assert_off_loop()
    assert (relay.status, doc.status) == (404, 404)
    assert capability == doc_capability == (None, "relay disabled")

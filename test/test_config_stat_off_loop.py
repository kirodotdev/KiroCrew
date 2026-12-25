"""A config stat that blocks must not freeze the event loop.

``KiroCrewConfig.load()`` stats ``config.json`` and ``config.local.json`` on every
call. On a disk whose scanner holds a just-written file one such stat can take tens
of seconds, and a load on the loop thread then freezes every task until the loop
watchdog ends the gateway. The heartbeat's beat, the instances routes, the crew reads
gate, the pane-relay checks and the consolidation pass a turn end or a session end runs
each load the config. These tests hold the first config stat until a coroutine on the
loop releases it, which it can do only while the loop is free.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log
from instances_helpers import _FakeReq, _State

import kiro_crew.heartbeat as hb_mod
from kiro_crew import history_consolidation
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


def _pass_consolidator(base: Path) -> tuple[HistoryConsolidator, list[str], MagicMock]:
    """A consolidator over a threshold of rows a person sent, its prompts and its store."""
    log = _seed_log(base, count=history_consolidation._CONSOLIDATION_THRESHOLD, human=True)
    store = MagicMock()
    store.algorithm_version = "v1"
    store.get_all_semantic.return_value = []
    store.consolidation_rotation_cursor.return_value = None
    store.consolidation_receipt.return_value = None
    consolidator = _make_consolidator(log, vector_store=store, history_idle_secs=60)
    prompts: list[str] = []

    async def call_llm(prompt: str, **_kw) -> dict:
        prompts.append(prompt)
        return {"history_entry": "Tabs.", "lessons": [{"rule": "Always indent with tabs."}]}

    consolidator._call_llm = call_llm  # type: ignore[method-assign]
    return consolidator, prompts, store


async def _end(consolidator: HistoryConsolidator, entry: str) -> None:
    """Run *entry* (a turn end or a session end) and wait for the pass it starts."""
    if entry == "turn end":
        consolidator.maybe_consolidate(KEY)
    else:
        consolidator.consolidate_session(KEY)
    await asyncio.gather(*consolidator._tasks)


@pytest.mark.parametrize("entry", ["turn end", "session end"])
async def test_a_held_config_stat_leaves_the_loop_free_through_a_consolidation_pass(
    tmp_path, monkeypatch, entry
):
    """The pass reads its switches and modes through config loads; the answer is unchanged."""
    monkeypatch.setattr(
        history_consolidation,
        "_fmt_message",
        lambda m, prestripped=False: f"{m['role']}: {m['content']}",
    )
    unheld, expected, expected_store = _pass_consolidator(tmp_path / "unheld")
    consolidator, prompts, store = _pass_consolidator(tmp_path / "held")
    await _end(unheld, entry)
    held = _HeldConfigStat(monkeypatch)

    await asyncio.gather(_end(consolidator, entry), held.release_once_held())

    held.assert_off_loop()
    assert len(expected) == 1 and prompts == expected
    assert [c[0] for c in store.method_calls] == [c[0] for c in expected_store.method_calls]

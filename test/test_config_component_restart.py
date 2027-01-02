"""A setting marked with a part restarts that part alone, never the whole gateway.

A field declared ``_meta(..., component="<name>")`` names the part of Kiro Crew
that restarts to adopt it (:mod:`kiro_crew.config.component_parts`). The schema
serves the part and what restarting it interrupts, the change card says so, and
the gateway registers one restarter per part (:mod:`kiro_crew.part_restarters`).
The first part is the cron pool: a new ``cron.max_workers`` builds a new pool for
the next job while the running and queued ones finish on the old pool. A restart
that has to wait runs on the gateway's ``PartRestarts`` queue, outside the watcher's
per-applier bound, one at a time.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import threading
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.executors as ex
from kiro_crew import part_restarters
from kiro_crew.config import component_restart, live
from kiro_crew.config.component_parts import PARTS
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import (
    SCHEMA_REGISTRY,
    config_entry_to_dict,
    requires_restart,
    restarts_component,
)
from kiro_crew.testing.wait import default_timeout


class _Owner:
    """A weakly referenceable stand-in for the orchestrator a restarter acts on."""


def _component_names() -> set[str]:
    return {e.restarts_component for e in SCHEMA_REGISTRY if e.restarts_component}


def test_every_component_field_has_a_registered_restarter() -> None:
    owner = _Owner()
    subs = part_restarters.register_restarters(owner)
    try:
        by_name = {s.name: s for s in subs}
        assert set(by_name) == {f"component.{n}" for n in _component_names()}
        assert set(part_restarters.RESTARTERS) == _component_names()
        for name in _component_names():
            assert by_name[f"component.{name}"].prefixes == component_restart.component_paths(name)
    finally:
        for sub in subs:
            sub.cancel()


def test_a_component_field_names_a_known_part_and_is_not_restart_marked() -> None:
    assert _component_names(), "no field is marked with a part yet"
    for entry in SCHEMA_REGISTRY:
        if entry.restarts_component is None:
            continue
        assert entry.restarts_component in PARTS, entry.path
        assert not entry.requires_restart, entry.path
        assert not requires_restart(entry.path), entry.path


def test_the_schema_serves_the_part_a_field_restarts() -> None:
    (entry,) = [e for e in SCHEMA_REGISTRY if e.path == "cron.max_workers"]
    row = config_entry_to_dict(entry)
    assert "requiresRestart" not in row
    # The id alone: the dashboard words for it are the catalog's, in every locale.
    assert row["restartsComponent"] == "cron_pool"
    assert not {"restartsPart", "interrupts"} & set(row)
    plain = config_entry_to_dict(
        next(e for e in SCHEMA_REGISTRY if e.path == "cron.sign_in_notice")
    )
    assert "restartsComponent" not in plain


_CATALOG = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"


def test_every_part_has_dashboard_words() -> None:
    """The badge reads ``components.restartRequiredBadge.parts.<part>``; a part with
    no words there would show a blank badge on its settings."""
    parts = json.loads(_CATALOG.read_text(encoding="utf-8"))["components"]["restartRequiredBadge"][
        "parts"
    ]
    assert set(parts) == set(PARTS)
    for name, words in parts.items():
        assert words["label"].strip() and words["interrupts"].strip(), name
        # One name and one sentence per part on every surface: the badge, the
        # card and ``kirocrew config`` print the same words.
        assert words["label"].endswith(PARTS[name].label), name
        assert words["interrupts"] == PARTS[name].interrupts, name
        # The dashboard's one visible sentence; the interrupts above sit behind a tip.
        assert words["consequence"].strip(), name


def test_a_path_resolves_its_part_through_its_ancestors() -> None:
    assert restarts_component("cron.max_workers") == "cron_pool"
    assert restarts_component("cron.sign_in_notice") is None
    assert component_restart.restarts_part("cron.max_workers") == PARTS["cron_pool"]
    assert component_restart.restarts_part("cron.sign_in_notice") is None


@pytest.fixture
def cron_pool(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A clean cron pool global for one test, and every pool it built shut down after."""
    ex.shutdown_maintenance_executor()
    monkeypatch.setattr(ex, "_MAX_CRON_WORKERS", 4)
    built: list[Any] = []
    real = ex.EnqueueOnlyThreadPoolExecutor

    def track(*args: Any, **kwargs: Any) -> Any:
        pool = real(*args, **kwargs)
        built.append(pool)
        return pool

    monkeypatch.setattr(ex, "EnqueueOnlyThreadPoolExecutor", track)
    yield built
    for pool in built:
        pool.shutdown(wait=False, cancel_futures=True)
    ex.shutdown_maintenance_executor()


def _cron_change(size: int) -> ConfigChange:
    old, new = KiroCrewConfig(), KiroCrewConfig()
    new.cron.max_workers = size
    return ConfigChange(old=old, new=new, changed=frozenset({"cron.max_workers"}))


def _restart_cron(change: ConfigChange) -> None:
    """Run the cron pool's restarter as the restart queue does: it is awaited off the loop."""
    resize = part_restarters.RESTARTERS["cron_pool"](_Owner(), change)
    assert inspect.isawaitable(resize), "building a pool starts threads: never on the loop"
    asyncio.run(_finish(resize))


async def _finish(work: Any) -> None:
    await work


def test_cron_pool_restarts_alone_and_open_chats_survive(cron_pool: list[Any]) -> None:
    first = ex.cron_executor()
    maintenance = ex.maintenance_executor()
    subprocesses = ex.subprocess_executor()
    release = threading.Event()
    started = threading.Event()

    def running_job() -> str:
        started.set()
        assert release.wait(default_timeout())
        return "finished on the old pool"

    running = first.submit(running_job)
    assert started.wait(default_timeout())

    _restart_cron(_cron_change(2))

    second = ex.cron_executor()
    assert second is not first
    assert second._max_workers == 2
    assert second.submit(lambda: "on the new pool").result(default_timeout()) == "on the new pool"
    release.set()
    assert running.result(default_timeout()) == "finished on the old pool"
    # The pools a chat's turn runs on are untouched.
    assert ex.maintenance_executor() is maintenance
    assert ex.subprocess_executor() is subprocesses


def test_cron_pool_restart_failure_reports_and_keeps_the_old_one_running(
    cron_pool: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ex.cron_executor()

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(ex, "EnqueueOnlyThreadPoolExecutor", refuse)
    with pytest.raises(RuntimeError):
        _restart_cron(_cron_change(2))
    assert ex.cron_executor() is first
    assert ex._MAX_CRON_WORKERS == 4
    assert first.submit(lambda: "still runs").result(default_timeout()) == "still runs"


def test_a_job_submitted_while_the_pool_is_resized_runs_on_the_new_one(
    cron_pool: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resize lands between a job reading the pool and submitting to it."""
    real = ex.cron_executor
    reads: list[Any] = []

    def read_then_resize() -> Any:
        pool = real()
        if not reads:
            ex.size_cron_pool_for_gateway(2)
        reads.append(pool)
        return pool

    monkeypatch.setattr(ex, "cron_executor", read_then_resize)

    async def run() -> str:
        return await ex.run_in_cron_pool(lambda: "ran", timeout=default_timeout())

    assert asyncio.run(run()) == "ran"
    assert len(reads) == 2 and reads[0] is not reads[1]
    assert reads[1]._max_workers == 2


def test_an_unchanged_size_keeps_the_running_pool(cron_pool: list[Any]) -> None:
    first = ex.cron_executor()
    _restart_cron(_cron_change(4))
    assert ex.cron_executor() is first


def test_a_degraded_cron_section_is_retried_instead_of_applied(cron_pool: list[Any]) -> None:
    first = ex.cron_executor()
    change = _cron_change(2)
    degraded = KiroCrewConfig(_degraded_sections=frozenset({"cron"}))
    with pytest.raises(ConfigDeferred):
        part_restarters.RESTARTERS["cron_pool"](
            _Owner(), ConfigChange(old=change.old, new=degraded, changed=change.changed)
        )
    assert ex.cron_executor() is first


_CRON_SNAPSHOT = {
    "store": "kirocrew",
    "key": "cron.max_workers",
    "value": 4,
    "label": "Cron worker pool size",
}
_CRON_PARAMS = {"path": "cron.max_workers", "value": 8}


def _cron_card(tmp_path: Path, changes: list[dict] | None = None) -> tuple[Any, dict]:
    """A cron.max_workers card in a fresh store; *changes* replaces the rows it stored."""
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.change_cards import CardStore

    store = CardStore(tmp_path / "cards.json")
    asyncio.run(store.warm())
    preview = catalog.build_preview("setting.change", _CRON_PARAMS, _CRON_SNAPSHOT, {})
    if changes is not None:
        preview = {**preview, "changes": changes}
    rec = store.propose(
        slot_key="chat-1",
        session_key="dashboard:chat-1",
        kind="setting.change",
        params=_CRON_PARAMS,
        reason="more crons at once",
        preview=preview,
        before=dict(_CRON_SNAPSHOT),
        context={},
    )
    return store, rec


_CRON_PART_ROWS = [
    {
        "field": "restarts_part",
        "part": "cron_pool",
        "label": "Restarts",
        "after": PARTS["cron_pool"].label,
    },
    {
        "field": "restart_interrupts",
        "part": "cron_pool",
        "label": "Interrupts",
        "after": PARTS["cron_pool"].interrupts,
    },
]


def test_a_setting_change_card_names_the_part_and_what_it_interrupts(tmp_path: Path) -> None:
    store, rec = _cron_card(tmp_path)
    value_row = {"label": "Cron worker pool size", "before": 4, "after": 8}
    # Stored: the value row alone. Read: the part rows this build words, after it.
    assert rec["changes"] == [value_row]
    assert store.public(rec)["changes"] == [value_row, *_CRON_PART_ROWS]


def test_a_card_stored_with_only_its_value_row_survives_a_build_that_names_its_part(
    tmp_path: Path,
) -> None:
    """A card a build that named no part stored on a key that now restarts one keeps
    its history and Undo: the rows the card is read with are not compared."""
    from kiro_crew.dashboard.change_cards_records import rebuild_record

    _store, rec = _cron_card(
        tmp_path, [{"label": "Cron worker pool size", "before": 4, "after": 8}]
    )
    assert rebuild_record(copy.deepcopy(rec)) is not None


def test_a_hot_setting_change_card_names_no_part() -> None:
    from kiro_crew.change_card_catalog_plans import STORE_KIROCREW, build_preview

    snapshot = {"store": STORE_KIROCREW, "key": "cron.sign_in_notice", "value": True, "label": "N"}
    out = build_preview(
        "setting.change", {"path": "cron.sign_in_notice", "value": False}, snapshot, {}
    )
    assert out["changes"] == [{"label": "N", "before": True, "after": False}]


def test_find_settings_names_the_part_a_setting_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    # Through the facade: its mirror reaches every member that binds these names.
    from kiro_crew.dashboard import change_cards as cards

    entry = {"id": "cron.pool-size", "label": "Cron pool size", "tab": "cron"}
    monkeypatch.setattr(cards, "settings_registry", lambda: (entry,))
    monkeypatch.setattr(
        cards, "resolve_setting", lambda p: {"store": "kirocrew", "key": "cron.max_workers"}
    )
    monkeypatch.setattr(cards, "read_setting_value", lambda target: 4)
    (row,) = cards.find_settings("cron pool size")
    assert row["restarts_part"] == PARTS["cron_pool"].label
    assert row["interrupts"] == PARTS["cron_pool"].interrupts
    assert "restart_required" not in row


KAS_ENGINE_FIELDS = (
    "agent.kas_api_key_sign_in",
    "agent.kas_api_key_first",
    "agent.kas_persist_mcp_sign_in",
    "agent.kas_auth",
    "agent.kas_token_path",
    "agent.kas_endpoint",
    "agent.kas_control_plane_endpoint",
    "agent.kas_region",
    "agent.kas_machine_env_drop",
    "agent.native_skill_projection",
)


class _Sessions:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    async def retire_kiro_identity_sessions(self, fingerprint: str = "", **kwargs: Any) -> Any:
        self.calls.append({"fingerprint": fingerprint, **kwargs})
        if self.fail:
            raise RuntimeError("the start-permit barrier timed out")
        return [], True


class _Identity:
    async def current_identity_fingerprint(self, *, allow_cached: bool = True) -> str:
        assert allow_cached is False
        return "fp-live"


def _kas_orch(sessions: _Sessions | None) -> Any:
    orch = _Owner()
    orch.sessions = sessions  # type: ignore[attr-defined]
    orch._boot_kiro_service = _Identity()  # type: ignore[attr-defined]
    return orch


def _kas_change(path: str = "agent.kas_region") -> ConfigChange:
    return ConfigChange(old=KiroCrewConfig(), new=KiroCrewConfig(), changed=frozenset({path}))


def test_the_kas_engine_settings_restart_the_kiro_engines() -> None:
    assert component_restart.component_paths("kas_engines") == KAS_ENGINE_FIELDS
    for path in KAS_ENGINE_FIELDS:
        assert not requires_restart(path), path


@pytest.mark.asyncio
async def test_kas_engines_restarts_alone_and_open_chats_survive() -> None:
    sessions = _Sessions()
    await part_restarters.RESTARTERS["kas_engines"](_kas_orch(sessions), _kas_change())
    # Every chat moves at its own next turn, a running one finishing first; no child
    # is cancelled, and a chat waiting for its next turn does not keep the sweep open.
    assert sessions.calls == [
        {
            "fingerprint": "fp-live",
            "spare_children": True,
            "defer_sessions": True,
            "settle_flagged": True,
        }
    ]


@pytest.mark.asyncio
async def test_kas_engines_restart_failure_reports_and_keeps_the_old_one_running() -> None:
    sessions = _Sessions(fail=True)
    with pytest.raises(RuntimeError):
        await part_restarters.RESTARTERS["kas_engines"](_kas_orch(sessions), _kas_change())
    assert len(sessions.calls) == 1


def test_with_no_engines_up_the_next_one_reads_the_new_settings() -> None:
    assert part_restarters.RESTARTERS["kas_engines"](_kas_orch(None), _kas_change()) is None


@pytest.mark.asyncio
async def test_a_degraded_agent_section_retires_no_engine() -> None:
    sessions = _Sessions()
    degraded = KiroCrewConfig(_degraded_sections=frozenset({"agent"}))
    change = ConfigChange(
        old=KiroCrewConfig(), new=degraded, changed=frozenset({"agent.kas_region"})
    )
    with pytest.raises(ConfigDeferred):
        await part_restarters.RESTARTERS["kas_engines"](_kas_orch(sessions), change)
    assert sessions.calls == []


@pytest.fixture
def watcher() -> Any:
    """A fresh process watcher for one test, dropped after it."""
    live.reset_for_tests()
    yield live.watch()
    live.reset_for_tests()


class _Gateway:
    """An owner whose part restarts are tracked, as the orchestrator's are."""

    def __init__(self) -> None:
        self._background_tasks: set[asyncio.Task[Any]] = set()


async def _settled(owner: _Gateway) -> None:
    """Wait, bounded, for every part restart the owner is tracking."""
    while owner._background_tasks:
        await asyncio.wait_for(
            asyncio.gather(*owner._background_tasks, return_exceptions=True),
            timeout=default_timeout(),
        )
        await asyncio.sleep(0)  # let the discard callbacks run


@pytest.mark.asyncio
async def test_a_restart_that_waits_runs_off_the_watchers_bound(
    watcher: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stop that drains past the applier bound must not be cancelled half way: the
    # applier returns once the restart is queued, so even a zero bound cannot reach it.
    monkeypatch.setattr(live, "APPLIER_TIMEOUT_SECS", 0.0)
    owner = _Gateway()
    release = asyncio.Event()
    steps: list[str] = []

    async def restart_part(orch: Any) -> None:
        steps.append("stopped")
        await release.wait()
        steps.append("started")

    sub = component_restart.register_component(
        "cron_pool", owner, lambda orch, change: restart_part(orch)
    )
    try:
        await watcher._dispatch(_cron_change(2))
        assert id(sub) not in watcher._stale
        (task,) = owner._background_tasks
        assert not task.done()
        release.set()
        await _settled(owner)
        assert steps == ["stopped", "started"]
        assert id(sub) not in watcher._stale
    finally:
        sub.cancel()


@pytest.mark.asyncio
async def test_part_restarts_run_one_at_a_time_in_order() -> None:
    owner = _Gateway()
    queue = component_restart.PartRestarts()
    release = asyncio.Event()
    first_started = asyncio.Event()
    steps: list[str] = []

    async def first() -> None:
        steps.append("first stopped")
        first_started.set()
        await release.wait()
        steps.append("first started")

    async def second() -> None:
        steps.append("second stopped")

    queue.schedule(owner, first(), label="First")
    queue.schedule(owner, second(), label="Second")
    # The second task has had its first step by the time this wakes: the loop runs
    # ready callbacks in order, and both were ready before the first one's signal.
    await asyncio.wait_for(first_started.wait(), timeout=default_timeout())
    assert steps == ["first stopped"]
    release.set()
    await _settled(owner)
    assert steps == ["first stopped", "first started", "second stopped"]


@pytest.mark.asyncio
async def test_a_restart_that_fails_on_the_queue_is_delivered_again(watcher: Any) -> None:
    owner = _Gateway()
    tries: list[int] = []

    async def restart_part() -> None:
        tries.append(len(tries))
        if len(tries) == 1:
            raise RuntimeError("can't start new thread")

    sub = component_restart.register_component(
        "cron_pool", owner, lambda orch, change: restart_part()
    )
    try:
        change = _cron_change(2)
        await watcher._dispatch(change)
        await _settled(owner)
        assert watcher._stale[id(sub)][1] == frozenset({"cron.max_workers"})

        await watcher._retry_stale(change.new)
        await _settled(owner)
        assert tries == [0, 1]
        assert id(sub) not in watcher._stale
    finally:
        sub.cancel()


@pytest.mark.asyncio
async def test_a_cancelled_restart_that_never_started_is_closed_and_spares_the_one_before() -> None:
    owner = _Gateway()
    queue = component_restart.PartRestarts()
    release = asyncio.Event()
    first_started = asyncio.Event()

    async def first() -> str:
        first_started.set()
        await release.wait()
        return "done"

    async def never() -> None:
        raise AssertionError("a cancelled restart must not run")

    before = queue.schedule(owner, first(), label="First")
    waiting = never()
    second = queue.schedule(owner, waiting, label="Second")
    await asyncio.wait_for(first_started.wait(), timeout=default_timeout())
    second.cancel()
    release.set()
    await _settled(owner)
    assert second.cancelled()
    assert inspect.getcoroutinestate(waiting) == inspect.CORO_CLOSED
    assert before.done() and not before.cancelled()


def _broker_change(path: str) -> ConfigChange:
    return ConfigChange(old=KiroCrewConfig(), new=KiroCrewConfig(), changed=frozenset({path}))


class _Broker(_Gateway):
    """A gateway whose broker apply is recorded; one call is one restart and one reset wave."""

    def __init__(self) -> None:
        super().__init__()
        self.applies: list[bool] = []
        self.inside = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def _apply_mcp_stub(self, *, restart: bool) -> dict:
        self.applies.append(restart)
        self.inside.set()
        await self.release.wait()
        return {"applied": True}


async def _blocked(queue: component_restart.PartRestarts, owner: _Gateway) -> asyncio.Event:
    """Hold *queue* behind other work until the returned event is set."""
    release = asyncio.Event()

    async def blocker() -> None:
        await release.wait()

    queue.schedule(owner, blocker(), label="Blocker")
    return release


@pytest.mark.asyncio
async def test_three_saves_while_the_broker_restart_waits_run_one_restart(watcher: Any) -> None:
    owner = _Broker()
    queue = component_restart.PartRestarts()
    release = await _blocked(queue, owner)
    sub = component_restart.register_component(
        "mcp_broker", owner, part_restarters.RESTARTERS["mcp_broker"], queue=queue
    )
    try:
        await watcher._dispatch(_broker_change("mcp_gateway.idle_timeout_secs"))
        await watcher._dispatch(_broker_change("mcp_gateway.stub_servers"))
        await watcher._dispatch(_broker_change("mcp_gateway.stub_overrides"))
        release.set()
        await _settled(owner)
        # One stop-then-start for all three, and it restarts: the first save named a
        # setting the daemon reads at its start, which the later routed ones keep.
        assert owner.applies == [True]
    finally:
        sub.cancel()


@pytest.mark.asyncio
async def test_a_save_during_a_started_broker_restart_restarts_it_once_more(
    watcher: Any,
) -> None:
    owner = _Broker()
    owner.release.clear()
    queue = component_restart.PartRestarts()
    sub = component_restart.register_component(
        "mcp_broker", owner, part_restarters.RESTARTERS["mcp_broker"], queue=queue
    )
    try:
        await watcher._dispatch(_broker_change("mcp_gateway.idle_timeout_secs"))
        await asyncio.wait_for(owner.inside.wait(), timeout=default_timeout())
        await watcher._dispatch(_broker_change("mcp_gateway.max_backends"))
        owner.release.set()
        await _settled(owner)
        assert owner.applies == [True, True]
    finally:
        sub.cancel()


@pytest.mark.asyncio
async def test_a_later_save_that_leaves_nothing_to_restart_drops_the_waiting_one(
    watcher: Any,
) -> None:
    owner = _Gateway()
    queue = component_restart.PartRestarts()
    release = await _blocked(queue, owner)
    ran: list[int] = []

    def restart(orch: Any, change: ConfigChange) -> Any:
        if change.old.cron.max_workers == change.new.cron.max_workers:
            return None

        async def work() -> None:
            ran.append(change.new.cron.max_workers)

        return work()

    sub = component_restart.register_component("cron_pool", owner, restart, queue=queue)
    try:
        to_eight = _cron_change(8)
        await watcher._dispatch(to_eight)
        back = ConfigChange(
            old=to_eight.new, new=KiroCrewConfig(), changed=frozenset({"cron.max_workers"})
        )
        await watcher._dispatch(back)
        release.set()
        await _settled(owner)
        assert ran == []
    finally:
        sub.cancel()


@pytest.mark.parametrize(
    "path",
    [
        "mcp_gateway.stub_servers",
        "mcp_gateway.poolable_servers",
        "mcp_gateway.stub_overrides",
        "mcp_gateway.cwd_use",
        "mcp_gateway.cwd_use_launch",
    ],
)
def test_a_setting_routed_in_place_shows_no_restart_on_any_surface(path: str) -> None:
    """MCP Management applies these itself; no surface may say the save restarts a part."""
    assert component_restart.restarts_part(path) is None
    assert component_restart.part_restart_rows(path) == []
    (entry,) = [e for e in SCHEMA_REGISTRY if e.path == path]
    assert "restartsComponent" not in config_entry_to_dict(entry)
    assert "requiresRestart" not in config_entry_to_dict(entry)
    # The applier still runs for it, as the Share press's own apply.
    assert path in component_restart.component_paths("mcp_broker")


@pytest.mark.parametrize(
    "path",
    [
        "mcp_gateway.stub_servers",
        "mcp_gateway.poolable_servers",
        "mcp_gateway.stub_overrides",
        "mcp_gateway.cwd_use",
        "mcp_gateway.cwd_use_launch",
    ],
)
@pytest.mark.asyncio
async def test_a_setting_routed_in_place_is_applied_without_a_restart(path: str) -> None:
    owner = _Broker()
    work = part_restarters.RESTARTERS["mcp_broker"](owner, _broker_change(path))
    assert work is not None
    await asyncio.wait_for(work, timeout=default_timeout())
    assert owner.applies == [False]

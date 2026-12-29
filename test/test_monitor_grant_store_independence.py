"""A watch touches the owner-credential grant store only when it needs a recorded grant.

A cadence-only edit leaves the grant naming the same target, and a GitHub or GitLab
watch probes with the owner's credentials on every surface, so neither depends on
the store being readable or writable.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import autonudge_authz
from kiro_crew import autonudge_provider_trust as trust
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.monitoring.models import MonitorBudgets, MonitorCreationSurface, MonitorState


@pytest.fixture(autouse=True)
def _home(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _floor_monkeypatch.setattr(trust, "data_home", lambda: tmp_path)
    _floor_monkeypatch.setattr(
        autonudge_authz,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **_kwargs: None),
    )


@pytest.fixture
def svc(tmp_path: Path):
    service = AutoNudgeService(tmp_path / "store")
    try:
        yield service
    finally:
        service.stop()


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        _slots={"chat-1": SimpleNamespace(mode="chat", memory_mode="persistent")},
        sessions=None,
        channel_transports={},
    )


def _fail(*_args: Any) -> None:
    raise OSError("vault not writable")


async def _granted_watch(svc: AutoNudgeService) -> Any:
    loop = await svc.add_monitor(
        slot_key="chat-1",
        kind="bitbucket_pull_request",
        target="bitbucket.org/acme/widgets#10",
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(max_runtime_secs=600),
        creation_surface=MonitorCreationSurface.DASHBOARD,
    )
    trust.record_monitor_owner_credentials(
        loop.id, loop.slot_key, loop.monitor.kind, loop.monitor.target
    )
    return loop


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", [True, False], ids=["owner_turn", "other_turn"])
async def test_a_cadence_only_edit_never_writes_the_grant_store(
    monkeypatch: pytest.MonkeyPatch, svc: AutoNudgeService, grant: bool
) -> None:
    loop = await _granted_watch(svc)
    monkeypatch.setattr(trust, "record_monitor_owner_credentials", _fail)
    monkeypatch.setattr(trust, "forget_monitor_owner_credentials", _fail)

    updated, error, status = await autonudge_authz.authorize_and_update_monitor(
        svc=svc,
        state=_state(),
        loop_id=loop.id,
        session_key=loop.slot_key,
        patch={"cadence_secs": 120},
        source="dashboard",
        grant_owner_provider_credentials=grant,
    )

    assert (error, status) == (None, 200)
    assert updated is not None and updated.monitor.cadence_secs == 120
    assert trust.is_monitor_owner_credentials_recorded(
        loop.id, loop.slot_key, "bitbucket_pull_request", "bitbucket.org/acme/widgets#10"
    ), "the grant still names the unchanged target"


@pytest.mark.asyncio
async def test_a_target_edit_still_rebinds_through_the_grant_store(
    monkeypatch: pytest.MonkeyPatch, svc: AutoNudgeService
) -> None:
    loop = await _granted_watch(svc)
    monkeypatch.setattr(trust, "record_monitor_owner_credentials", _fail)

    updated, _error, status = await autonudge_authz.authorize_and_update_monitor(
        svc=svc,
        state=_state(),
        loop_id=loop.id,
        session_key=loop.slot_key,
        patch={"target": "bitbucket.org/acme/widgets#11", "cadence_secs": 120},
        source="dashboard",
        grant_owner_provider_credentials=True,
    )

    assert updated is None and status == 503, "a failed rebind still rolls the edit back"
    assert svc.get_by_id(loop.id).monitor.cadence_secs == 60


class _Service:
    def get_by_id(self, _loop_id: str) -> None:
        return None

    def commit_monitor_replacement(self, _loop_id: str) -> None:
        return None

    async def rollback_monitor_replacement(self, _loop_id: str) -> bool:
        return True

    async def add_monitor(self, **kwargs: Any) -> Any:
        state = MonitorState(
            kind=kwargs["kind"],
            target=kwargs["target"],
            objective=kwargs["objective"],
            created_ts=1_000.0,
            budgets=kwargs["budgets"],
            cadence_secs=kwargs["cadence_secs"],
            creation_surface=kwargs["creation_surface"],
        )
        return SimpleNamespace(
            id=kwargs.get("loop_id") or "watch1", slot_key=kwargs["slot_key"], monitor=state
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "target", "armed"),
    [
        ("github_pull_request", "github.com/acme/widgets#10", True),
        ("gitlab_merge_request", "gitlab.com/acme/widgets!10", True),
        ("bitbucket_pull_request", "bitbucket.org/acme/widgets#10", False),
    ],
)
async def test_an_unreadable_grant_record_blocks_only_watches_that_need_one(
    kind: str, target: str, armed: bool
) -> None:
    path = trust.monitor_owner_credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    monitor = MonitorState(
        kind=kind,
        target=target,
        objective="review_ready",
        created_ts=1_000.0,
        budgets=MonitorBudgets(max_runtime_secs=600),
        cadence_secs=60,
    )

    loop, error, status = await autonudge_authz.authorize_and_add_nudge(
        svc=_Service(),
        state=_state(),
        slot_key="chat-1",
        message="watch",
        monitor=monitor,
        source="dashboard",
        creation_surface=MonitorCreationSurface.DASHBOARD,
        grant_owner_provider_credentials=True,
    )

    if armed:
        assert (error, status) == (None, 200) and loop is not None
        assert path.read_text(encoding="utf-8") == "{not-json", "the store was not touched"
    else:
        assert loop is None and status == 503


class _HeldService(_Service):
    """A service whose write waits until the test lets it finish."""

    def __init__(self) -> None:
        import asyncio

        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.committed: list[str] = []
        self.rolled_back: list[str] = []

    def commit_monitor_replacement(self, loop_id: str) -> None:
        self.committed.append(loop_id)

    async def rollback_monitor_replacement(self, loop_id: str) -> bool:
        self.rolled_back.append(loop_id)
        return True

    async def add_monitor(self, **kwargs: Any) -> Any:
        self.entered.set()
        await self.release.wait()
        return await super().add_monitor(**kwargs)


async def _stop_inside_the_write(
    svc: _HeldService, *, replace_stopped: bool
) -> tuple[Any, BaseException | None]:
    import asyncio

    from kiro_crew.testing.wait import await_until

    monitor = MonitorState(
        kind="bitbucket_pull_request",
        target="bitbucket.org/acme/widgets#10",
        objective="review_ready",
        created_ts=1_000.0,
        budgets=MonitorBudgets(max_runtime_secs=600),
        cadence_secs=60,
    )
    arm = asyncio.ensure_future(
        autonudge_authz.authorize_and_add_nudge(
            svc=svc,
            state=_state(),
            slot_key="chat-1",
            message="watch",
            monitor=monitor,
            source="dashboard",
            creation_surface=MonitorCreationSurface.DASHBOARD,
            grant_owner_provider_credentials=True,
            replace_stopped=replace_stopped,
        )
    )
    await await_until(svc.entered, what="the monitor write to start")
    arm.cancel()  # the owner presses Stop inside the awaited write
    svc.release.set()
    outcome = (await asyncio.gather(arm, return_exceptions=True))[0]
    # The cancel reaches the caller at once; the write finishes on its own.
    await asyncio.gather(*list(autonudge_authz._DETACHED_ARMS), return_exceptions=True)
    return monitor, outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_stopped", [False, True], ids=["new_watch", "replaces_stopped"])
async def test_a_stop_inside_the_write_still_activates_and_commits_the_grant(
    monkeypatch: pytest.MonkeyPatch, replace_stopped: bool
) -> None:
    import asyncio

    audits: list[dict[str, Any]] = []
    monkeypatch.setattr(
        autonudge_authz,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kwargs: audits.append(kwargs)),
    )
    svc = _HeldService()
    monitor, outcome = await _stop_inside_the_write(svc, replace_stopped=replace_stopped)

    assert isinstance(outcome, asyncio.CancelledError), "the cancel still reaches the caller"
    (loop_id,) = svc.committed
    assert trust.is_monitor_owner_credentials_recorded(
        loop_id, "chat-1", monitor.kind, monitor.target
    ), "the grant the write prepared was activated"
    assert autonudge_authz._DETACHED_ARMS == set()
    success = [a for a in audits if a.get("outcome") == "success"]
    assert [a["metadata"]["loop_id"] for a in success] == [loop_id], "the audit names the watch"


@pytest.mark.asyncio
async def test_shutdown_drains_the_write_until_its_grant_is_activated(
    monkeypatch: pytest.MonkeyPatch, svc: AutoNudgeService
) -> None:
    import asyncio
    import threading

    from kiro_crew.testing.wait import await_until

    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    activate = trust.activate_monitor_owner_credentials

    def _held_activation(monitor_id: str) -> None:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=60), "the test never released the activation"
        activate(monitor_id)

    monkeypatch.setattr(trust, "activate_monitor_owner_credentials", _held_activation)
    monitor = MonitorState(
        kind="bitbucket_pull_request",
        target="bitbucket.org/acme/widgets#10",
        objective="review_ready",
        created_ts=1_000.0,
        budgets=MonitorBudgets(max_runtime_secs=600),
        cadence_secs=60,
    )
    arm = asyncio.ensure_future(
        autonudge_authz.authorize_and_add_nudge(
            svc=svc,
            state=_state(),
            slot_key="chat-1",
            message="watch",
            monitor=monitor,
            source="dashboard",
            creation_surface=MonitorCreationSurface.DASHBOARD,
            grant_owner_provider_credentials=True,
        )
    )
    try:
        await await_until(entered, what="the grant activation to start")
        # The store write has committed; what shutdown drains must still hold the arm.
        assert [f for f in svc._inflight_adds if not f.done()], "shutdown would wait for it"
    finally:
        release.set()
    watch, error, status = await await_until(arm, what="the arm to finish")
    assert (error, status) == (None, 200)
    assert trust.is_monitor_owner_credentials_recorded(
        watch.id, "chat-1", monitor.kind, monitor.target
    )
    assert not [f for f in svc._inflight_adds if not f.done()]


@pytest.mark.asyncio
async def test_a_stop_inside_the_write_still_rolls_back_a_failed_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    monkeypatch.setattr(trust, "activate_monitor_owner_credentials", _fail)
    svc = _HeldService()
    _monitor, outcome = await _stop_inside_the_write(svc, replace_stopped=True)

    assert isinstance(outcome, asyncio.CancelledError)
    assert len(svc.rolled_back) == 1 and svc.committed == [], "the prior watch is restored"


@pytest.mark.asyncio
@pytest.mark.parametrize("activates", [True, False], ids=["activates", "activation_fails"])
async def test_a_stop_inside_a_replacing_write_keeps_one_granted_watch(
    monkeypatch: pytest.MonkeyPatch, svc: AutoNudgeService, activates: bool
) -> None:
    import asyncio

    from kiro_crew.testing.wait import await_until

    prior = await svc.stop_monitor((await _granted_watch(svc)).id)  # the dashboard restart
    assert prior is not None and prior.monitor is not None
    entered, release = asyncio.Event(), asyncio.Event()
    write = svc.add_monitor

    async def _held_write(**kwargs: Any) -> Any:
        entered.set()
        await release.wait()
        return await write(**kwargs)

    monkeypatch.setattr(svc, "add_monitor", _held_write)
    if not activates:
        monkeypatch.setattr(trust, "activate_monitor_owner_credentials", _fail)
    monitor = MonitorState(
        kind=prior.monitor.kind,
        target=prior.monitor.target,
        objective="review_ready",
        created_ts=1_000.0,
        budgets=MonitorBudgets(max_runtime_secs=900),
        cadence_secs=120,
    )
    arm = asyncio.ensure_future(
        autonudge_authz.authorize_and_add_nudge(
            svc=svc,
            state=_state(),
            slot_key=prior.slot_key,
            message="watch",
            monitor=monitor,
            source="dashboard",
            creation_surface=MonitorCreationSurface.DASHBOARD,
            grant_owner_provider_credentials=True,
            expected_existing_monitor_id=prior.id,
            expected_existing_config_generation=prior.monitor.config_generation,
        )
    )
    await await_until(entered, what="the replacing write to start")
    arm.cancel()
    release.set()
    outcome = (await asyncio.gather(arm, return_exceptions=True))[0]
    # The cancel reaches the caller at once; the write finishes on its own.
    await asyncio.gather(*list(autonudge_authz._DETACHED_ARMS), return_exceptions=True)

    assert isinstance(outcome, asyncio.CancelledError)
    live = svc.get_by_slot(prior.slot_key)
    assert live is not None
    assert (live.id == prior.id) is not activates, "activation fails = prior watch restored"
    if activates:
        assert trust.is_monitor_owner_credentials_recorded(
            live.id, live.slot_key, monitor.kind, monitor.target
        ), "the restarted watch holds the grant it carried over"
    else:
        assert live.monitor.cadence_secs == 60, "the stopped watch is back as it was"

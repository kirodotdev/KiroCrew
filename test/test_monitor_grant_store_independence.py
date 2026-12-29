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
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(trust, "data_home", lambda: tmp_path)
    monkeypatch.setattr(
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

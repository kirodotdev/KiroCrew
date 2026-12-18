"""Fair admission's Crew-wide width is not the session start gate's width.

The start gate bounds runtimes starting at once (2 on a laptop). Read as the
number of turns the whole Crew may run, it let two long chats make every third
message wait out the queue expiry and end "Crew capacity (queue expired)".
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from kiro_crew.acp import runtime_start
from kiro_crew.config.loader import config_path
from kiro_crew.config.sections_shared_crew import NO_CREW_LIMIT, SharedCrewConfig
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew.admission import Liveness, OperationKind, ReasonCode
from kiro_crew.shared_crew.contracts import Principal
from kiro_crew.shared_crew.preview import PREVIEW_ENV
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock

OWNER = Principal.system("owner-width-test").id
BOUND = 30.0


@pytest.fixture
def admission_on(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv(PREVIEW_ENV, "1")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    section = {"admission_enabled": True}
    path.write_text(json.dumps({"dashboard": {"shared_crew": section}}), encoding="utf-8")
    # The width a small laptop's session start gate resolves to.
    monkeypatch.setattr(runtime_start, "_resolve_session_start_concurrency", lambda: 2)


def test_auto_crew_width_ignores_the_session_start_gate(admission_on):
    limits = ag._load_limits()
    assert limits.enabled is True
    assert limits.crew_active == NO_CREW_LIMIT
    assert limits.principal_active == 4
    # Subagents follow the Crew width: each budget keeps its fixed 8.
    assert limits.principal_children == 8


@pytest.mark.asyncio
async def test_one_person_runs_up_to_their_own_limit(admission_on, tmp_path: Path):
    clock = ManualClock(start=10_000.0)
    store = WorkStore(TaskStore(tmp_path / "t.db", clock=clock.time).open(), clock=clock.time)
    limits = ag._load_limits()
    svc = ag.AdmissionService(
        store, limits=limits, clock=clock.time, liveness=lambda ref: Liveness.STOPPED
    )
    release = asyncio.Event()

    async def long_turn() -> None:
        await release.wait()

    runs = []
    for i in range(SharedCrewConfig().principal_concurrency):
        admission = await svc.admit(
            budget_key=OWNER,
            session_key=f"chat-{i}",
            operation=OperationKind.CHAT_TURN,
            idempotency_key=f"width-key-{i:04d}",
            digest=str(i),
        )
        assert admission.admitted, (i, admission.decision, admission.reason)
        runs.append(asyncio.ensure_future(admission.run(long_turn())))
    extra = await svc.admit(
        budget_key=OWNER,
        session_key="chat-extra",
        operation=OperationKind.CHAT_TURN,
        idempotency_key="width-key-extra",
        digest="extra",
    )
    # Past their own limit a person waits on that limit, never on a Crew-wide one.
    assert extra.queued and extra.reason is ReasonCode.PRINCIPAL_ACTIVE_LIMIT
    await extra.abandon()
    release.set()
    await asyncio.wait_for(asyncio.gather(*runs), BOUND)

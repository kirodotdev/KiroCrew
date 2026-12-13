"""Block 7: Cardinal vs Crew 0.14 Conductor mode (offline contract tests).

Two independent facts the conductor/worker surface depends on when BYO is the
ACP backend and the user runs Crew's native Conductor mode:

1. Cardinal's second scheduler and Team orchestration are VETOED on a
   conductor-dispatched worker session, while the lead's model/reasoning/
   identity routing is preserved. Crew owns fan-out, the board and acceptance;
   Cardinal only coordinates the single lead turn it is left with.

2. The opt-in Work Ledger reporting correlation path
   (``prepare_crew_work_ledger_prompt`` -> ``work_link_from_crew_ledger``)
   works against a fixture mirroring Crew 0.14's own ``work_ledger`` read API
   (``read_binding`` -> ``(slot, item_id)``, ``read_conductor``,
   ``read_work_item``), and fails closed on a terminal, mismatched or
   concurrently-rebound item rather than misattributing a worker turn.

These are isolated contract tests; they make no claim about a live Provider or
a running Windows Crew gateway.
"""
from types import SimpleNamespace
from threading import RLock, Event

import pytest

from kiro_byo.runtime.agent_runtime import AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph, host_owned_turn_plan
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.host.crew_ledger_bridge import (
    CrewLedgerCorrelationError,
    byo_work_correlation_advertised,
    prepare_crew_work_ledger_prompt,
)


# --- Fact 1: Cardinal is vetoed on a conductor-dispatched worker turn ---------

def _worker_session(agent_id="kirocrew-worker"):
    """A BYO ACP session as a Crew conductor would dispatch its worker."""
    return SimpleNamespace(
        agent=SimpleNamespace(agent_id=agent_id),
        host_options=CrewSessionOptions(crew_managed=True, confirmed=True,
                                        orchestration_role="worker"),
        host_work_link={}, mcp=None, session_id="worker-1", events=[],
        state_lock=RLock(), cancel_event=Event(), steer_event=Event(),
        host_options_pending=False,
    )


def _sample_plan():
    return ExecutionPlan(
        decision=object(), mode="review_then_answer", post_stage=object(),
        rationale=("local routing policy",),
        task_profile=TaskProfile(complexity=0.8, breadth=0.8, parallelizability=0.9,
                                 risk=0.3, tool_intensity=0.7, write_intensity=0.1,
                                 context_demand=0.6, verification_value=0.8,
                                 latency_sensitivity=0.2),
        agents=(
            AgentSpec(role="lead", objective="answer", required=True),
            AgentSpec(role="worker", objective="search", required=False),
            AgentSpec(role="review", objective="verify", required=True),
        ),
        topology="leader-worker-review", max_agents=3, max_parallel=2, max_depth=2,
    )


@pytest.mark.parametrize("agent_id", ["kirocrew-worker", "kirocrew-mate-worker"])
def test_conductor_worker_session_vetoes_cardinal_second_scheduler(agent_id):
    """A dispatched worker turn keeps its lead/model routing, loses BYO fan-out."""
    session = _worker_session(agent_id)
    assert crew_owns_task_graph(session)

    original = _sample_plan()
    # Cardinal.admit_plan is the single entry BYO uses to admit a turn plan.
    plan, host_owned = CardinalSystem.admit_plan(session, original)
    assert host_owned is True
    # Lead's model/reasoning routing (decision + task_profile) is untouched...
    assert plan.decision is original.decision
    assert plan.task_profile is original.task_profile
    # ...but the second board, extra workers and the review stage are removed:
    # Crew owns fan-out, the goal board and acceptance.
    assert [a.role for a in plan.agents] == ["lead"]
    assert plan.post_stage is None
    assert (plan.topology, plan.max_agents, plan.max_parallel, plan.max_depth) == \
        ("single", 1, 1, 1)


def test_worker_identity_projection_drives_the_veto_not_a_prompt_or_name():
    """The veto comes from the projected Crew role, never an inferred one."""
    # orchestration_role='worker' alone (custom agent id) is positive veto evidence.
    custom = _worker_session("some-custom-worker-id")
    assert crew_owns_task_graph(custom)

    # A plain standalone BYO session (no Crew role, no mount, no link) keeps
    # its own multi-agent planning: Cardinal is NOT vetoed there.
    plain = SimpleNamespace(agent=SimpleNamespace(agent_id="default"),
                            host_options=CrewSessionOptions(), host_work_link={},
                            mcp=None, session_id="plain", events=[])
    assert not crew_owns_task_graph(plain)
    plan, host_owned = CardinalSystem.admit_plan(plain, _sample_plan())
    assert host_owned is False
    assert [a.role for a in plan.agents] == ["lead", "worker", "review"]


# --- Fact 2: Work Ledger reporting correlation under the BYO backend ----------

ADVERTISED = {
    "agentCapabilities": {
        "_meta": {"kiro": {"workCorrelation": {
            "version": 1,
            "promptMetadata": "_meta.kiro.byoWorkLink",
            "bindMethod": "_kiro/work/bind",
            "scope": "diagnostic_only",
        }}}
    }
}


class FakeCrewLedger:
    """Mirrors Crew 0.14 kiro_crew.work_ledger_store read API used by the bridge.

    read_binding(worker) -> (slot, item_id) | None
    read_conductor(slot, strict=True) -> ConductorRecord-shaped object
    read_work_item(slot, item_id, strict=True) -> WorkItem-shaped object
    """

    def __init__(self, *, slot="chat-1", item_id="it_ed588e9f", generation="3",
                 worker="chat-18", state="open"):
        self._slot = slot
        self._item_id = item_id
        self._worker = worker
        self._binding = (slot, item_id)
        self._conductor = SimpleNamespace(slot_key=slot, generation=generation, schema=1)
        self._item = SimpleNamespace(item_id=item_id, worker_session_key=worker,
                                     state=state, schema=1)

    def read_binding(self, worker):
        return self._binding if worker == self._worker else None

    def read_conductor(self, slot, *, strict=False):
        return self._conductor if slot == self._slot else None

    def read_work_item(self, slot, item_id, *, strict=False):
        if slot == self._slot and item_id == self._item_id:
            return self._item
        return None


def test_byo_advertises_the_exact_diagnostic_only_work_correlation_contract():
    assert byo_work_correlation_advertised(ADVERTISED)
    # A backend that did not advertise the exact contract is never opted in,
    # even if its model label looks like BYO.
    assert not byo_work_correlation_advertised({"agentCapabilities": {}})
    assert not byo_work_correlation_advertised(
        {"agentCapabilities": {"_meta": {"kiro": {"workCorrelation": {"version": 2}}}}})


def test_dispatched_worker_turn_gets_a_bound_work_link_for_reporting():
    """A conductor-dispatched BYO worker turn carries the ledger correlation
    so its work_report lands on the right item; no other ledger field leaks."""
    ledger = FakeCrewLedger(worker="chat-18")
    out = prepare_crew_work_ledger_prompt(
        {"prompt": [{"type": "text", "text": "do the item"}]},
        backend="kiro-byo", initialize_response=ADVERTISED,
        worker_session_key="chat-18", ledger=ledger, expected_work_item=True,
    )
    link = out["_meta"]["kiro"]["byoWorkLink"]
    assert link["role"] == "worker"
    assert link["taskId"].startswith("crew-work:")
    # Only taskId + role cross the boundary: no title, acceptance, item_id,
    # session key or generation is projected into the model prompt.
    assert set(link) == {"taskId", "role"}


def test_non_byo_backend_and_legacy_crew_are_untouched():
    ledger = FakeCrewLedger()
    # Any other ACP backend: no correlation metadata is added at all.
    other = prepare_crew_work_ledger_prompt(
        {"prompt": []}, backend="claude-code", initialize_response=ADVERTISED,
        worker_session_key="chat-18", ledger=ledger)
    assert other == {"prompt": []}
    # Legacy Crew (extension not advertised) and no expected item: untouched.
    legacy = prepare_crew_work_ledger_prompt(
        {"prompt": []}, backend="kiro-byo", initialize_response={"agentCapabilities": {}},
        worker_session_key="chat-18", ledger=ledger)
    assert legacy == {"prompt": []}


@pytest.mark.parametrize("state", ["accepted", "rejected", "abandoned"])
def test_terminal_work_item_cannot_admit_a_new_worker_turn(state):
    ledger = FakeCrewLedger(worker="chat-18", state=state)
    with pytest.raises(CrewLedgerCorrelationError):
        prepare_crew_work_ledger_prompt(
            {"prompt": []}, backend="kiro-byo", initialize_response=ADVERTISED,
            worker_session_key="chat-18", ledger=ledger, expected_work_item=True)


def test_concurrent_rebinding_during_prepare_fails_closed():
    """If the worker is rebound while the prompt is being prepared, refuse
    rather than attribute the turn to a stale item."""
    class RebindingLedger(FakeCrewLedger):
        def __init__(self):
            super().__init__(worker="chat-18")
            self._reads = 0

        def read_binding(self, worker):
            self._reads += 1
            # Second (verification) read returns a different binding.
            if self._reads >= 2:
                return ("chat-1", "it_00000000")
            return super().read_binding(worker)

    with pytest.raises(CrewLedgerCorrelationError):
        prepare_crew_work_ledger_prompt(
            {"prompt": []}, backend="kiro-byo", initialize_response=ADVERTISED,
            worker_session_key="chat-18", ledger=RebindingLedger(),
            expected_work_item=True)


def test_unbound_worker_turn_explicitly_detaches_stale_attribution():
    """A pooled/reused BYO session with no active binding detaches cleanly
    (empty work link) instead of keeping a previous item's identity."""
    class Unbound(FakeCrewLedger):
        def read_binding(self, worker):
            return None

    out = prepare_crew_work_ledger_prompt(
        {"prompt": []}, backend="kiro-byo", initialize_response=ADVERTISED,
        worker_session_key="chat-18", ledger=Unbound())
    # Explicit detach: the byoWorkLink key is present and empty.
    assert out["_meta"]["kiro"]["byoWorkLink"] == {}

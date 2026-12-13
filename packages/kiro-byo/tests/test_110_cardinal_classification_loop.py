"""Fault injection for the extracted foreground loop and functional ownership."""
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock

import pytest

from kiro_byo.cardinal.module_registry import GROUPS, MODULES, owner_of
from kiro_byo.runtime.agent_loop import AgentLoopMixin
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.runtime.turn_loop_types import _LoopDirective as D, _ProviderLoopState
from kiro_byo.runtime.turn_state import RoundDisposition, RoundOutcome


def test_inventory_is_not_a_loader_and_has_one_owner_for_account_and_loop():
    assert GROUPS == ("Resource", "Runtime", "Decision", "Capability", "Management")
    assert len(MODULES) == len({m.name for m in MODULES}) == 14
    assert owner_of("accounts/reports.py") == owner_of("providers/account_queries.py") == "Account"
    assert owner_of("runtime/agent_loop.py") == "Agent Harness"
    assert owner_of("runtime/agent_team.py") == "Task"
    assert owner_of("cardinal/system.py") == "Core"
    assert owner_of("cardinal_modules/byom/configuration.py") == "BYOM"
    assert owner_of("unknown.py") is None
    assert owner_of("../accounts/service.py") is None
    assert TurnRunnerMixin._run_provider_tool_loop is AgentLoopMixin._run_provider_tool_loop


def setup_loop(*, provider_edges=(), no_tool_edges=(D.FINAL,), tool_edges=(), workers=(), cancelled=False):
    state = _ProviderLoopState(None, None, [], None, "", "", "run", "trace")
    h = AgentLoopMixin()
    session = SimpleNamespace(cancel_event=Event())
    if cancelled:
        session.cancel_event.set()
    h._build_provider_loop_state = Mock(return_value=state)
    h._run_planned_subagents_for_round = Mock(side_effect=iter([*workers, *([False]*20)]))
    h._try_dynamic_lead_handoff = Mock()
    h._prepare_provider_round = Mock(return_value=object())
    steps = []
    outcomes = iter(provider_edges)
    def invoke(*args, **kwargs):
        steps.append(state.step)
        edge = next(outcomes)
        if isinstance(edge, Exception):
            raise edge
        return edge
    h._invoke_provider_loop_round = Mock(side_effect=invoke)
    h._advance_turn_phase = Mock()
    h._handle_no_tool_round = Mock(side_effect=no_tool_edges)
    h._handle_tool_round = Mock(side_effect=tool_edges)
    h._finish_provider_loop_cancelled_before_invoke = Mock()
    h._finish_provider_loop_provider_error = Mock()
    h._finish_provider_loop_internal_error = Mock()
    h._run_provider_post_stage = Mock()
    def run():
        h._run_provider_tool_loop(1, 's', session, None, None, 0, 0., 0.)
    return h, state, steps, run


def outcome(tools=False):
    return SimpleNamespace(turn=object(), control=RoundOutcome(
        RoundDisposition.TOOLS if tools else RoundDisposition.FINAL,
        tool_call_count=1 if tools else 0))


@pytest.mark.parametrize('edge', [D.WORKER_FAILED_HAND_BACK, D.RETRY_SAME_MODEL, D.PRISTINE_FALLBACK])
def test_retry_keeps_same_logical_step(edge):
    h, state, steps, run = setup_loop(provider_edges=[(edge, None), (D.NONE, outcome())])
    run()
    assert steps == [1, 1]
    h._run_provider_post_stage.assert_called_once()
    h._finish_provider_loop_internal_error.assert_not_called()


def test_worker_handback_does_not_consume_step():
    h, state, steps, run = setup_loop(workers=[True], provider_edges=[(D.NONE, outcome())])
    run()
    assert steps == [1]
    h._run_provider_post_stage.assert_called_once()


@pytest.mark.parametrize('edge', [D.WORKER_FINDINGS_HAND_BACK, D.QUEUED_STEER_AFTER_FINAL])
def test_no_tool_continuation_advances_step(edge):
    h, state, steps, run = setup_loop(provider_edges=[(D.NONE, outcome())]*2, no_tool_edges=[edge, D.FINAL])
    run()
    assert steps == [1, 2]
    h._run_provider_post_stage.assert_called_once()


@pytest.mark.parametrize('edge', [D.NONE, D.WORKER_GUARD_HAND_BACK, D.EXECUTION_GUARD_REPLAN, D.STEER_AFTER_TOOLS])
def test_tool_continuation_advances_step(edge):
    h, state, steps, run = setup_loop(provider_edges=[(D.NONE, outcome(True)), (D.NONE, outcome())], tool_edges=[edge])
    run()
    assert steps == [1, 2]
    h._run_provider_post_stage.assert_called_once()


def test_interrupted_steer_advances_step():
    h, state, steps, run = setup_loop(provider_edges=[(D.STEER_AFTER_INTERRUPT, None), (D.NONE, outcome())])
    run()
    assert steps == [1, 2]
    h._run_provider_post_stage.assert_called_once()


def test_cancel_before_invoke_never_calls_provider_or_post_stage():
    h, state, steps, run = setup_loop(cancelled=True)
    run()
    assert steps == []
    h._finish_provider_loop_cancelled_before_invoke.assert_called_once()
    h._run_provider_post_stage.assert_not_called()


def test_unexpected_provider_directive_does_not_accept_success():
    h, state, steps, run = setup_loop(provider_edges=[(D.FINAL, outcome())])
    run()
    h._finish_provider_loop_internal_error.assert_called_once()
    h._handle_no_tool_round.assert_not_called()
    h._run_provider_post_stage.assert_not_called()

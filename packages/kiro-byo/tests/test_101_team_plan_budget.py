"""Fix14: initial team creation cannot skip budgets enforced for later mutations."""
import pytest
from kiro_byo.runtime.agent_team import AgentTeamRegistry


def test_huge_initial_objective_rejected_without_registering_team():
    teams = AgentTeamRegistry()
    with pytest.raises(ValueError, match='title|objective'):
        teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                              member_task_ids=['lead'], max_agents=1,
                              max_parallel=1, max_depth=1,
                              objectives={'lead': 'x' * 200000})
    assert not teams.list()


def test_initial_board_budget_and_membership_cannot_be_bypassed():
    teams = AgentTeamRegistry()
    with pytest.raises(ValueError):
        teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                              member_task_ids=['lead'], max_agents=1,
                              max_parallel=1, max_depth=1,
                              objectives={f't{i}': 'a' for i in range(300)})
    assert not teams.list()
    with pytest.raises(ValueError):
        teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                              member_task_ids=['lead', 'worker'], max_agents=1,
                              max_parallel=1, max_depth=1,
                              objectives={'lead': 'a'})
    assert not teams.list()


def test_normal_initial_board_plan_still_works():
    teams = AgentTeamRegistry()
    team = teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                                 member_task_ids=['lead', 'worker'], max_agents=2,
                                 max_parallel=2, max_depth=1,
                                 objectives={'lead': 'Plan', 'worker': 'Review'})
    assert len(team.board) == 2 and set(team.member_task_ids) == {'lead','worker'}


def test_duplicate_plan_registration_does_not_create_shadow_team():
    teams = AgentTeamRegistry()
    first = teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                                  member_task_ids=['lead'], max_agents=1, max_parallel=1,
                                  max_depth=1)
    with pytest.raises(ValueError, match='already|duplicate'):
        teams.create_for_plan(session_id='s', plan_id='p', leader_task_id='lead',
                              member_task_ids=['lead'], max_agents=1, max_parallel=1,
                              max_depth=1)
    assert teams.for_plan('p') is first
    assert teams.list(session_id='s') == (first,)

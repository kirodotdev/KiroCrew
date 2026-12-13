"""Fix16 regressions: bounded live-team ownership and specialist result provenance.

Synthetic only. No Crew host, live API, or user data is accessed.
"""
from __future__ import annotations
import json
import pytest
from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.specialist_tool_evidence import specialist_tool_observation, specialist_tool_observations


def _team(registry, n):
    return registry.create_for_plan(
        session_id=f"session-{n}", plan_id=f"plan-{n}",
        leader_task_id=f"lead-{n}", member_task_ids=[f"lead-{n}"],
        max_agents=1, max_parallel=1, max_depth=1,
    )


def test_full_team_capacity_must_not_evict_live_plan():
    registry = AgentTeamRegistry(max_teams=4)
    teams = [_team(registry, i) for i in range(4)]
    with pytest.raises(ValueError, match="active|capacity|full"):
        _team(registry, 4)
    for team in teams:
        assert registry.for_plan(team.plan_id) is team
        assert registry.get(team.team_id) is team
    assert len(registry.list()) == 4


def test_terminal_team_can_be_evicted_without_losing_active_plan():
    registry = AgentTeamRegistry(max_teams=4)
    teams = [_team(registry, i) for i in range(4)]
    registry.set_status(teams[0].team_id, 'completed')
    newer = _team(registry, 4)
    assert registry.get(teams[0].team_id) is None
    assert registry.for_plan(teams[0].plan_id) is None
    for team in teams[1:]:
        assert registry.for_plan(team.plan_id) is team
    assert registry.for_plan(newer.plan_id) is newer


def test_retrieval_result_without_actual_input_cannot_report_success():
    payload = json.dumps({'method': 'embedding', 'results': [
        {'index': 0, 'score': .9, 'text': 'secret text'}]})
    for args in ({'mode': 'embedding'}, {'mode': 'embedding', 'documents': []},
                 {'mode': 'embedding', 'documents': ['different']}):
        rows = specialist_tool_observations('semantic_search', payload, arguments=args)
        assert rows and all(row['state'] == 'unconfirmed' for row in rows)
    assert specialist_tool_observations('semantic_search', payload, arguments={'mode': 'auto'}) == []
    verified = specialist_tool_observations('semantic_search', payload, arguments={
        'mode': 'embedding', 'documents': ['secret text'], 'top_n': 1})
    assert verified[0]['state'] == 'scores_reported'


def test_video_claimed_verified_without_hash_must_stay_uncertain():
    job = 'a' * 64
    payload = {'local_id': job, 'remote_id': 'remote-a', 'status': 'completed',
               'path': '/workspace/byo-media/video-a.mp4', 'bytes': 1024,
               'integrity_check': 'sha256_verified', 'job_binding': 'local_job_id'}
    args = {'action': 'download', 'job_id': job}
    def state(value):
        return specialist_tool_observation('video_task', json.dumps(value), arguments=args)['state']
    assert state(payload) == 'unconfirmed'
    assert state({**payload, 'sha256': 'b' * 64}) == 'output_reported_saved'

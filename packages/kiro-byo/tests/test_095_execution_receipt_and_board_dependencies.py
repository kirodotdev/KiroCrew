"""Fix10: independent execution receipt/board dependency boundaries, offline only."""
from __future__ import annotations

import json

import pytest

from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.specialist_tool_evidence import specialist_tool_observations


def _observe(name, payload, arguments=None):
    values = specialist_tool_observations(name, json.dumps(payload), arguments=arguments)
    assert len(values) == 1
    return values[0]["state"]


@pytest.mark.parametrize("name", ["generate_image", "synthesize_speech"])
def test_media_observation_requires_independently_verified_receipt(name):
    base = {"model": "p:model", "path": "/workspace/byo-media/test.png", "bytes": 24}
    assert _observe(name, base) == "unconfirmed"
    assert _observe(name, {**base, "integrity_check": "sha256_verified"}) == "unconfirmed"
    complete = {**base, "sha256": "a" * 64, "integrity_check": "sha256_verified"}
    assert _observe(name, complete) == "output_reported_saved"
    assert _observe(name, {**complete, "error": "partial failure"}) == "unconfirmed"
    assert _observe(name, {**complete, "bytes": True}) == "unconfirmed"
    assert _observe(name, {**complete, "sha256": "invalid"}) == "unconfirmed"


def test_video_existing_result_needs_strong_receipt_not_legacy_size_only():
    args = {"action": "download", "job_id": "a" * 64}
    base = {"remote_id": "remote-a", "local_id": "a" * 64, "status": "completed", "path": "/workspace/byo-media/video.mp4",
            "bytes": 20, "sha256": "a" * 64, "already_saved": True}
    assert _observe("video_task", {**base, "integrity_check": "legacy_size_only"}, args) == "unconfirmed"
    assert _observe("video_task", {**base, "integrity_check": "sha256_verified"}, args) == "unconfirmed"
    assert _observe("video_task", {**base, "integrity_check": "sha256_verified",
                                    "job_binding": "local_job_id"}, args) == "existing_result"
    assert _observe("video_task", {**base, "integrity_check": "sha256_verified", "error": "failed"}, args) == "unconfirmed"
    assert _observe("video_task", {**base, "integrity_check": "sha256_verified", "bytes": 0}, args) == "unconfirmed"


def test_video_download_new_output_must_be_saved_and_verified():
    args = {"action": "download", "job_id": "b" * 64}
    good = {"remote_id": "remote-b", "local_id": "b" * 64, "status": "completed", "path": "/workspace/byo-media/file.mp4",
            "bytes": 30, "sha256": "b" * 64, "integrity_check": "sha256_verified", "job_binding": "local_job_id"}
    assert _observe("video_task", good, args) == "output_reported_saved"
    assert _observe("video_task", {**good, "integrity_check": "legacy_size_only"}, args) == "unconfirmed"
    assert _observe("video_task", {**good, "status": "failed"}, args) == "unconfirmed"


def test_retrieval_and_structured_result_must_not_report_success_with_error():
    retrieval = {"method": "embedding", "results": [{"index": 0, "score": 0.5, "text": "a"}],
                 "error": "provider failed"}
    obs = specialist_tool_observations("semantic_search", json.dumps(retrieval),
                                       arguments={"mode": "embedding", "documents": ["a"], "top_n": 1})
    assert obs[0]["state"] == "unconfirmed"
    structured = {"status": "schema_validated_not_task_quality_verified", "value": {"ok": True},
                  "error": "bad"}
    assert _observe("extract_structured", structured) == "unconfirmed"


def _team():
    teams = AgentTeamRegistry()
    team = teams.create_for_plan(session_id="s", plan_id="p", leader_task_id="lead",
                                 member_task_ids=["lead", "worker"], max_agents=2,
                                 max_parallel=2, max_depth=1)
    return teams, team


def test_team_board_rejects_foreign_and_duplicate_dependencies():
    teams, team = _team()
    first = teams.add_board_item(team.team_id, title="prepare", owner_task_id="lead")
    assert first is not None
    for depends in (("not-in-team",), (first.item_id, first.item_id), ("",), (first.item_id,) * 100):
        with pytest.raises(ValueError):
            teams.add_board_item(team.team_id, title="build", owner_task_id="worker", depends_on=depends)
    assert len(team.board) == 1


def test_team_board_depends_on_completed_predecessor_before_marking_done():
    teams, team = _team()
    first = teams.add_board_item(team.team_id, title="prepare", owner_task_id="lead")
    second = teams.add_board_item(team.team_id, title="build", owner_task_id="worker", depends_on=(first.item_id,))
    assert second is not None
    with pytest.raises(ValueError, match="depend"):
        teams.update_board_item(team.team_id, second.item_id, status="done")
    assert second.status == "todo"
    assert teams.update_board_item(team.team_id, first.item_id, status="done").status == "done"
    assert teams.update_board_item(team.team_id, second.item_id, status="done").status == "done"


def test_team_board_auto_member_completion_respects_dependencies():
    teams, team = _team()
    first = teams.add_board_item(team.team_id, title="prepare", owner_task_id="lead")
    second = teams.add_board_item(team.team_id, title="build", owner_task_id="worker", depends_on=(first.item_id,))
    teams.mark_member_status(team.team_id, "worker", "completed")
    assert second.status != "done"
    teams.mark_member_status(team.team_id, "lead", "completed")
    teams.mark_member_status(team.team_id, "worker", "completed")
    assert first.status == "done" and second.status == "done"


def test_board_rejects_malformed_dependencies_without_mutating_board():
    teams, team = _team()
    for depends in ("abc", {"foo": 1}, None, 123, (3,)):
        with pytest.raises((ValueError, TypeError)):
            teams.add_board_item(team.team_id, title="unsafe", depends_on=depends)
    assert len(team.board) == 0


def test_board_rejected_update_is_atomic_and_does_not_change_status():
    teams, team = _team()
    item = teams.add_board_item(team.team_id, title="verify", owner_task_id="lead")
    assert teams.update_board_item(team.team_id, item.item_id,
                                   status="done", owner_task_id="foreign") is None
    assert item.status == "todo" and item.owner_task_id == "lead"
    with pytest.raises(ValueError):
        teams.update_board_item(team.team_id, item.item_id, status="done", detail="a" * 4001)
    assert item.status == "todo"


def test_dependent_completed_item_protects_predecessor():
    teams, team = _team()
    first = teams.add_board_item(team.team_id, title="prepare", owner_task_id="lead")
    second = teams.add_board_item(team.team_id, title="build", owner_task_id="worker", depends_on=(first.item_id,))
    teams.update_board_item(team.team_id, first.item_id, status="done")
    teams.update_board_item(team.team_id, second.item_id, status="done")
    with pytest.raises(ValueError, match="regress"):
        teams.update_board_item(team.team_id, first.item_id, status="blocked")
    assert first.status == "done" and second.status == "done"


def test_required_graph_dependency_prevents_false_successful_join():
    from types import SimpleNamespace
    from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentResult, AgentSpec
    from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *args, **kwargs):
            pass
    registry = AgentRegistry()
    teams = AgentTeamRegistry()
    pid, (lead, worker) = registry.begin_plan("s", (
        AgentSpec(role="lead", objective="compose", required=True),
        AgentSpec(role="worker", objective="check", required=True),
    ))
    for task in (lead, worker):
        registry.transition(task.task_id, "completed", result=AgentResult(status="completed"))
    team = teams.create_for_plan(session_id="s", plan_id=pid, leader_task_id=lead.task_id,
                                 member_task_ids=[lead.task_id, worker.task_id], max_agents=2,
                                 max_parallel=2, max_depth=1)
    first = teams.add_board_item(team.team_id, title="source", owner_task_id=lead.task_id)
    second = teams.add_board_item(team.team_id, title="verify", owner_task_id=worker.task_id,
                                  depends_on=(first.item_id,))
    assert second.status == "todo"
    session = SimpleNamespace(session_id="s", events=[], agent_registry=registry,
                              team_registry=teams, active_agent_plan_id=pid)
    Harness()._finalize_agent_plan(session, "success")
    assert session.active_agent_join_status == "failed"
    assert session.events[-1]["data"]["required_dependency_unmet"] == 1
    assert session.events[-1]["data"]["required_unmet"] == 0


def test_auto_failure_cascades_blocked_graph_nodes_without_model_replay():
    teams, team = _team()
    first = teams.add_board_item(team.team_id, title="root", owner_task_id="lead")
    child = teams.add_board_item(team.team_id, title="child", owner_task_id="worker",
                                 depends_on=(first.item_id,))
    grandchild = teams.add_board_item(team.team_id, title="grandchild", owner_task_id="worker",
                                      depends_on=(child.item_id,))
    for item in (first, child, grandchild):
        teams.update_board_item(team.team_id, item.item_id, status="done")
    teams.mark_member_status(team.team_id, "lead", "failed")
    assert first.status == "blocked"
    assert child.status == "blocked" and grandchild.status == "blocked"


def test_team_board_and_message_budgets_prevent_unbounded_state():
    teams, team = _team()
    assert teams.post_message(team.team_id, sender_task_id="lead", recipient_task_id="worker",
                              text="a" * 8193) is None
    assert team.messages == []
    with pytest.raises(ValueError, match="title"):
        teams.add_board_item(team.team_id, title="a" * 1025)
    for index in range(256):
        assert teams.add_board_item(team.team_id, title=f"bounded-{index}") is not None
    with pytest.raises(ValueError, match="budget"):
        teams.add_board_item(team.team_id, title="over budget")
    assert len(team.board) == 256

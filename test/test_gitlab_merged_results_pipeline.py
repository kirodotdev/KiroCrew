"""A GitLab merged results pipeline counts as the MR's current-head pipeline.

On a project with merged results pipelines, GitLab runs the MR's pipeline on a
temporary commit that merges the MR's source head into its target branch, on the
ref ``refs/merge-requests/<iid>/merge``. The MR's ``head_pipeline.sha`` is then
that merge commit, never the MR's own ``sha``. The provider ties such a pipeline
to the current source head through one read of the merge commit: it counts only
when the commit's ``parent_ids`` hold the MR's ``sha``. A pipeline for an older
source head, or a read that fails, stays incomplete check evidence.

Drives the real provider through its real fetch path with ``glab`` faked, except
where a test names the injected ``fetch`` seam.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from kiro_crew.monitoring.gitlab_merge_request import GitLabMergeRequestProvider
from kiro_crew.monitoring.models import MonitorObservationStatus

_TARGET = "https://gitlab.com/acme/widgets/-/merge_requests/8"
_MERGE_REF = "refs/merge-requests/8/merge"
_HEAD_SHA = "c0ffee"
_MERGE_SHA = "5e1ec7ed"
_TARGET_BRANCH_SHA = "7a26e7"
_COMMIT_ENDPOINT = f"projects/acme%2Fwidgets/repository/commits/{_MERGE_SHA}"


def _merge_request(head_pipeline: dict | None) -> dict:
    return {
        "state": "opened",
        "draft": False,
        "sha": _HEAD_SHA,
        "detailed_merge_status": "mergeable",
        "head_pipeline": head_pipeline,
    }


def _merged_results_pipeline(status: str, *, ref: str = _MERGE_REF) -> dict:
    return {"id": 41, "sha": _MERGE_SHA, "ref": ref, "status": status}


def _ok(payload: object) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(payload), stderr="")


def _probe_with_glab(monkeypatch, head_pipeline, commit_answer=None):
    """Probe through the real glab path. *commit_answer* answers the commits read
    (a payload, a ready ``CompletedProcess``, or an exception to raise); every read
    is recorded."""
    endpoints: list[str] = []

    def run(_executable, argv, **_kwargs):
        endpoint = argv[1]
        endpoints.append(endpoint)
        if endpoint.endswith("merge_requests/8"):
            return _ok(_merge_request(head_pipeline))
        if endpoint == _COMMIT_ENDPOINT:
            if isinstance(commit_answer, BaseException):
                raise commit_answer
            if isinstance(commit_answer, subprocess.CompletedProcess):
                return commit_answer
            return _ok(commit_answer)
        return _ok([])

    monkeypatch.setattr("kiro_crew.monitoring.gitlab_merge_request.run_provider_cli", run)
    result = GitLabMergeRequestProvider(gitlab_hosts=[]).probe((_TARGET,))[_TARGET]
    return result, endpoints


def _commit_reads(endpoints: list[str]) -> int:
    return sum("/repository/commits/" in endpoint for endpoint in endpoints)


@pytest.mark.parametrize(
    ("pipeline_status", "expected_status", "expected_reason"),
    [
        ("failed", MonitorObservationStatus.ACTIONABLE, "checks_failed"),
        ("success", MonitorObservationStatus.SUCCESS, "review_ready"),
    ],
)
def test_a_merged_results_pipeline_for_the_current_head_counts(
    monkeypatch, pipeline_status, expected_status, expected_reason
):
    result, endpoints = _probe_with_glab(
        monkeypatch,
        _merged_results_pipeline(pipeline_status),
        {"id": _MERGE_SHA, "parent_ids": [_TARGET_BRANCH_SHA, _HEAD_SHA]},
    )

    observation = result.observation
    assert (observation.status, observation.reason_code) == (expected_status, expected_reason), (
        f"merged results pipeline {pipeline_status!r} read as "
        f"{observation.status.value} {observation.reason_code}, "
        f"checks {result.canonical['checks']}"
    )
    assert result.canonical["checks_complete"] is True
    assert _commit_reads(endpoints) == 1
    if pipeline_status == "failed":
        assert any(c.key.startswith("red:") for c in observation.conditions)


def test_a_merged_results_pipeline_for_an_older_head_does_not_count(monkeypatch):
    # Right after a push the MR's sha moves on, but the merged results pipeline
    # of the previous head still carries the same merge ref.
    result, endpoints = _probe_with_glab(
        monkeypatch,
        _merged_results_pipeline("success"),
        {"id": _MERGE_SHA, "parent_ids": [_TARGET_BRANCH_SHA, "0ldhead"]},
    )

    assert result.observation.status is MonitorObservationStatus.PENDING
    assert result.observation.reason_code == "checks_incomplete"
    assert result.canonical["checks_complete"] is False
    assert _commit_reads(endpoints) == 1


@pytest.mark.parametrize(
    "commit_answer",
    [
        pytest.param(
            subprocess.CompletedProcess(["glab"], 1, stdout="", stderr="404 Not Found"),
            id="read-failed",
        ),
        pytest.param(
            subprocess.CompletedProcess(["glab"], 1, stdout="", stderr="403 Forbidden"),
            id="read-forbidden",
        ),
        pytest.param(PermissionError("denied"), id="permission-error"),
        pytest.param([{"parent_ids": [_TARGET_BRANCH_SHA, _HEAD_SHA]}], id="not-an-object"),
        pytest.param({"id": _MERGE_SHA, "parent_ids": _HEAD_SHA}, id="parents-not-a-list"),
        pytest.param(
            subprocess.CompletedProcess(
                ["glab"],
                0,
                stdout=json.dumps({"parent_ids": [_HEAD_SHA], "pad": "x" * (1024 * 1024)}),
                stderr="",
            ),
            id="oversized",
        ),
    ],
)
def test_a_merge_commit_read_that_does_not_answer_leaves_checks_incomplete(
    monkeypatch, commit_answer
):
    # The tie is never trusted on a read that failed: the pipeline does not
    # count, and the rest of the probe still reads normally.
    result, endpoints = _probe_with_glab(
        monkeypatch, _merged_results_pipeline("failed"), commit_answer
    )

    assert result.observation.status is MonitorObservationStatus.PENDING
    assert result.observation.reason_code == "checks_incomplete"
    assert result.canonical["checks_complete"] is False
    assert _commit_reads(endpoints) == 1


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_finished_mr_makes_no_merge_commit_read(monkeypatch, state):
    endpoints: list[str] = []

    def run(_executable, argv, **_kwargs):
        endpoints.append(argv[1])
        return _ok({**_merge_request(_merged_results_pipeline("failed")), "state": state})

    monkeypatch.setattr("kiro_crew.monitoring.gitlab_merge_request.run_provider_cli", run)
    GitLabMergeRequestProvider(gitlab_hosts=[]).probe((_TARGET,))

    assert len(endpoints) == 1
    assert _commit_reads(endpoints) == 0


@pytest.mark.parametrize(
    "head_pipeline",
    [
        pytest.param({"id": 40, "sha": "0dd", "ref": "feature", "status": "success"}, id="branch"),
        pytest.param(
            _merged_results_pipeline("success", ref="refs/merge-requests/9/merge"),
            id="another-mr-merge-ref",
        ),
        pytest.param(
            _merged_results_pipeline("success", ref="refs/merge-requests/8/train"),
            id="merge-train-ref",
        ),
    ],
)
def test_an_other_sha_pipeline_off_this_merge_ref_is_not_current(monkeypatch, head_pipeline):
    result, endpoints = _probe_with_glab(monkeypatch, head_pipeline)

    assert result.observation.status is MonitorObservationStatus.PENDING
    assert result.observation.reason_code == "checks_incomplete"
    assert _commit_reads(endpoints) == 0


def test_a_pipeline_on_the_current_head_sha_makes_no_commit_read(monkeypatch):
    result, endpoints = _probe_with_glab(
        monkeypatch,
        {"id": 42, "sha": _HEAD_SHA, "ref": "refs/merge-requests/8/head", "status": "success"},
    )

    assert result.observation.status is MonitorObservationStatus.SUCCESS
    assert result.observation.reason_code == "review_ready"
    assert _commit_reads(endpoints) == 0


def test_the_injected_fetch_seam_answers_the_merge_commit_read():
    resources: list[str] = []
    payloads = {
        "merge_request": _merge_request(_merged_results_pipeline("failed")),
        f"commit:{_MERGE_SHA}": {"id": _MERGE_SHA, "parent_ids": [_TARGET_BRANCH_SHA, _HEAD_SHA]},
    }

    def fetch(_target, resource):
        resources.append(resource)
        return payloads.get(resource, [])

    provider = GitLabMergeRequestProvider(gitlab_hosts=[], fetch=fetch)
    result = provider.probe((_TARGET,))[_TARGET]

    assert result.observation.status is MonitorObservationStatus.ACTIONABLE
    assert result.observation.reason_code == "checks_failed"
    assert resources.count(f"commit:{_MERGE_SHA}") == 1

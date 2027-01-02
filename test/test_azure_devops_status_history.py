"""The Azure DevOps pull request watch reads each check by its newest status.

``pullRequestStatuses`` lists every status ever posted to the pull request,
across iterations, so a superseded post must not stay in the verdict. The rest of
the Azure provider is pinned in ``test_source_provider_pull_request_monitors.py``.
"""

from __future__ import annotations

import pytest

from kiro_crew.monitoring.azure_devops_pull_request import AzureDevOpsPullRequestProvider
from kiro_crew.monitoring.decision import decide_monitor
from kiro_crew.monitoring.models import MonitorBudgets, MonitorDecision, MonitorState

_TARGET = "https://dev.azure.com/acme/project/_git/widgets/pullrequest/9"


@pytest.fixture(autouse=True)
def _isolate_azure_cli_config_dirs(_floor_monkeypatch):
    """Provider tests must not inherit Azure CLI paths from the CI host."""
    _floor_monkeypatch.delenv("AZURE_CONFIG_DIR", raising=False)
    _floor_monkeypatch.delenv("AZURE_EXTENSION_DIR", raising=False)
    _floor_monkeypatch.delenv("KIROCREW_POD", raising=False)


@pytest.mark.parametrize(
    "posts",
    [
        # A build that failed on iteration 1 and passed on iteration 2.
        [("failed", 1, 1), ("succeeded", 2, 2)],
        # An external CI that posted pending, then succeeded, on one iteration.
        [("pending", 1, 3), ("succeeded", 1, 4)],
        # Listed newest first: order in the response does not decide.
        [("succeeded", 2, 6), ("failed", 1, 5)],
    ],
)
def test_azure_only_the_newest_status_per_context_counts(posts):
    context = {"name": "build", "genre": "ci"}
    payloads = {
        "pull_request": {
            "status": "active",
            "isDraft": False,
            "repository": {"name": "widgets", "project": {"name": "project"}},
            "lastMergeSourceCommit": {"commitId": "def"},
            "mergeStatus": "succeeded",
            "reviewers": [],
        },
        "statuses": {
            "value": [
                {"id": status_id, "iterationId": iteration, "context": context, "state": state}
                for state, iteration, status_id in posts
            ]
        },
        "threads": {"value": []},
        "policies": {"value": []},
        "iterations": {"value": [{"id": max(iteration for _, iteration, _ in posts)}]},
    }
    provider = AzureDevOpsPullRequestProvider(fetch=lambda _target, resource: payloads[resource])

    result = provider.probe((_TARGET,))[_TARGET]

    assert result.observation.reason_code == "review_ready"
    assert len(result.canonical["checks"]["passed"]) == 1


def test_azure_a_long_history_is_folded_before_it_is_bounded():
    """A newer post past the first 100 still replaces the old one it supersedes."""
    context = {"name": "build", "genre": "ci"}
    history = [
        {"id": status_id, "iterationId": status_id, "context": context, "state": "failed"}
        for status_id in range(1, 120)
    ]
    history.append({"id": 120, "iterationId": 120, "context": context, "state": "succeeded"})
    payloads = {
        "pull_request": {
            "status": "active",
            "isDraft": False,
            "repository": {"name": "widgets", "project": {"name": "project"}},
            "lastMergeSourceCommit": {"commitId": "def"},
            "mergeStatus": "succeeded",
            "reviewers": [],
        },
        "statuses": {"value": history},
        "threads": {"value": []},
        "policies": {"value": []},
        "iterations": {"value": [{"id": 120}]},
    }
    provider = AzureDevOpsPullRequestProvider(fetch=lambda _target, resource: payloads[resource])

    result = provider.probe((_TARGET,))[_TARGET]

    assert result.observation.reason_code == "review_ready"
    assert result.canonical["checks"]["failed"] == []


def _post(state, iteration, status_id):
    post = {"id": status_id, "context": {"name": "build", "genre": "ci"}, "state": state}
    return post if iteration is None else {**post, "iterationId": iteration}


def _probe(posts, *, iterations, head="bbb", thread="fixed", previous=None):
    payloads = {
        "pull_request": {
            "status": "active",
            "isDraft": False,
            "repository": {"name": "widgets", "project": {"name": "project"}},
            "lastMergeSourceCommit": {"commitId": head},
            "mergeStatus": "succeeded",
            "reviewers": [],
        },
        "statuses": {"value": posts},
        "threads": {"value": [{"id": 1, "status": thread}]},
        "policies": {"value": []},
        "iterations": iterations,
    }
    provider = AzureDevOpsPullRequestProvider(fetch=lambda _target, resource: payloads[resource])
    return provider.probe((_TARGET,), previous_observations={_TARGET: previous or {}})[_TARGET]


def _iterations(count):
    return {"value": [{"id": number} for number in range(1, count + 1)]}


@pytest.mark.parametrize(
    ("old_state", "first_reason"),
    [("succeeded", "unresolved_review_threads"), ("failed", "checks_failed")],
)
def test_a_push_keeps_the_watch_pending_until_the_new_iteration_reports(old_state, first_reason):
    state = MonitorState(
        kind="azure_devops_pull_request",
        target=_TARGET,
        objective="review_ready",
        created_ts=0.0,
        budgets=MonitorBudgets(max_runtime_secs=2_592_000),
    )
    old = _post(old_state, 1, 1)
    first = _probe([old], iterations=_iterations(1), head="aaa", thread="active")
    assert first.observation.reason_code == first_reason
    assert decide_monitor(state, first.observation, now=0.0).decision is (
        MonitorDecision.WAKE_ACTIONABLE
    )

    previous = first.canonical
    for now in (300.0, 600.0):
        waiting = _probe([old], iterations=_iterations(2), previous=previous)
        assert waiting.observation.reason_code == "checks_pending"
        assert decide_monitor(state, waiting.observation, now=now).decision in {
            MonitorDecision.RECORD_ONLY,
            MonitorDecision.NO_CHANGE,
        }
        previous = waiting.canonical

    # The new iteration's own result keeps the check's identity and decides.
    done = _probe(
        [old, _post("succeeded", 2, 2)], iterations=_iterations(2), previous=waiting.canonical
    )
    assert done.observation.reason_code == "review_ready"
    assert done.canonical["checks"]["passed"] == waiting.canonical["checks"]["pending"]


@pytest.mark.parametrize(
    ("posts", "reason"),
    [
        # Iteration 1's build finishes after iteration 2's has reported.
        ([("succeeded", 2, 2), ("failed", 1, 3)], "review_ready"),
        ([("failed", 2, 2), ("succeeded", 1, 3)], "checks_failed"),
        # A post that names no iteration is about the pull request as a whole.
        ([("failed", 1, 1), ("succeeded", None, 2)], "review_ready"),
        ([("failed", None, 2), ("succeeded", 1, 3)], "checks_failed"),
        ([("succeeded", 2, 1), ("failed", None, 2), ("succeeded", 1, 3)], "checks_failed"),
    ],
)
def test_a_late_post_for_an_older_iteration_does_not_decide(posts, reason):
    result = _probe([_post(*post) for post in posts], iterations=_iterations(2))

    assert result.observation.reason_code == reason


@pytest.mark.parametrize(
    ("iterations", "reason"),
    [
        ({"value": []}, "provider_malformed_response"),
        ({"value": [{"id": 1}], "continuationToken": "more"}, "checks_incomplete"),
    ],
)
def test_an_unusable_iteration_list_never_reads_review_ready(iterations, reason):
    result = _probe([_post("succeeded", 1, 1)], iterations=iterations)

    assert result.observation.reason_code == reason

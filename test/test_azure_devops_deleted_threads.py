"""A thread whose comments were all deleted is not an unresolved review thread.

Azure DevOps keeps a thread whose comments were all deleted in the
``pullRequestThreads`` list with ``isDeleted: true`` and the status it had
(usually ``active``). The pull request page does not show it and nobody can
resolve it, so counting it would hold the watch on "unresolved review threads"
for good and the pull request would never read review-ready. The rest of the Azure
provider is pinned in ``test_source_provider_pull_request_monitors.py``.
"""

from __future__ import annotations

import pytest

from kiro_crew.monitoring.azure_devops_pull_request import AzureDevOpsPullRequestProvider
from kiro_crew.monitoring.models import MonitorObservationStatus

_TARGET = "https://dev.azure.com/acme/project/_git/widgets/pullrequest/9"


@pytest.fixture(autouse=True)
def _isolate_azure_cli_config_dirs(_floor_monkeypatch):
    """Provider tests must not inherit Azure CLI paths from the CI host."""
    _floor_monkeypatch.delenv("AZURE_CONFIG_DIR", raising=False)
    _floor_monkeypatch.delenv("AZURE_EXTENSION_DIR", raising=False)
    _floor_monkeypatch.delenv("KIROCREW_POD", raising=False)


def _probe(threads):
    """An otherwise ready pull request: required reviewer approved, build green."""
    payloads = {
        "pull_request": {
            "status": "active",
            "isDraft": False,
            "repository": {"name": "widgets", "project": {"name": "project"}},
            "lastMergeSourceCommit": {"commitId": "def"},
            "mergeStatus": "succeeded",
            "reviewers": [{"vote": 10, "isRequired": True}],
        },
        "statuses": {"value": [{"id": 1, "context": {"name": "build"}, "state": "succeeded"}]},
        "threads": {"value": threads},
        "policies": {"value": []},
    }
    provider = AzureDevOpsPullRequestProvider(fetch=lambda _target, resource: payloads[resource])
    return provider.probe((_TARGET,))[_TARGET]


def test_a_deleted_active_thread_does_not_hold_the_pull_request_unresolved():
    result = _probe(
        [
            {"id": 1, "status": "fixed", "comments": [{"id": 1, "content": "done"}]},
            {
                "id": 2,
                "status": "active",
                "isDeleted": True,
                "comments": [{"id": 1, "content": "nit", "isDeleted": True}],
            },
        ]
    )

    assert result.canonical["unresolved_review_threads"] == 0
    assert result.observation.status is MonitorObservationStatus.SUCCESS
    assert result.observation.reason_code == "review_ready"


def test_live_active_and_pending_threads_still_count():
    result = _probe(
        [
            {"id": 2, "status": "active", "isDeleted": False, "comments": [{"content": "nit"}]},
            # No ``isDeleted`` key at all reads as a live thread.
            {"id": 3, "status": "pending", "comments": [{"content": "maybe"}]},
        ]
    )

    assert result.canonical["unresolved_review_threads"] == 2
    assert result.observation.status is MonitorObservationStatus.ACTIONABLE
    assert result.observation.reason_code == "unresolved_review_threads"


def test_resolved_and_status_less_system_threads_are_not_counted():
    result = _probe(
        [
            {"id": 1, "status": "fixed", "comments": [{"content": "done"}]},
            {"id": 2, "status": "closed", "comments": [{"content": "won't fix"}]},
            # Vote and push narration threads carry no ``status``.
            {"id": 3, "comments": [{"content": "voted 10", "commentType": "system"}]},
        ]
    )

    assert result.canonical["unresolved_review_threads"] == 0
    assert result.observation.reason_code == "review_ready"


def _system_thread(index):
    """A push, vote or reviewer change: no status, one ``system`` comment."""
    return {"id": index, "comments": [{"content": "voted 10", "commentType": "system"}]}


@pytest.mark.parametrize(
    ("system", "review_status", "review", "unresolved", "reason_code"),
    [
        (93, "fixed", 8, 0, "review_ready"),
        (122, "active", 1, 1, "unresolved_review_threads"),
        # Too many review threads to read is still incomplete, never ready.
        (5, "fixed", 101, 0, "review_threads_incomplete"),
    ],
)
def test_system_threads_do_not_use_up_the_thread_bound(
    system, review_status, review, unresolved, reason_code
):
    threads = [_system_thread(index) for index in range(system)]
    threads += [
        {"id": system + index, "status": review_status, "comments": [{"content": "nit"}]}
        for index in range(review)
    ]

    result = _probe(threads)

    assert result.canonical["unresolved_review_threads"] == unresolved
    assert result.canonical["review_threads_complete"] is (review <= 100)
    assert result.observation.reason_code == reason_code

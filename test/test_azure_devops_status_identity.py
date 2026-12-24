"""An Azure DevOps status check keeps one identity across the posts that update it.

Every POST to ``pullRequestStatuses`` makes a new status record with a new
``id``; ``context`` (genre and name) is what names the check. Keying the check on
the post's ``id`` gave the same failing check a new identity, so a new
``red:`` condition key, every time its service posted again, and the watch
woke its Bot a second time for a board that had not changed. The fold to the
newest post per context is pinned in ``test_azure_devops_status_history.py``.
"""

from __future__ import annotations

import pytest

from kiro_crew.monitoring import models
from kiro_crew.monitoring.azure_devops_pull_request import AzureDevOpsPullRequestProvider
from kiro_crew.monitoring.decision import decide_monitor, stamp_monitor_alerted
from kiro_crew.monitoring.models import (
    MonitorBudgets,
    MonitorDecision,
    MonitorObservationStatus,
    MonitorState,
)
from kiro_crew.monitoring.pull_request import opaque_provider_check_identity

_TARGET = "https://dev.azure.com/acme/project/_git/widgets/pullrequest/9"
_CONTEXT = {"name": "sonar/quality-gate", "genre": "sonarcloud"}


@pytest.fixture(autouse=True)
def _isolate_azure_cli_config_dirs(_floor_monkeypatch):
    """Provider tests must not inherit Azure CLI paths from the CI host."""
    _floor_monkeypatch.delenv("AZURE_CONFIG_DIR", raising=False)
    _floor_monkeypatch.delenv("AZURE_EXTENSION_DIR", raising=False)
    _floor_monkeypatch.delenv("KIROCREW_POD", raising=False)


def _probe(statuses, previous=None):
    payloads = {
        "pull_request": {
            "status": "active",
            "isDraft": False,
            "repository": {"name": "widgets", "project": {"name": "project"}},
            "lastMergeSourceCommit": {"commitId": "def"},
            "mergeStatus": "succeeded",
            "reviewers": [],
        },
        "statuses": {"value": statuses},
        "threads": {"value": []},
        "policies": {"value": []},
        "iterations": {"value": [{"id": 1}]},
    }
    provider = AzureDevOpsPullRequestProvider(fetch=lambda _target, resource: payloads[resource])
    return provider.probe((_TARGET,), previous_observations={_TARGET: previous or {}})[_TARGET]


def _failed(status_id, context=_CONTEXT):
    return {"id": status_id, "iterationId": 1, "context": context, "state": "failed"}


def test_a_reposted_failed_status_keeps_its_check_identity():
    first = _probe([_failed(1)])
    second = _probe([_failed(1), _failed(2)], previous=first.canonical)

    assert first.canonical["checks"]["failed"] == second.canonical["checks"]["failed"]
    assert [c.key for c in first.observation.conditions] == [
        c.key for c in second.observation.conditions
    ]


def test_the_same_failed_check_posted_again_wakes_the_bot_once():
    state = MonitorState(
        kind="azure_devops_pull_request",
        target=_TARGET,
        objective="review_ready",
        created_ts=0.0,
        budgets=MonitorBudgets(max_runtime_secs=2_592_000),
    )
    # The quality gate posts "failed" on every analysis of the same head: three
    # posts, one failing check, nothing else on the board moves.
    readings = [[_failed(1)], [_failed(1), _failed(2)], [_failed(1), _failed(2), _failed(3)]]
    wakes = 0
    previous: dict[str, object] = {}
    now = 0.0
    for statuses in readings:
        result = _probe(statuses, previous=previous)
        assert result.observation.status is MonitorObservationStatus.ACTIONABLE
        decision = decide_monitor(state, result.observation, now=now).decision
        if decision is MonitorDecision.WAKE_ACTIONABLE:
            wakes += 1
            stamp_monitor_alerted(state, now=now)
        previous = result.canonical
        # One default probe interval later, past the coalescing floor and well
        # inside the re-alert interval.
        now += 300.0
        assert now < models.DEFAULT_MONITOR_REALERT_SECS

    assert wakes == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param({"name": "build", "genre": "ci"}, _CONTEXT, id="two-checks"),
        pytest.param(
            {"name": "build", "genre": "ci"},
            {"name": "build", "genre": "sonarcloud"},
            id="one-name-two-genres",
        ),
        # A separator inside a genre or name does not join two contexts into one.
        pytest.param(
            {"name": "c", "genre": "a/b"}, {"name": "b/c", "genre": "a"}, id="separator-inside"
        ),
        # A missing genre is not the genre spelled "None".
        pytest.param({"name": "build"}, {"name": "build", "genre": "None"}, id="missing-genre"),
    ],
)
def test_two_contexts_still_read_as_two_checks(first, second):
    result = _probe([_failed(1, first), _failed(2, second)])

    assert len(result.canonical["checks"]["failed"]) == 2


def test_a_status_with_no_context_name_keeps_its_id_or_position():
    named = {"id": 5, "context": {"name": "build", "genre": "ci"}, "state": "succeeded"}
    result = _probe([named, {"id": 7, "state": "failed"}, {"state": "failed"}])

    assert result.canonical["checks"]["failed"] == sorted(
        [opaque_provider_check_identity("status", 7), opaque_provider_check_identity("status", 2)]
    )

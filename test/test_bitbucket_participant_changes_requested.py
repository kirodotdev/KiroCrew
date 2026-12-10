"""A Bitbucket participant who requests changes blocks review-ready.

Bitbucket Cloud lists everyone who approved or requested changes in
``participants``; a person who was not added as a reviewer gets
``role: PARTICIPANT``. Their ``state: changes_requested`` is still a request for
changes the author has to answer, so the watch reads the pull request as
ACTIONABLE (``changes_requested``), never as ``review_ready``. Approval is still
decided by the reviewers alone. The rest of the Bitbucket provider is pinned in
``test_source_provider_pull_request_monitors.py``.
"""

from __future__ import annotations

import pytest

from kiro_crew.monitoring.bitbucket_pull_request import BitbucketPullRequestProvider
from kiro_crew.monitoring.models import MonitorObservationStatus

_TARGET = "https://bitbucket.org/acme/widgets/pull-requests/10"
_ACTIONABLE = MonitorObservationStatus.ACTIONABLE
_SUCCESS = MonitorObservationStatus.SUCCESS
_PENDING = MonitorObservationStatus.PENDING


def _probe(participants):
    """An otherwise ready pull request: one green build, no tasks or conflicts."""
    payloads = {
        "pull_request": {
            "state": "OPEN",
            "draft": False,
            "source": {"commit": {"hash": "fed"}},
            "participants": participants,
        },
        "statuses": {"values": [{"key": "build", "state": "SUCCESSFUL"}], "next": None},
        "tasks": {"values": [], "next": None},
        "conflicts": {"values": [], "next": None},
        "comments": {"values": [], "next": None},
    }
    provider = BitbucketPullRequestProvider(fetch=lambda _target, resource: payloads[resource])
    return provider.probe((_TARGET,))[_TARGET]


_REVIEWER_APPROVED = {"role": "REVIEWER", "approved": True, "state": "approved"}
_REVIEWER_PENDING = {"role": "REVIEWER", "approved": False, "state": None}
_PARTICIPANT_CHANGES = {"role": "PARTICIPANT", "approved": False, "state": "changes_requested"}
_PARTICIPANT_APPROVED = {"role": "PARTICIPANT", "approved": True, "state": "approved"}


@pytest.mark.parametrize(
    ("participants", "decision", "status", "reason"),
    [
        pytest.param(
            [{"role": "REVIEWER", "approved": False, "state": "changes_requested"}],
            "changes_requested",
            _ACTIONABLE,
            "changes_requested",
            id="reviewer-changes-requested",
        ),
        pytest.param(
            [_REVIEWER_APPROVED, _PARTICIPANT_CHANGES],
            "changes_requested",
            _ACTIONABLE,
            "changes_requested",
            id="participant-changes-requested-with-reviewer-approved",
        ),
        pytest.param(
            [_PARTICIPANT_CHANGES],
            "changes_requested",
            _ACTIONABLE,
            "changes_requested",
            id="participant-changes-requested-alone",
        ),
        pytest.param(
            [{"approved": False, "state": "changes_requested"}],
            "changes_requested",
            _ACTIONABLE,
            "changes_requested",
            id="no-role-changes-requested",
        ),
        pytest.param(
            [{"role": "participant", "approved": False, "state": "CHANGES_REQUESTED"}],
            "changes_requested",
            _ACTIONABLE,
            "changes_requested",
            id="lowercase-role-upper-case-state",
        ),
        # A participant's approval neither approves nor blocks.
        pytest.param(
            [_PARTICIPANT_APPROVED], "none", _SUCCESS, "review_ready", id="participant-approved"
        ),
        pytest.param(
            [_REVIEWER_PENDING, _PARTICIPANT_APPROVED],
            "review_required",
            _PENDING,
            "review_required",
            id="participant-approval-does-not-stand-in-for-a-reviewer",
        ),
        pytest.param(
            [{"role": "PARTICIPANT", "approved": False, "state": "participating"}],
            "none",
            _SUCCESS,
            "review_ready",
            id="participant-participating",
        ),
        pytest.param(
            ["junk", _REVIEWER_APPROVED],
            "approved",
            _SUCCESS,
            "review_ready",
            id="non-mapping-entry-skipped",
        ),
    ],
)
def test_bitbucket_review_decision_by_participant(participants, decision, status, reason):
    result = _probe(participants)

    assert result.canonical["review_decision"] == decision
    assert result.observation.status is status
    assert result.observation.reason_code == reason
    keys = [c.key for c in result.observation.conditions]
    assert ("changes_requested" in keys) is (decision == "changes_requested")

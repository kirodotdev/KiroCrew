"""A long GitLab MR's discussions read past two pages.

GitLab lists every system note (each push, approval, label or description change)
as a discussion of its own, oldest first, so a long MR passes 200 discussions with
few real threads. The discussions read gets the notes read's page budget: such an
MR still reads ready, a reviewer's newest thread is still counted, and a list past
the larger bound stays incomplete.

Drives the real provider and its real page walk; only ``glab`` is faked.
"""

from __future__ import annotations

import json
import subprocess

from kiro_crew.monitoring.gitlab_merge_request import GitLabMergeRequestProvider
from kiro_crew.monitoring.models import MonitorObservationStatus

_TARGET = "https://gitlab.com/acme/widgets/-/merge_requests/8"
_PAGE = 100


def _system_discussion(index: int) -> dict:
    return {
        "id": f"sys{index}",
        "individual_note": True,
        "notes": [
            {
                "id": index,
                "type": None,
                "system": True,
                "body": f"added 1 commit {index}",
                "resolvable": False,
            }
        ],
    }


def _open_review_thread() -> dict:
    return {
        "id": "review",
        "individual_note": False,
        "notes": [
            {
                "id": 99999,
                "type": "DiffNote",
                "system": False,
                "body": "this breaks the retry path",
                "resolvable": True,
                "resolved": False,
                "position": {"new_line": 12},
            }
        ],
    }


def _probe(monkeypatch, discussions_page):
    """Probe through the real glab path; *discussions_page* answers page N."""
    endpoints: list[str] = []

    def run(_executable, argv, **_kwargs):
        endpoint = argv[1]
        endpoints.append(endpoint)
        if endpoint.endswith("merge_requests/8"):
            payload: object = {
                "state": "opened",
                "draft": False,
                "sha": "c0ffee",
                "detailed_merge_status": "mergeable",
                "head_pipeline": {"id": 7, "sha": "c0ffee", "status": "success"},
            }
        elif "/discussions?" in endpoint:
            payload = discussions_page(int(endpoint.rsplit("page=", 1)[1]))
        else:
            payload = []
        return subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr("kiro_crew.monitoring.gitlab_merge_request.run_provider_cli", run)
    result = GitLabMergeRequestProvider(gitlab_hosts=[]).probe((_TARGET,))[_TARGET]
    return result, sum("/discussions?" in endpoint for endpoint in endpoints)


def _pages_of(discussions: list[dict]):
    return lambda page: discussions[(page - 1) * _PAGE : page * _PAGE]


def test_a_ready_mr_with_230_system_note_discussions_reads_ready(monkeypatch):
    discussions = [_system_discussion(i) for i in range(230)]

    result, discussion_reads = _probe(monkeypatch, _pages_of(discussions))

    assert result.canonical["review_threads_complete"] is True, (
        f"230 discussions, {discussion_reads} discussion pages read: read as incomplete, "
        f"status {result.observation.status.value} {result.observation.reason_code}"
    )
    assert result.observation.status is MonitorObservationStatus.SUCCESS
    assert result.observation.reason_code == "review_ready"
    # The third page is short, so it ends the walk: no sentinel read past it.
    assert discussion_reads == 3


def test_a_new_review_thread_after_230_system_notes_is_counted(monkeypatch):
    # GitLab lists the newest discussion last: the reviewer's open thread.
    discussions = [_system_discussion(i) for i in range(230)] + [_open_review_thread()]

    result, _discussion_reads = _probe(monkeypatch, _pages_of(discussions))

    assert result.canonical["unresolved_review_threads"] == 1, (
        f"unresolved threads counted: {result.canonical['unresolved_review_threads']}, "
        f"status {result.observation.status.value} {result.observation.reason_code}"
    )
    assert result.observation.status is MonitorObservationStatus.ACTIONABLE
    assert result.observation.reason_code == "unresolved_review_threads"
    assert any(c.key == "unresolved_threads" for c in result.observation.conditions)


def test_exactly_ten_full_discussion_pages_are_complete(monkeypatch):
    # The empty sentinel page after the bound proves nothing is left.
    full_page = [_system_discussion(i) for i in range(_PAGE)]

    result, discussion_reads = _probe(monkeypatch, lambda page: full_page if page <= 10 else [])

    assert result.canonical["review_threads_complete"] is True
    assert result.observation.reason_code == "review_ready"
    assert discussion_reads == 11


def test_discussions_past_the_page_budget_stay_incomplete(monkeypatch):
    # Every page full, without end: the read stops at its bound plus one sentinel
    # page and stays incomplete, so the MR never reads ready.
    full_page = [_system_discussion(i) for i in range(_PAGE)]

    result, discussion_reads = _probe(monkeypatch, lambda _page: full_page)

    assert result.canonical["review_threads_complete"] is False
    assert result.observation.status is MonitorObservationStatus.PENDING
    assert result.observation.reason_code == "review_threads_incomplete"
    assert discussion_reads == 11

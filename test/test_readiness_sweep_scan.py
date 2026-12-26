"""Unit tests for .github/scripts/readiness_sweep_scan.py.

The scanner is the one thing that stands between the readiness sweep and the
shared REST rate-limit pool, so the properties here are the ones whose loss would
put the sweep back on that pool or make it mis-read a verdict: the page size that
was measured to stay under GraphQL's timeout, the readiness verdict coming from
the commit STATUS list and never the rollup, cursor paging of a rollup past 100
contexts (never a REST fallback), the failure-class spelling staying identical to
the workflow's, a failed page being retried at a smaller size from the same
cursor before the walk ends loudly with exit 0, and field errors beside usable
data marking what they nulled instead of discarding the page.

`gh` is replaced by monkeypatching `subprocess.run` inside the module, keyed on
which query and which variables the scanner sent.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "readiness_sweep_scan.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-readiness-sweep.yml"
READINESS = ROOT / ".github" / "workflows" / "pr-readiness.yml"


def _load():
    spec = importlib.util.spec_from_file_location("readiness_sweep_scan", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan = _load()


def _check(conclusion: str, at: str, status: str = "COMPLETED") -> dict[str, Any]:
    return {
        "__typename": "CheckRun",
        "status": status,
        "conclusion": conclusion,
        "completedAt": at,
    }


def _pr(
    number: int,
    *,
    sha: str = "a" * 40,
    updated: str = "2026-09-15T05:00:00Z",
    statuses: list[dict[str, str]] | None = None,
    checks: list[dict[str, Any]] | None = None,
    total: int | None = None,
    has_next: bool = False,
    cursor: str | None = None,
) -> dict[str, Any]:
    nodes = checks or []
    return {
        "number": number,
        "updatedAt": updated,
        "headRefOid": sha,
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "status": {"contexts": statuses or []} if statuses is not None else None,
                        "statusCheckRollup": {
                            "contexts": {
                                "totalCount": len(nodes) if total is None else total,
                                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                "nodes": nodes,
                            }
                        },
                    }
                }
            ]
        },
    }


def _page(prs: list[dict[str, Any]], *, has_next: bool = False, cursor: str | None = None):
    return {
        "data": {
            "repository": {
                "pullRequests": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                    "nodes": prs,
                }
            }
        }
    }


def _contexts_page(checks: list[dict[str, Any]], *, has_next: bool = False, cursor=None):
    return {
        "data": {
            "repository": {
                "object": {
                    "statusCheckRollup": {
                        "contexts": {
                            "totalCount": 0,
                            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                            "nodes": checks,
                        }
                    }
                }
            }
        }
    }


class FakeGh:
    """Serve canned GraphQL documents and record every call the scanner made."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, str]] = []

    def __call__(self, argv, **_kwargs):
        assert argv[:3] == ["gh", "api", "graphql"]
        fields: dict[str, str] = {}
        for i, token in enumerate(argv):
            if token in ("-f", "-F"):
                key, _, value = argv[i + 1].partition("=")
                fields[key] = value
                # -F applies magic typing: right for the Int! page size and the
                # Int! pull request numbers, and wrong for a cursor that happens
                # to be all digits.
                integer = key == "first" or re.fullmatch(r"n[0-9]+", key) is not None
                assert (token == "-F") == integer, argv[i + 1]
        self.calls.append(fields)
        if not self.responses:
            raise AssertionError("scanner asked for more pages than the test served")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            return subprocess.CompletedProcess(argv, 1, "", str(response))
        return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan.time, "sleep", lambda _s: None)


def _run(monkeypatch, fake: FakeGh, capsys) -> tuple[list[dict[str, Any]], str, int]:
    monkeypatch.setattr(scan.subprocess, "run", fake)
    rc = scan.main(["--repo", "acme/widgets", "--status-context", "PR Readiness"])
    out, err = capsys.readouterr()
    records = [json.loads(line) for line in out.splitlines() if line.strip()]
    return records, err, rc


def test_the_page_size_is_the_measured_one_and_orders_by_creation() -> None:
    # 25 and larger answered HTTP 504 against the real repository; 12 did not.
    assert scan.PR_PAGE_SIZE == 12
    assert "$first: Int!" in scan.PR_PAGE_QUERY
    assert re.search(r"pullRequests\(states: OPEN, first: \$first,", scan.PR_PAGE_QUERY)
    assert "orderBy: {field: CREATED_AT, direction: DESC}" in scan.PR_PAGE_QUERY
    assert scan.CONTEXTS_PAGE_SIZE == 100
    assert "contexts(first: 100)" in scan.PR_PAGE_QUERY
    assert "contexts(first: 100, after: $after)" in scan.CONTEXTS_PAGE_QUERY


def test_readiness_comes_from_the_commit_status_list_not_the_rollup(
    monkeypatch, capsys, fast
) -> None:
    # A check-run NAMED like the aggregate must not be able to decide the sweep,
    # so the rollup carries one and the status list carries the real thing.
    pr = _pr(
        7,
        statuses=[
            {"context": "AWS CodeBuild", "state": "SUCCESS", "createdAt": "2026-09-15T04:00:00Z"},
            {"context": "PR Readiness", "state": "PENDING", "createdAt": "2026-09-15T04:30:00Z"},
        ],
        checks=[
            {
                "__typename": "CheckRun",
                "name": "PR Readiness",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "completedAt": "2026-09-15T04:45:00Z",
            }
        ],
    )
    records, _, rc = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    assert rc == 0
    assert records[0]["readiness"] == {"state": "pending", "updated_at": "2026-09-15T04:30:00Z"}


def test_a_commit_with_no_statuses_reports_a_null_verdict(monkeypatch, capsys, fast) -> None:
    pr = _pr(8, statuses=None)
    records, _, _ = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    assert records[0]["readiness"] is None


def test_newest_completed_and_newest_failed_are_separate_and_ignore_greens(
    monkeypatch, capsys, fast
) -> None:
    pr = _pr(
        9,
        statuses=[],
        checks=[
            _check("SUCCESS", "2026-09-15T05:10:00Z"),
            _check("FAILURE", "2026-09-15T05:05:00Z"),
            _check("NEUTRAL", "2026-09-15T05:20:00Z"),
            _check("SKIPPED", "2026-09-15T05:21:00Z"),
            _check("FAILURE", "2026-09-15T05:30:00Z", status="IN_PROGRESS"),
        ],
    )
    records, _, _ = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    record = records[0]
    assert record["newest_completed_check_at"] == "2026-09-15T05:21:00Z"
    assert record["newest_failed_check_at"] == "2026-09-15T05:05:00Z"
    assert record["checks_complete"] is True


def test_the_failure_class_matches_the_workflows_spelling_exactly() -> None:
    # The workflow's REST reader listed the failure class in lower case; the
    # scanner spells the GraphQL enums in upper case. Compare the sets so neither
    # can gain or lose a member without the other noticing.
    text = WORKFLOW.read_text(encoding="utf-8")
    listed = set(
        re.findall(r"\b(failure|timed_out|cancelled|action_required|stale|startup_failure)\b", text)
    )
    assert listed == {c.lower() for c in scan.FAILURE_CONCLUSIONS}


def test_the_monitored_workflows_are_readinesss_workflow_run_list() -> None:
    # A lane added to readiness's trigger list must also hold the debounce.
    doc = yaml.safe_load(READINESS.read_text(encoding="utf-8"))
    on = doc.get("on") or doc[True]
    assert set(on["workflow_run"]["workflows"]) == scan.MONITORED_WORKFLOWS


@pytest.mark.parametrize(
    ("workflow", "running"),
    [("CI", 1), ("macOS Tests (on demand)", 0), (None, 1)],
)
def test_only_a_monitored_or_non_actions_check_run_counts_as_running(
    monkeypatch, capsys, fast, workflow: str | None, running: int
) -> None:
    # A queued `macOS Tests (on demand)` check-run, a workflow readiness never
    # reads, does not hold the re-fire once every lane has finished. A
    # check-run with no workflow run (another app's check) is still counted,
    # and a finished unmonitored one is still evidence.
    def node(status: str, at: str | None, name: str | None) -> dict[str, Any]:
        run = None if name is None else {"workflow": {"name": name}}
        return {
            "__typename": "CheckRun",
            "status": status,
            "conclusion": "SUCCESS" if at else None,
            "completedAt": at,
            "checkSuite": {"workflowRun": run},
        }

    pr = _pr(
        12,
        statuses=[],
        checks=[
            node("COMPLETED", "2026-09-15T05:00:00Z", "CI"),
            node("COMPLETED", "2026-09-15T05:10:00Z", "macOS Tests (on demand)"),
            node("QUEUED", None, workflow),
        ],
    )
    records, _, _ = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    assert records[0]["running_checks"] == running
    assert records[0]["newest_completed_check_at"] == "2026-09-15T05:10:00Z"
    for query in (scan.PR_PAGE_QUERY, scan.CONTEXTS_PAGE_QUERY, scan.contexts_batch_query(2)):
        assert "checkSuite { workflowRun { workflow { name } } }" in query


def test_a_rollup_past_one_page_is_followed_by_cursor_never_rest(monkeypatch, capsys, fast) -> None:
    pr = _pr(
        10,
        sha="b" * 40,
        statuses=[],
        checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")],
        total=150,
        has_next=True,
        cursor="Y3Vyc29y",
    )
    second = _contexts_page([_check("FAILURE", "2026-09-15T05:59:00Z")])
    fake = FakeGh([_page([pr]), second])
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert len(fake.calls) == 2
    follow_up = fake.calls[1]
    assert "object(oid: $oid)" in follow_up["query"]
    assert follow_up["oid"] == "b" * 40
    assert follow_up["after"] == "Y3Vyc29y"
    assert records[0]["newest_failed_check_at"] == "2026-09-15T05:59:00Z"
    assert records[0]["checks_complete"] is True
    assert "1 PRs with >100 contexts" in err
    # Nothing in the module can reach REST at all: the only `gh api` argv it
    # builds is the graphql one (the docstring may NAME the REST paths it
    # replaced, so the check is on the argv, not on prose).
    source = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r'"api",\s*"([a-z]+)', source) == ["graphql"]


def test_a_failed_rollup_page_yields_partial_evidence_not_a_dead_pr(
    monkeypatch, capsys, fast
) -> None:
    pr = _pr(
        11,
        statuses=[],
        checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")],
        total=150,
        has_next=True,
        cursor="c",
    )
    boom = RuntimeError("HTTP 504")
    fake = FakeGh([_page([pr]), boom, boom, boom])
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert records[0]["checks_complete"] is False
    assert records[0]["newest_completed_check_at"] == "2026-09-15T05:00:00Z"
    assert "::warning::" in err and "PR #11" in err
    # Three attempts on the contexts page, plus the one PR page.
    assert len(fake.calls) == 4


def test_a_follow_up_page_that_resolves_to_nothing_is_partial_not_complete(
    monkeypatch, capsys, fast
) -> None:
    # The head moved between the two queries, so the commit the follow-up
    # addresses is gone: GraphQL answers 200 with `object: null` and no
    # `errors`. The pages past the first were never read, and the record must
    # say so rather than claim full evidence over a stale-green verdict.
    pr = _pr(
        12,
        statuses=[],
        checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")],
        total=150,
        has_next=True,
        cursor="c",
    )
    vanished = {"data": {"repository": {"object": None}}}
    records, _, rc = _run(monkeypatch, FakeGh([_page([pr]), vanished]), capsys)
    assert rc == 0
    assert records[0]["checks_complete"] is False
    assert records[0]["newest_completed_check_at"] == "2026-09-15T05:00:00Z"


def test_a_pr_page_failing_down_to_one_ends_the_walk_loudly_with_exit_zero(
    monkeypatch, capsys, fast
) -> None:
    # Three attempts at 12 rule out a transient; then 6, 3 and 1 are each
    # probed once at the SAME cursor, and only the failure at 1 ends the walk.
    # Each size that fails is asked once more without the optional fields.
    first = _page([_pr(1, statuses=[])], has_next=True, cursor="p2")
    boom = RuntimeError("gh: HTTP 504")
    fake = FakeGh([first] + [boom] * 10)
    sleeps: list[float] = []
    monkeypatch.setattr(scan.time, "sleep", sleeps.append)
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [1]
    assert "::warning::" in err and "the walk ends here" in err
    assert "a page of 1 pull request failed" in err
    assert "after 1 pull requests were emitted" in err
    assert "HTTP 504" in err
    assert all(call["cursor"] == "p2" for call in fake.calls[1:])
    sizes = ["12"] * 3 + ["6", "3", "1"]
    plain = [call["first"] for call in fake.calls[1:] if call["query"] == scan.PR_PAGE_QUERY_PLAIN]
    full = [call["first"] for call in fake.calls[1:] if call["query"] == scan.PR_PAGE_QUERY]
    assert full == sizes
    assert plain == ["12", "6", "3", "1"]
    assert len(fake.calls) == 1 + len(full) + len(plain)
    # Backoff only between the three attempts at 12; the probes do not wait.
    assert sleeps == [2.0, 4.0]
    assert "3 page-size reductions (ending at 1)" in err


def test_a_failed_page_is_retried_smaller_from_the_same_cursor_and_the_walk_goes_on(
    monkeypatch, capsys, fast
) -> None:
    # Page cost is content-dependent, so the page that fails at 12 can fail at
    # 12 on every sweep. Halving from the same cursor reaches the pull requests
    # behind it, and the walk then continues from the smaller page's cursor at
    # the smaller size (the size is not grown back within a sweep).
    boom = RuntimeError("gh: HTTP 504")
    fake = FakeGh(
        [
            _page([_pr(1, statuses=[])], has_next=True, cursor="p2"),
            boom,
            boom,
            boom,
            boom,
            _page([_pr(2, statuses=[])], has_next=True, cursor="p3"),
            _page([_pr(3, statuses=[])]),
        ]
    )
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [1, 2, 3]
    assert [call.get("cursor") for call in fake.calls] == [None, "p2", "p2", "p2", "p2", "p2", "p3"]
    assert [call["first"] for call in fake.calls] == ["12", "12", "12", "12", "12", "6", "6"]
    # The fifth request is the one without the optional fields; it failed too,
    # so the walk keeps asking for them at the smaller size.
    assert [call["query"] == scan.PR_PAGE_QUERY_PLAIN for call in fake.calls] == [
        False,
        False,
        False,
        False,
        True,
        False,
        False,
    ]
    assert "a page of 12 pull requests failed" in err and "retrying the same cursor at 6" in err
    assert "the walk ends here" not in err
    assert "1 page-size reductions (ending at 6)" in err


def test_field_errors_beside_usable_data_keep_the_page_and_mark_what_they_nulled(
    monkeypatch, capsys, fast
) -> None:
    # GitHub answers 200 with `data` AND `errors` when one field timed out: the
    # field is null, the rest of the page is intact. Node 0 lost its readiness
    # status, node 1 its rollup, node 2 nothing. The page must not be discarded
    # (that would drop every older pull request), node 0 must not be emitted
    # as "no verdict published", and node 1 must not read as "no checks".
    lost_status = _pr(20, statuses=[])
    lost_status["commits"]["nodes"][0]["commit"]["status"] = None
    lost_rollup = _pr(21, statuses=[])
    lost_rollup["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = None
    intact = _pr(22, statuses=[], checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")])
    page = _page([lost_status, lost_rollup, intact], has_next=True, cursor="p2")
    page["errors"] = [
        {
            "message": "Something went wrong while executing your query.",
            "path": [
                "repository",
                "pullRequests",
                "nodes",
                0,
                "commits",
                "nodes",
                0,
                "commit",
                "status",
            ],
        },
        {
            "message": "timedout",
            "path": [
                "repository",
                "pullRequests",
                "nodes",
                1,
                "commits",
                "nodes",
                0,
                "commit",
                "statusCheckRollup",
                "contexts",
            ],
        },
    ]
    fake = FakeGh([page, _page([_pr(23, statuses=[])])])
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [21, 22, 23]
    by_number = {r["number"]: r for r in records}
    assert by_number[21]["checks_complete"] is False
    assert by_number[22]["checks_complete"] is True
    assert by_number[23]["checks_complete"] is True
    assert len(fake.calls) == 2 and fake.calls[1]["cursor"] == "p2"
    assert "::warning::" in err and "field errors" in err and "#20" in err
    assert "1 PRs left out on field errors" in err


def test_an_error_with_no_path_touches_every_pull_request_on_the_page(
    monkeypatch, capsys, fast
) -> None:
    # An error that cannot be placed on a node may have nulled any field, so
    # every node's readiness is untrusted and the page emits nothing -- but its
    # cursor is still followed, so the older pages are read.
    page = _page([_pr(30, statuses=[]), _pr(31, statuses=[])], has_next=True, cursor="p2")
    page["errors"] = [{"message": "timedout"}]
    records, err, rc = _run(monkeypatch, FakeGh([page, _page([_pr(32, statuses=[])])]), capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [32]
    assert "#30, #31" in err


def test_field_errors_on_a_contexts_follow_up_page_mark_the_evidence_partial(
    monkeypatch, capsys, fast
) -> None:
    pr = _pr(
        13,
        statuses=[],
        checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")],
        total=150,
        has_next=True,
        cursor="c",
    )
    partial = _contexts_page([_check("FAILURE", "2026-09-15T05:59:00Z")], has_next=True, cursor="d")
    partial["errors"] = [{"message": "timedout", "path": ["repository", "object"]}]
    records, err, rc = _run(monkeypatch, FakeGh([_page([pr]), partial]), capsys)
    assert rc == 0
    assert records[0]["checks_complete"] is False
    # The nodes that did arrive still count.
    assert records[0]["newest_failed_check_at"] == "2026-09-15T05:59:00Z"
    assert "PR #13" in err and "field errors" in err


# ---------------------------------------------------------------------------
# Rollup pages past the first, read CONTEXTS_BATCH_SIZE commits a request. A
# request per pull request was the scan's largest cost once nearly half the
# open set ran past 100 contexts, so the batch is what keeps it inside the
# job's limit; reading one commit alone is what a batch falls back to.
# ---------------------------------------------------------------------------


def _oversized(number: int) -> dict[str, Any]:
    """A pull request whose rollup has a second page, at cursor `cur<number>`."""
    return _pr(
        number,
        sha=f"{number:040x}",
        statuses=[],
        checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")],
        total=150,
        has_next=True,
        cursor=f"cur{number}",
    )


def _batch_answer(*commits: dict[str, Any] | None) -> dict[str, Any]:
    """A batch answer: each item the `statusCheckRollup.contexts` of commit `c<i>`, or None."""
    return {
        "data": {
            "repository": {
                f"c{index}": (
                    None if contexts is None else {"statusCheckRollup": {"contexts": contexts}}
                )
                for index, contexts in enumerate(commits)
            }
        }
    }


def _contexts(checks: list[dict[str, Any]], *, has_next: bool = False, cursor=None):
    return {
        "totalCount": 150,
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
        "nodes": checks,
    }


def _failed_at(minute: int) -> str:
    return f"2026-09-15T06:{minute:02d}:00Z"


def test_rollup_pages_past_the_first_are_read_ten_commits_a_request(
    monkeypatch, capsys, fast
) -> None:
    numbers = list(range(100, 112))
    first = _batch_answer(
        *(_contexts([_check("FAILURE", _failed_at(n - 100))]) for n in numbers[:10])
    )
    second = _batch_answer(
        *(_contexts([_check("FAILURE", _failed_at(n - 100))]) for n in numbers[10:])
    )
    fake = FakeGh([_page([_oversized(n) for n in numbers]), first, second])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 3
    for call, batch in ((fake.calls[1], numbers[:10]), (fake.calls[2], numbers[10:])):
        assert f"c{len(batch) - 1}: object(oid: $oid{len(batch) - 1})" in call["query"]
        for index, number in enumerate(batch):
            assert call[f"oid{index}"] == f"{number:040x}"
            assert call[f"after{index}"] == f"cur{number}"
    assert [r["number"] for r in records] == numbers
    for record in records:
        assert record["newest_failed_check_at"] == _failed_at(record["number"] - 100)
        assert record["newest_completed_check_at"] == _failed_at(record["number"] - 100)
        assert record["checks_complete"] is True
    assert "12 context pages in 2 requests" in err


def test_a_commit_with_a_page_left_after_its_batch_is_read_in_the_next_round(
    monkeypatch, capsys, fast
) -> None:
    batch = _batch_answer(
        _contexts([_check("SUCCESS", _failed_at(1))], has_next=True, cursor="more"),
        _contexts([_check("FAILURE", _failed_at(2))]),
    )
    third = _contexts_page([_check("FAILURE", _failed_at(3))])
    fake = FakeGh([_page([_oversized(20), _oversized(21)]), batch, third])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    # The round after the batch has one commit left, which goes alone.
    assert len(fake.calls) == 3
    assert "object(oid: $oid)" in fake.calls[2]["query"]
    assert fake.calls[2]["oid"] == f"{20:040x}"
    assert fake.calls[2]["after"] == "more"
    assert records[0]["newest_failed_check_at"] == _failed_at(3)
    assert records[1]["newest_failed_check_at"] == _failed_at(2)
    assert [r["checks_complete"] for r in records] == [True, True]
    assert "3 context pages in 2 requests" in err


def test_a_batch_that_fails_is_read_one_commit_at_a_time(monkeypatch, capsys, fast) -> None:
    boom = RuntimeError("HTTP 504")
    alone = [_contexts_page([_check("FAILURE", _failed_at(n))]) for n in (4, 5)]
    fake = FakeGh([_page([_oversized(30), _oversized(31)]), boom, boom, boom, *alone])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    # The PR page, three attempts at the batch, then each commit on its own.
    assert len(fake.calls) == 6
    assert [call.get("oid") for call in fake.calls[4:]] == [f"{30:040x}", f"{31:040x}"]
    assert [r["newest_failed_check_at"] for r in records] == [_failed_at(4), _failed_at(5)]
    assert [r["checks_complete"] for r in records] == [True, True]
    assert "check-run page failed" not in err


def test_a_field_error_under_one_commit_marks_only_its_pull_request_partial(
    monkeypatch, capsys, fast
) -> None:
    answer = _batch_answer(
        _contexts([_check("FAILURE", _failed_at(6))]),
        _contexts([_check("FAILURE", _failed_at(7))], has_next=True, cursor="next"),
    )
    answer["errors"] = [
        {"message": "timedout", "path": ["repository", "c1", "statusCheckRollup", "contexts"]}
    ]
    fake = FakeGh([_page([_oversized(40), _oversized(41)]), answer])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 2
    assert [r["checks_complete"] for r in records] == [True, False]
    # The nodes that did arrive still count, and the next page is not asked for.
    assert records[1]["newest_failed_check_at"] == _failed_at(7)
    assert "PR #41" in err and "field errors" in err
    assert "PR #40" not in err


@pytest.mark.parametrize(
    "errors",
    [
        [{"message": "Something went wrong"}],
        [{"message": "timedout", "path": ["repository"]}],
        [{"message": "timedout", "path": ["repository", "c7"]}],
    ],
    ids=["no path", "no commit", "a commit outside the batch"],
)
def test_an_error_no_commit_of_the_batch_owns_reads_each_commit_alone(
    monkeypatch, capsys, fast, errors: list[dict[str, Any]]
) -> None:
    answer = _batch_answer(
        _contexts([_check("FAILURE", _failed_at(8))]),
        _contexts([_check("FAILURE", _failed_at(9))]),
    )
    answer["errors"] = errors
    alone = [_contexts_page([_check("FAILURE", _failed_at(n))]) for n in (10, 11)]
    fake = FakeGh([_page([_oversized(50), _oversized(51)]), answer, *alone])

    records, _, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 4
    # Nothing from the unplaceable answer was folded: the singles' pages decide.
    assert [r["newest_failed_check_at"] for r in records] == [_failed_at(10), _failed_at(11)]
    assert [r["checks_complete"] for r in records] == [True, True]


def test_a_commit_that_resolves_to_nothing_in_a_batch_is_partial(monkeypatch, capsys, fast) -> None:
    # The second head moved between the page and the batch, so its commit is
    # gone: that pull request's pages past the first were never read.
    answer = _batch_answer(_contexts([_check("FAILURE", _failed_at(12))]), None)
    records, _, rc = _run(
        monkeypatch, FakeGh([_page([_oversized(60), _oversized(61)]), answer]), capsys
    )
    assert rc == 0
    assert [r["checks_complete"] for r in records] == [True, False]
    assert records[1]["newest_failed_check_at"] is None


def test_a_batch_of_one_commit_is_the_single_commit_query() -> None:
    """Field for field, so the batch cannot read less than a request per commit did."""

    def normalized(query: str) -> str:
        return " ".join(query.split())

    one = normalized(scan.contexts_batch_query(1))
    for alias, single in (
        ("c0: object(oid: $oid0)", "object(oid: $oid)"),
        ("$oid0: GitObjectID!", "$oid: GitObjectID!"),
        ("$after0", "$after"),
    ):
        one = one.replace(alias, single)
    assert one == normalized(scan.CONTEXTS_PAGE_QUERY)
    three = scan.contexts_batch_query(3)
    for index in range(3):
        assert f"c{index}: object(oid: $oid{index})" in three
        assert f"contexts(first: 100, after: $after{index})" in three
    assert "$oid3" not in three
    assert scan.CONTEXTS_BATCH_SIZE == 10


def test_graphql_errors_in_a_200_body_count_as_a_failed_attempt(monkeypatch, capsys, fast) -> None:
    # No usable `data` at all: a failed attempt, retried at the same size.
    errored = {"errors": [{"message": "Something went wrong while executing your query."}]}
    ok = _page([_pr(2, statuses=[])])
    fake = FakeGh([errored, ok])
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [2]
    assert len(fake.calls) == 2
    assert [call["first"] for call in fake.calls] == ["12", "12"]


def test_a_null_connection_beside_errors_is_a_failed_attempt_not_an_empty_page(
    monkeypatch, capsys, fast
) -> None:
    nulled = {"data": {"repository": {"pullRequests": None}}, "errors": [{"message": "timedout"}]}
    ok = _page([_pr(3, statuses=[])])
    fake = FakeGh([nulled, ok])
    records, _, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [3]
    assert len(fake.calls) == 2


def test_every_page_is_walked_and_the_first_page_sends_no_cursor(monkeypatch, capsys, fast) -> None:
    fake = FakeGh(
        [
            _page([_pr(1, statuses=[])], has_next=True, cursor="c1"),
            _page([_pr(2, statuses=[])], has_next=True, cursor="c2"),
            _page([_pr(3, statuses=[])]),
        ]
    )
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert [r["number"] for r in records] == [1, 2, 3]
    assert "cursor" not in fake.calls[0]
    assert fake.calls[1]["cursor"] == "c1" and fake.calls[2]["cursor"] == "c2"
    assert "3 pull requests, 3 GraphQL pages" in err


def test_the_newest_review_is_taken_across_the_timeline_window(monkeypatch, capsys, fast) -> None:
    # A review sits in the timeline where it was STARTED, so the newest stamp can
    # be an earlier node; a draft review has no submission time and is ignored.
    assert "timelineItems(last: 10," in scan.PR_PAGE_QUERY
    assert "itemTypes: [PULL_REQUEST_REVIEW, REVIEW_DISMISSED_EVENT]" in scan.PR_PAGE_QUERY
    pr = _pr(40, statuses=[])
    pr["timelineItems"] = {
        "nodes": [
            {"__typename": "PullRequestReview", "submittedAt": "2026-09-15T06:00:00Z"},
            {"__typename": "ReviewDismissedEvent", "createdAt": "2026-09-15T05:30:00Z"},
            {"__typename": "PullRequestReview", "submittedAt": None},
        ]
    }
    unreviewed = _pr(41, statuses=[])
    records, _, rc = _run(monkeypatch, FakeGh([_page([pr, unreviewed])]), capsys)
    assert rc == 0
    by_number = {r["number"]: r for r in records}
    assert by_number[40]["newest_review_at"] == "2026-09-15T06:00:00Z"
    assert by_number[41]["newest_review_at"] is None


def test_a_nulled_review_timeline_is_partial_evidence_not_a_dropped_pr(
    monkeypatch, capsys, fast
) -> None:
    # A timeline error must not cost the pull request its check evidence: it is
    # emitted, with whatever check evidence was read.
    pr = _pr(50, statuses=[], checks=[_check("SUCCESS", "2026-09-15T05:00:00Z")])
    pr["timelineItems"] = None
    page = _page([pr])
    page["errors"] = [
        {
            "message": "timedout",
            "path": ["repository", "pullRequests", "nodes", 0, "timelineItems"],
        }
    ]
    records, _, rc = _run(monkeypatch, FakeGh([page]), capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [50]
    assert "reviews_complete" not in records[0]
    assert records[0]["checks_complete"] is True
    assert records[0]["newest_review_at"] is None
    assert records[0]["newest_completed_check_at"] == "2026-09-15T05:00:00Z"


def test_the_workflow_runs_this_script_from_a_sparse_checkout() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["sweep"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    # The scan script, the withheld-verdict republisher, the stranded fork
    # lane re-runner (which loads the republisher), and the disposition gate
    # the republisher shells out to plus the sibling modules pr_status.py and
    # its owners load. All are required at run time, so a dropped
    # entry here is a run-time ImportError the sweep would only hit in
    # production.
    sparse = {
        line.strip()
        for line in str(checkout["with"]["sparse-checkout"]).splitlines()
        if line.strip()
    }
    assert sparse == {
        ".github/scripts/readiness_sweep_scan.py",
        ".github/scripts/republish_withheld_verdict.py",
        ".github/scripts/rerun_stranded_fork_lanes.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pr_status.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_contract.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_fences.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_pushes.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_rounds.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/green_age.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_tool_argv.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_bounded_run.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pr_status_issue_links.py",
        "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pr_status_verdict.py",
    }
    assert checkout["with"]["sparse-checkout-cone-mode"] is False
    assert checkout["with"]["persist-credentials"] is False
    run = "\n".join(str(s.get("run", "")) for s in steps)
    # Comments may name the old shape; the assertions are on code lines only.
    code = "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))
    assert "python3 .github/scripts/readiness_sweep_scan.py" in code
    # The per-PR REST reads are gone; only the comment read (mode 5) and the
    # dispatch remain as `gh` calls.
    assert "commits/$sha/statuses" not in code
    assert "commits/$sha/check-runs" not in code
    assert "gh pr list" not in code
    assert "issues/$pr_number/comments" in code
    assert "gh workflow run pr-readiness.yml" in code
    # The withheld-verdict recovery re-runs the owing lane via the republisher,
    # not by dispatching the aggregator.
    assert "python3 .github/scripts/republish_withheld_verdict.py" in code


# ── The two optional fields, and what a record says when they were not read ──


def _with_fields(pr: dict[str, Any], *, description: Any, comments: Any) -> dict[str, Any]:
    for context in pr["commits"]["nodes"][0]["commit"]["status"]["contexts"]:
        context["description"] = description
    pr["comments"] = comments
    return pr


def _verdict(state: str = "PENDING") -> list[dict[str, str]]:
    return [{"context": "PR Readiness", "state": state, "createdAt": "2026-09-15T05:00:00Z"}]


def test_the_plain_query_is_the_full_one_minus_the_two_fragments() -> None:
    # Derived, not restated: removing exactly the two fragments from the full
    # query must give the plain one, so the fallback cannot ask for less.
    assert scan.COMMENTS_FRAGMENT in scan.PR_PAGE_QUERY
    assert "contexts { context state createdAt description }" in scan.PR_PAGE_QUERY
    stripped = scan.PR_PAGE_QUERY.replace(scan.COMMENTS_FRAGMENT, "").replace(
        "createdAt description }", "createdAt }"
    )
    assert stripped == scan.PR_PAGE_QUERY_PLAIN
    assert "description" not in scan.PR_PAGE_QUERY_PLAIN
    assert "comments(" not in scan.PR_PAGE_QUERY_PLAIN
    # The newest CHANGE to any issue comment: one node, ordered by update time.
    assert "comments(first: 1, orderBy: {field: UPDATED_AT, direction: DESC})" in (
        scan.COMMENTS_FRAGMENT
    )


def test_a_record_carries_the_description_and_the_newest_comment(monkeypatch, capsys, fast) -> None:
    pr = _with_fields(
        _pr(60, statuses=_verdict()),
        description="[read-failed] could not be evaluated",
        comments={"nodes": [{"updatedAt": "2026-09-15T06:00:00Z"}]},
    )
    # The comment changed after the verdict, so the scan also reads the
    # comments for a disposition record: here an ordinary one, and no more.
    dispositions = _dispositions_answer(_newest_first(_comment("2026-09-15T06:00:00Z")))
    records, _err, _rc = _run(monkeypatch, FakeGh([_page([pr]), dispositions]), capsys)
    assert records[0]["readiness"]["description"] == "[read-failed] could not be evaluated"
    assert records[0]["comments_read"] is True
    assert records[0]["newest_comment_at"] == "2026-09-15T06:00:00Z"
    assert records[0]["dispositions_read"] is True
    assert records[0]["newest_disposition_at"] is None


def test_an_answered_null_is_an_answer(monkeypatch, capsys, fast) -> None:
    # A status with no description and a pull request with no comment were both
    # READ: the description is the empty string, and there is no comment time.
    pr = _with_fields(_pr(61, statuses=_verdict()), description=None, comments={"nodes": []})
    records, _err, _rc = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    assert records[0]["readiness"]["description"] == ""
    assert records[0]["comments_read"] is True
    assert records[0]["newest_comment_at"] is None


@pytest.mark.parametrize(
    "comments",
    [None, {}, {"nodes": None}, {"nodes": [{}]}, {"nodes": [{"updatedAt": None}]}, "x"],
)
def test_a_comments_connection_that_is_not_an_answer_is_not_read(
    monkeypatch, capsys, fast, comments
) -> None:
    pr = _with_fields(_pr(62, statuses=_verdict()), description="d", comments=comments)
    records, _err, _rc = _run(monkeypatch, FakeGh([_page([pr])]), capsys)
    assert records[0]["comments_read"] is False
    assert records[0]["newest_comment_at"] is None


def test_an_answer_without_the_fields_says_neither_was_read(monkeypatch, capsys, fast) -> None:
    # The shape the plain query gets: no `description` key, no `comments` key.
    records, _err, _rc = _run(monkeypatch, FakeGh([_page([_pr(63, statuses=_verdict())])]), capsys)
    assert "description" not in records[0]["readiness"]
    assert records[0]["comments_read"] is False


def test_a_field_error_under_comments_keeps_the_pull_request(monkeypatch, capsys, fast) -> None:
    # Not the status and not the rollup: the record is emitted, its checks are
    # complete, and only the comment answer is withdrawn.
    pr = _with_fields(_pr(64, statuses=_verdict()), description="d", comments=None)
    page = _page([pr])
    page["errors"] = [
        {
            "message": "Something went wrong while executing your query.",
            "path": ["repository", "pullRequests", "nodes", 0, "comments"],
        }
    ]
    records, err, rc = _run(monkeypatch, FakeGh([page]), capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [64]
    assert records[0]["comments_read"] is False
    assert records[0]["checks_complete"] is True
    assert records[0]["readiness"]["description"] == "d"
    assert "Left out, readiness status unreadable: none" in err


def test_a_page_the_full_query_cannot_get_is_scanned_without_the_fields(
    monkeypatch, capsys, fast
) -> None:
    # The full query fails its three attempts; the plain one answers. Every
    # later page is asked plainly too, and every record says "not read", so the
    # sweep makes its REST reads and skips none.
    boom = RuntimeError("gh: Field 'description' doesn't exist on type 'StatusContext'")
    fake = FakeGh(
        [
            boom,
            boom,
            boom,
            _page([_pr(70, statuses=_verdict())], has_next=True, cursor="p2"),
            _page([_pr(71, statuses=_verdict())]),
        ]
    )
    records, err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert [r["number"] for r in records] == [70, 71]
    assert [call["query"] == scan.PR_PAGE_QUERY_PLAIN for call in fake.calls] == [
        False,
        False,
        False,
        True,
        True,
    ]
    assert [call["first"] for call in fake.calls] == ["12"] * 5
    assert all(r["comments_read"] is False for r in records)
    assert all("description" not in r["readiness"] for r in records)
    assert "answered without them" in err
    assert "0 page-size reductions (ending at 12)" in err
    assert "2 pages without the description and comment fields" in err


# ---------------------------------------------------------------------------
# The disposition read, answered by the scan. The sweep looks for a disposition
# record changed after a terminal verdict, and over REST that was one paginated
# read per pull request per tick. The scan reads the most recently updated
# comments of exactly the pull requests whose newest comment is newer than the
# verdict, DISPOSITION_BATCH_SIZE a request, and answers only when it read far
# enough to decide; anything else leaves the REST read to the sweep.
# ---------------------------------------------------------------------------

VERDICT_AT = "2026-09-15T05:00:00Z"
# The prefix a disposition record's body starts with, written out because the
# parametrized cases below are built at collection time.
MARKER = "<!-- ai-review-disposition "


def _comment(at: Any, body: Any = "bot summary") -> dict[str, Any]:
    return {"updatedAt": at, "body": body}


def _record(at: str) -> dict[str, Any]:
    return _comment(at, MARKER + "target=gpt head=abc1234 -->\nruling")


def _newest_first(*comments: dict[str, Any], more: bool = False) -> dict[str, Any]:
    return {"pageInfo": {"hasNextPage": more}, "nodes": list(comments)}


def _dispositions_answer(*connections: dict[str, Any] | None) -> dict[str, Any]:
    """A batch answer: each item the `comments` of pull request `p<i>`, or None."""
    return {
        "data": {
            "repository": {
                f"p{index}": None if connection is None else {"comments": connection}
                for index, connection in enumerate(connections)
            }
        }
    }


def _commented(number: int, newest: str = "2026-09-15T06:00:00Z") -> dict[str, Any]:
    """A pull request with a failure verdict at VERDICT_AT whose newest comment changed at `newest`."""
    return _with_fields(
        _pr(number, statuses=_verdict("FAILURE")),
        description="",
        comments={"nodes": [{"updatedAt": newest}]},
    )


def test_disposition_records_are_read_twenty_pull_requests_a_request(
    monkeypatch, capsys, fast
) -> None:
    numbers = list(range(200, 225))
    answers = [
        _dispositions_answer(*(_newest_first(_record(_failed_at(n - 200))) for n in chunk))
        for chunk in (numbers[:20], numbers[20:])
    ]
    fake = FakeGh([_page([_commented(n) for n in numbers]), *answers])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 3
    for call, chunk in ((fake.calls[1], numbers[:20]), (fake.calls[2], numbers[20:])):
        assert "pullRequest(number: $n0)" in call["query"]
        assert [call[f"n{index}"] for index in range(len(chunk))] == [str(n) for n in chunk]
        assert f"n{len(chunk)}" not in call
    assert [r["number"] for r in records] == numbers
    for record in records:
        assert record["dispositions_read"] is True
        assert record["newest_disposition_at"] == _failed_at(record["number"] - 200)
    assert "25 of 25 disposition reads answered in 2 requests" in err


def test_only_a_pull_request_whose_comments_changed_after_its_verdict_is_read(
    monkeypatch, capsys, fast
) -> None:
    older = _commented(80, newest="2026-09-15T04:00:00Z")
    same_second = _commented(81, newest=VERDICT_AT)
    no_verdict = _with_fields(
        _pr(82, statuses=[]), description="", comments={"nodes": [{"updatedAt": _failed_at(1)}]}
    )
    unread = _with_fields(_pr(83, statuses=_verdict("FAILURE")), description="", comments=None)
    newer = _commented(84)
    answer = _dispositions_answer(_newest_first(_record(_failed_at(2))))
    fake = FakeGh([_page([older, same_second, no_verdict, unread, newer]), answer])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 2
    assert fake.calls[1]["n0"] == "84" and "n1" not in fake.calls[1]
    assert [r["dispositions_read"] for r in records] == [False, False, False, False, True]
    assert records[4]["newest_disposition_at"] == _failed_at(2)
    assert "1 of 1 disposition reads answered in 1 requests" in err


@pytest.mark.parametrize(
    ("comments", "more", "read", "newest"),
    [
        # Newest-updated first: the first record met is the newest one.
        (
            [_comment(_failed_at(9)), _record(_failed_at(8)), _record(_failed_at(7))],
            False,
            True,
            _failed_at(8),
        ),
        # A comment no newer than the verdict ends the search: no record changed after it.
        ([_comment(_failed_at(9)), _record("2026-09-15T04:00:00Z")], True, True, None),
        ([_record(VERDICT_AT)], True, True, None),
        ([_comment(_failed_at(9))], False, True, None),
        ([], False, True, None),
        # Every comment read is newer and none is a record, with more behind them.
        ([_comment(_failed_at(m)) for m in range(10)], True, False, None),
        # A comment that is not an answer about itself.
        ([_comment(_failed_at(9), body=None)], False, False, None),
        ([_comment("not-a-timestamp")], False, False, None),
        ([_comment(None)], False, False, None),
    ],
    ids=[
        "the newest record",
        "an older record",
        "a record in the verdict's second",
        "no record",
        "no comment",
        "out of comments",
        "no body",
        "a bad timestamp",
        "no timestamp",
    ],
)
def test_the_newest_record_after_the_verdict_is_the_answer(
    monkeypatch, capsys, fast, comments, more: bool, read: bool, newest: str | None
) -> None:
    answer = _dispositions_answer(_newest_first(*comments, more=more))
    records, _err, rc = _run(monkeypatch, FakeGh([_page([_commented(90)]), answer]), capsys)
    assert rc == 0
    assert records[0]["dispositions_read"] is read
    assert records[0]["newest_disposition_at"] == newest


def test_a_failed_disposition_request_leaves_its_pull_requests_to_the_rest_read(
    monkeypatch, capsys, fast
) -> None:
    boom = RuntimeError("gh: HTTP 504")
    fake = FakeGh([_page([_commented(91), _commented(92)]), boom, boom, boom])

    records, err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert len(fake.calls) == 4
    assert [r["dispositions_read"] for r in records] == [False, False]
    assert "disposition records of 2 pull requests could not be read" in err
    assert "0 of 2 disposition reads answered in 0 requests" in err


def test_a_field_error_under_one_pull_request_leaves_only_it_unread(
    monkeypatch, capsys, fast
) -> None:
    answer = _dispositions_answer(
        _newest_first(_record(_failed_at(3))), _newest_first(_record(_failed_at(4)))
    )
    answer["errors"] = [{"message": "timedout", "path": ["repository", "p1", "comments"]}]
    fake = FakeGh([_page([_commented(93), _commented(94)]), answer])

    records, _err, rc = _run(monkeypatch, fake, capsys)

    assert rc == 0
    assert [r["dispositions_read"] for r in records] == [True, False]
    assert records[0]["newest_disposition_at"] == _failed_at(3)
    assert records[1]["newest_disposition_at"] is None


@pytest.mark.parametrize(
    "errors",
    [
        [{"message": "Something went wrong"}],
        [{"message": "timedout", "path": ["repository", "c0"]}],
        [{"message": "timedout", "path": ["repository", "p5"]}],
    ],
    ids=["no path", "another batch's alias", "a pull request outside the batch"],
)
def test_an_error_no_pull_request_of_the_batch_owns_leaves_the_batch_unread(
    monkeypatch, capsys, fast, errors: list[dict[str, Any]]
) -> None:
    answer = _dispositions_answer(
        _newest_first(_record(_failed_at(5))), _newest_first(_record(_failed_at(6)))
    )
    answer["errors"] = errors
    records, err, rc = _run(
        monkeypatch, FakeGh([_page([_commented(95), _commented(96)]), answer]), capsys
    )
    assert rc == 0
    assert [r["dispositions_read"] for r in records] == [False, False]
    assert "could not be read" in err


def test_the_disposition_read_asks_for_the_newest_updated_comments_and_their_bodies() -> None:
    query = " ".join(scan.dispositions_batch_query(2).split())
    for index in range(2):
        assert f"p{index}: pullRequest(number: $n{index})" in query
        assert f"$n{index}: Int!" in query
    assert "$n2" not in query
    assert (
        f"comments(first: {scan.DISPOSITION_COMMENTS}, "
        "orderBy: {field: UPDATED_AT, direction: DESC})"
    ) in query
    assert "pageInfo { hasNextPage } nodes { updatedAt body }" in query
    assert scan.DISPOSITION_BATCH_SIZE == 20


def test_the_disposition_marker_is_the_workflows_own_literal() -> None:
    # The sweep's REST read selects records by this prefix, and the scan's
    # answer must select exactly the same comments.
    text = WORKFLOW.read_text(encoding="utf-8")
    literals = set(re.findall(r'startswith\("(<!-- ai-review-disposition [^"]*)"\)', text))
    assert literals == {scan.DISPOSITION_MARKER} == {MARKER}


def test_the_scan_orders_by_creation_so_an_update_mid_scan_moves_no_pull_request() -> None:
    # Ordered by UPDATED_AT, a pull request updated during the walk jumps ahead
    # of the cursor and is not read in that scan (1-2 a scan, measured). The
    # creation time never changes, so every open pull request at the start of the
    # walk is read exactly once.
    assert "orderBy: {field: CREATED_AT, direction: DESC}" in scan.PR_PAGE_QUERY
    assert "UPDATED_AT, direction: DESC})" not in scan.PR_PAGE_QUERY.split("comments(")[0]


def test_each_page_is_written_before_the_next_page_is_asked(monkeypatch, capsys, fast) -> None:
    events: list[str] = []
    fake = FakeGh(
        [
            _page([_pr(1, statuses=[])], has_next=True, cursor="c1"),
            _page([_pr(2, statuses=[])], has_next=True, cursor="c2"),
            _page([_pr(3, statuses=[])]),
        ]
    )

    def asked(argv, **kwargs):
        events.append("ask")
        return fake(argv, **kwargs)

    real_print = print

    def written(*args, **kwargs):
        if kwargs.get("file") is None and args and str(args[0]).startswith("{"):
            events.append("row")
        real_print(*args, **kwargs)

    monkeypatch.setattr(scan, "print", written, raising=False)
    monkeypatch.setattr(scan.subprocess, "run", asked)
    rc = scan.main(["--repo", "acme/widgets", "--status-context", "PR Readiness"])
    out, _err = capsys.readouterr()
    assert rc == 0
    assert events == ["ask", "row", "ask", "row", "ask", "row"]
    assert [json.loads(line)["number"] for line in out.splitlines() if line.strip()] == [1, 2, 3]


def test_a_row_waiting_for_its_disposition_read_is_still_written_once(
    monkeypatch, capsys, fast
) -> None:
    # PR 1's comments changed after its verdict, so its record waits for the
    # batched disposition read; PR 2 needs none and is written with its page.
    fake = FakeGh(
        [
            _page([_commented(1)], has_next=True, cursor="c1"),
            _page([_pr(2, statuses=[])]),
            _dispositions_answer(_newest_first(_comment("2026-09-15T06:00:00Z"))),
        ]
    )
    records, _err, rc = _run(monkeypatch, fake, capsys)
    assert rc == 0
    assert sorted(r["number"] for r in records) == [1, 2]
    assert [r["number"] for r in records] == [2, 1]

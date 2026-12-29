"""The readiness gates retry a failed GitHub read before they give up.

``pr_status.py --supersession-gate`` and ``--disposition-gate`` are what PR
Readiness reads to decide whether a head is ready. Either one turns a single
failed read into UNKNOWN, which holds the required status pending until the sweep
recomputes it. GitHub answers a GraphQL read with HTTP 504 often enough under load
to do that on a healthy pull request, so the gates retry by the rules
pr-readiness.yml's ``gh_retry`` applies to its shell reads: three attempts, 2 s
then 4 s apart, and no retry for a permanent HTTP 4xx or the exhausted primary
rate limit.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import ModuleType

import pytest
from skill_script_helpers import load_skill_script

ROOT = Path(__file__).resolve().parents[1]
STATUS = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "pr_status.py"
)

HEAD = "c" * 40
OTHER_HEAD = "d" * 40
GATEWAY_TIMEOUT = (1, "<!DOCTYPE html><title>Unicorn!</title>", "gh: HTTP 504")


class _RecordedSleep:
    """The module's ``time`` binding, with ``sleep`` recorded instead of slept."""

    def __init__(self) -> None:
        self.pauses: list[float] = []

    def __getattr__(self, name: str):
        return getattr(time, name)

    def sleep(self, secs: float) -> None:
        self.pauses.append(secs)


def _status() -> tuple[ModuleType, _RecordedSleep]:
    status = load_skill_script("gate_read_retry_status", STATUS)
    clock = _RecordedSleep()
    status.time = clock
    return status, clock


def _lane_comment(key: str, lane: str, node: str, cid: int) -> dict:
    return {
        "id": cid,
        "node_id": node,
        "user": {"type": "Bot", "login": "github-actions[bot]"},
        "body": "<!-- {} -->\n## Review\n\nNo findings.\n[{}-REVIEWED] {}\n".format(
            key, lane, HEAD
        ),
    }


def _disposition_record() -> dict:
    return {
        "id": 903,
        "user": {"type": "User", "login": "alice"},
        "body": "<!-- ai-review-disposition target=gpt head={} -->\n> Rebutted: not a defect".format(
            HEAD
        ),
    }


def _kind(args: list[str]) -> str:
    if args[:3] == ["gh", "api", "graphql"]:
        query = next(a for a in args if a.startswith("query="))
        return "history" if "diff" in query else "count"
    if args[:2] == ["gh", "api"] and "/collaborators/" in args[2]:
        return "permission"
    if args[:2] == ["gh", "api"] and "/issues/" in args[2] and "/comments" in args[2]:
        return "comments"
    raise AssertionError("unexpected command: {}".format(args))


class _GitHub:
    """Answers every read the two gates make, failing the first attempt of some.

    Each lane slot has held two bodies (an earlier head's verdict, then this head's),
    so the supersession gate pays for the body-bearing history read on every lane.
    ``fail_first`` names the kinds of read whose FIRST attempt fails, once per
    distinct command, so two lanes' history reads each fail once.
    """

    def __init__(self, fail_first=(), failure=GATEWAY_TIMEOUT, always_fail=()) -> None:
        self.fail_first = set(fail_first)
        self.always_fail = set(always_fail)
        self.failure = failure
        self.failed_once: set = set()
        self.calls: list[str] = []
        self.commands: list[tuple] = []
        self.comments = [
            _lane_comment("codex-ai-review", "GPT", "IC_gpt", 901),
            _lane_comment("design-review", "DESIGN", "IC_design", 902),
            _disposition_record(),
        ]

    def __call__(self, args: list[str], timeout=None) -> tuple[int, str, str]:
        kind = _kind(args)
        self.calls.append(kind)
        key = tuple(args)
        self.commands.append(key)
        if kind in self.always_fail:
            return self.failure
        if kind in self.fail_first and key not in self.failed_once:
            self.failed_once.add(key)
            return self.failure
        if kind == "comments":
            return 0, json.dumps(self.comments), ""
        if kind == "permission":
            return 0, json.dumps({"permission": "write"}), ""
        if kind == "count":
            return 0, json.dumps({"data": {"node": {"userContentEdits": {"totalCount": 2}}}}), ""
        node = args[args.index("-F") + 1].split("=", 1)[1]
        lane_body = next(c["body"] for c in self.comments if c.get("node_id") == node)
        edits = {
            "totalCount": 2,
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [
                {"editedAt": "2026-11-29T12:00:00Z", "diff": lane_body},
                {"editedAt": "2026-11-29T11:00:00Z", "diff": lane_body.replace(HEAD, OTHER_HEAD)},
            ],
        }
        return 0, json.dumps({"data": {"node": {"userContentEdits": edits}}}), ""


def _gate(status: ModuleType, mode: str, capsys) -> dict:
    argv = ["pr_status.py", mode, "--repo", "o/r", "--pr", "7", "--head", HEAD]
    assert status.main(argv) == 0
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def _supersession(status: ModuleType, github: _GitHub, capsys) -> dict:
    status.bounded_run = github
    return _gate(status, "--supersession-gate", capsys)


def _disposition(status: ModuleType, github: _GitHub, capsys) -> dict:
    status.run = github
    return _gate(status, "--disposition-gate", capsys)


@pytest.mark.parametrize("kind", ["comments", "count", "history"])
def test_one_failed_read_does_not_make_the_supersession_gate_unknown(kind, capsys) -> None:
    """The shape PR Readiness hit: one lane's history read answered HTTP 504."""
    status, clock = _status()
    github = _GitHub(fail_first={kind})

    report = _supersession(status, github, capsys)

    assert report["ok"] is True, report
    assert report["lanes_seen"] == 2, report
    assert github.failed_once, "the injected failure was never reached"
    assert set(clock.pauses) == {2}, clock.pauses


@pytest.mark.parametrize("kind", ["comments", "permission"])
def test_one_failed_read_does_not_make_the_disposition_gate_unknown(kind, capsys) -> None:
    status, clock = _status()
    github = _GitHub(fail_first={kind})

    report = _disposition(status, github, capsys)

    assert report["ok"] is True, report
    assert report["records"] == 1, report
    assert github.failed_once, "the injected failure was never reached"
    assert clock.pauses == [2], clock.pauses


@pytest.mark.parametrize("mode", ["--supersession-gate", "--disposition-gate"])
def test_every_read_a_gate_makes_survives_one_transient_failure(mode, capsys) -> None:
    """Fails the first attempt of EVERY call, so a read added without the retry fails here."""
    status, _clock = _status()
    github = _GitHub(fail_first={"comments", "count", "history", "permission"})
    status.bounded_run = status.run = github

    report = _gate(status, mode, capsys)

    assert report["ok"] is True, report
    # Each distinct read was asked exactly twice: the failed attempt and its retry.
    assert github.commands, "the gate made no read"
    assert all(github.commands.count(c) == 2 for c in github.commands), github.calls


def test_a_failure_that_outlasts_the_retries_is_still_unknown(capsys) -> None:
    """The retry is bounded and the gate still fails closed when it runs out."""
    status, clock = _status()
    github = _GitHub(always_fail={"history"})

    report = _supersession(status, github, capsys)

    assert report["ok"] is False, report
    assert "history not read" in report["error"], report
    assert github.calls.count("history") == 3, github.calls
    assert clock.pauses == [2, 4], clock.pauses


@pytest.mark.parametrize(
    "failure",
    [
        (1, "", "gh: HTTP 504"),
        (1, "", "gh: Server Error (HTTP 500)"),
        (1, "", "gh: Too Many Requests (HTTP 429)"),
        (1, "", "gh: You have exceeded a secondary rate limit (HTTP 403)"),
        (1, "", "gh: You have triggered an abuse detection mechanism (HTTP 403)"),
        (124, "", "gh: no answer within 20s"),
        (1, "", ""),
    ],
)
def test_a_transient_failure_is_retried_twice(failure) -> None:
    status, clock = _status()
    attempts = []

    def runner(args):
        attempts.append(args)
        return failure

    assert status.retrying_gate_reads(runner)(["gh", "api", "x"]) == failure
    assert len(attempts) == 3
    assert clock.pauses == [2, 4]


@pytest.mark.parametrize(
    "stderr",
    [
        "gh: Not Found (HTTP 404)",
        "gh: alice is not a user (HTTP 404)",
        "gh: Resource not accessible by integration (HTTP 403)",
        "gh: API rate limit exceeded for installation ID 1 (HTTP 403)",
        "gh: API rate limit exceeded for user ID 1.",
    ],
)
def test_a_final_failure_is_answered_on_the_first_attempt(stderr) -> None:
    """A permanent 4xx cannot change, and the primary limit refills hourly."""
    status, clock = _status()
    attempts = []

    def runner(args):
        attempts.append(args)
        return 1, "", stderr

    assert status.retrying_gate_reads(runner)(["gh", "api", "x"]) == (1, "", stderr)
    assert len(attempts) == 1
    assert clock.pauses == []


def test_a_definitive_non_writer_is_read_once_and_dropped(capsys) -> None:
    """A 404 on the permission read means "not a collaborator": no retry, no UNKNOWN."""
    status, clock = _status()
    github = _GitHub(always_fail={"permission"}, failure=(1, "", "gh: Not Found (HTTP 404)"))

    report = _disposition(status, github, capsys)

    assert report["ok"] is True, report
    assert report["records"] == 0 and report["unverified"] == 1, report
    assert github.calls.count("permission") == 1, github.calls
    assert clock.pauses == []


def test_no_retry_starts_past_the_gate_deadline() -> None:
    """The supersession gate promises an answer within its budget plus one call."""
    status, clock = _status()
    attempts = []

    def runner(args):
        attempts.append(args)
        return GATEWAY_TIMEOUT

    # A deadline already in the past: the first attempt is the caller's, and no
    # retry may follow it.
    read = status.retrying_gate_reads(runner, deadline=0.0)

    assert read(["gh", "api", "graphql"]) == GATEWAY_TIMEOUT
    assert len(attempts) == 1
    assert clock.pauses == []


def test_a_success_is_returned_without_a_second_call() -> None:
    status, clock = _status()
    attempts = []

    def runner(args):
        attempts.append(args)
        return 0, "[]", ""

    assert status.retrying_gate_reads(runner)(["gh", "api", "x"]) == (0, "[]", "")
    assert len(attempts) == 1
    assert clock.pauses == []

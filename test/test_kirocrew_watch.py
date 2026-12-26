"""``kirocrew_watch.watch.Watch``: what one ``events/poll`` answers, with a fake read.

The read is the injected probe, so no ``gh`` runs. Each case is a client's view:
it polls with the cursor it got and sees what changed once, polls again with an
older cursor (as after a restart) and sees the same occurrence with the same id,
and never reads a failed read as "no change".
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from kiro_crew.monitoring.github_workflow_run import GitHubWorkflowRunProbeResult
from kiro_crew.monitoring.models import (
    MonitorObservation,
    MonitorObservationStatus,
    MonitorProbeResult,
    ProviderErrorKind,
)
from kiro_crew.monitoring.pull_request import PullRequestProbeResult, provider_error_result
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kirocrew_watch.watch import (
    ALREADY_ENDED,
    FORBIDDEN,
    INVALID_PARAMS,
    NOT_FOUND,
    PR_CHANGED,
    PR_ENDED,
    PROVIDER_ERROR,
    RUN_COMPLETED,
    UNSUPPORTED,
    Watch,
    WatchError,
)

PR = "https://github.com/acme/app/pull/7"
EXTRA = "https://github.com/acme/app/pull/8"
RUN = "https://github.com/acme/app/actions/runs/42"
NOW = 1_800_000_000.0


def pr_result(
    fingerprint: str,
    *,
    state: str = "open",
    failed: Sequence[str] = (),
    passed: Sequence[str] = ("build",),
    pending: Sequence[str] = (),
    unknown: Sequence[str] = (),
    target: str = PR,
    supplemental: ProviderErrorKind | None = None,
    checks_complete: bool = True,
    ended_at: str = "",
) -> MonitorProbeResult:
    canonical: dict[str, object] = {
        "blocking_review": "none",
        "checks": {
            "failed": list(failed),
            "passed": list(passed),
            "pending": list(pending),
            "unknown": list(unknown),
        },
        "checks_complete": checks_complete,
        "draft": False,
        "head_revision": "abc123",
        "kind": "github_pull_request",
        "mergeability": "mergeable",
        "review_decision": "approved",
        "review_threads_complete": True,
        "state": state,
        "target": target,
        "unresolved_review_threads": 0,
    }
    return PullRequestProbeResult(
        response=None,
        canonical=canonical,
        observation=MonitorObservation(
            fingerprint,
            MonitorObservationStatus.PENDING,
            supplemental_provider_error=supplemental,
        ),
        ended_at=ended_at,
    )


def run_result(status: str, conclusion: str = "", completed_at: str = "") -> MonitorProbeResult:
    return GitHubWorkflowRunProbeResult(
        response=None,
        completed_at=completed_at,
        canonical={
            "conclusion": conclusion,
            "event": "push",
            "head_revision": "abc123",
            "kind": "github_workflow_run",
            "status": status,
            "target": "github.com/acme/app/actions/runs/42",
            "workflow_name": "CI",
        },
        observation=MonitorObservation(
            f"{status}:{conclusion}",
            (
                MonitorObservationStatus.SUCCESS
                if status == "completed"
                else MonitorObservationStatus.PENDING
            ),
            reason_code="run_succeeded" if status == "completed" else "run_in_progress",
        ),
    )


class FakeRead:
    """Answers each subject from ``now``; counts the reads."""

    def __init__(self) -> None:
        self.now: dict[str, MonitorProbeResult] = {}
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    async def __call__(
        self, kind: str, subjects: Sequence[str]
    ) -> Mapping[str, MonitorProbeResult]:
        self.calls.append((kind, tuple(subjects)))
        return {s: self.now[s] for s in subjects if s in self.now}


def make(read: FakeRead, **kwargs: Any) -> Watch:
    return Watch(read, clock=lambda: NOW, **kwargs)


def poll(
    watch: Watch, name: str, args: dict[str, Any], cursor: str | None, **kw: Any
) -> dict[str, Any]:
    return asyncio.run(
        asyncio.wait_for(watch.poll(name, args, cursor, **kw), FALLBACK_TIMEOUT_SECS)
    )


def refused(watch: Watch, name: object, args: object, cursor: object = None) -> WatchError:
    with pytest.raises(WatchError) as caught:
        asyncio.run(asyncio.wait_for(watch.poll(name, args, cursor), FALLBACK_TIMEOUT_SECS))
    return caught.value


def test_list_offers_three_poll_events_each_with_an_input_schema() -> None:
    listed = Watch.list_events()["events"]
    assert [e["name"] for e in listed] == [PR_CHANGED, PR_ENDED, RUN_COMPLETED]
    for event in listed:
        assert event["delivery"] == ["poll"]
        assert event["inputSchema"]["type"] == "object"
        assert event["inputSchema"]["required"] == ["url"]
        assert event["inputSchema"]["additionalProperties"] is False


def test_a_change_comes_once_and_again_from_an_older_cursor() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    first = poll(watch, PR_CHANGED, {"url": PR}, None)
    assert first["events"] == []  # null cursor: start from now
    assert first["nextPollMs"] == 300_000
    quiet = poll(watch, PR_CHANGED, {"url": PR}, first["cursor"])
    assert quiet["events"] == [] and quiet["cursor"] == first["cursor"]

    read.now[PR] = pr_result("b", failed=["lint"])
    changed = poll(watch, PR_CHANGED, {"url": PR}, first["cursor"])
    [event] = changed["events"]
    assert event["name"] == PR_CHANGED
    assert event["data"]["change"] == "facts"
    assert event["data"]["previous_fingerprint"] != event["data"]["fingerprint"]
    assert event["data"]["facts"]["checks"] == {
        "failed": 1,
        "passed": 1,
        "pending": 0,
        "unknown": 0,
    }
    assert event["data"]["facts"]["failed_checks"] == ["lint"]
    # The client saved the new cursor: the same state is no change.
    assert poll(watch, PR_CHANGED, {"url": PR}, changed["cursor"])["events"] == []
    # It restarted before saving it: the old cursor gives the same occurrence.
    again = poll(watch, PR_CHANGED, {"url": PR}, first["cursor"])
    assert again["events"] == [event]
    assert again["cursor"] == changed["cursor"]


def test_a_change_back_to_an_earlier_value_gets_a_new_event_id() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    ids = []
    for fingerprint in ("b", "a", "b"):
        read.now[PR] = pr_result(fingerprint)
        answer = poll(watch, PR_CHANGED, {"url": PR}, cursor)
        ids.append(answer["events"][0]["eventId"])
        cursor = answer["cursor"]
    assert len(set(ids)) == 3


@pytest.mark.parametrize(
    "kind",
    [
        ProviderErrorKind.RATE_LIMITED,
        ProviderErrorKind.TRANSIENT,
        ProviderErrorKind.AUTHORIZATION,
        ProviderErrorKind.NOT_FOUND,
    ],
)
def test_a_failed_read_is_an_error_never_no_change(kind: ProviderErrorKind) -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    read.now[PR] = provider_error_result(kind, "provider_x")
    error = refused(watch, PR_CHANGED, {"url": PR}, cursor)
    # Access the reader lacks ends a poll subscription with Forbidden (SEP-3415).
    assert error.code == (FORBIDDEN if kind is ProviderErrorKind.AUTHORIZATION else PROVIDER_ERROR)
    assert error.data == {"kind": kind.value, "reason": "provider_x", "subject": PR}
    # The client kept its cursor; once the read works, the change still comes.
    read.now[PR] = pr_result("b")
    assert len(poll(watch, PR_CHANGED, {"url": PR}, cursor)["events"]) == 1


def test_a_missing_answer_is_an_error_and_so_is_a_failed_first_read() -> None:
    read = FakeRead()  # answers nothing
    watch = make(read)
    assert refused(watch, PR_CHANGED, {"url": PR}).code == PROVIDER_ERROR


def test_a_rate_limit_carries_when_to_retry() -> None:
    read = FakeRead()
    read.now[PR] = provider_error_result(ProviderErrorKind.RATE_LIMITED, "provider_rate_limited")
    watch = make(read, retry_at=lambda kind, now: now + 90)
    error = refused(watch, PR_CHANGED, {"url": PR})
    assert error.data is not None and error.data["retryAfterMs"] == 90_000


def test_an_extra_fires_once_when_it_ends_and_a_failed_extra_fails_the_poll() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    watch = make(read)
    args = {"url": PR, "also_wake_on": [EXTRA]}
    cursor = poll(watch, PR_CHANGED, args, None)["cursor"]
    assert read.calls[-1] == ("github_pull_request", (PR, EXTRA))

    read.now[EXTRA] = provider_error_result(ProviderErrorKind.NOT_FOUND, "provider_not_found")
    assert refused(watch, PR_CHANGED, args, cursor).data == {
        "kind": "not_found",
        "reason": "provider_not_found",
        "subject": EXTRA,
    }
    read.now[EXTRA] = pr_result("e2", state="merged", target=EXTRA)
    answer = poll(watch, PR_CHANGED, args, cursor)
    sent = answer["events"][0]["eventId"]
    [event] = answer["events"]
    assert event["data"] == {
        "subject": EXTRA,
        "kind": "github_pull_request",
        "change": "ended",
        "state": "merged",
        "watching": PR,
    }
    assert poll(watch, PR_CHANGED, args, answer["cursor"])["events"] == []
    # Its end was sent, so it is not read again: losing access to it does not stop
    # the pull request's own changes.
    read.now[EXTRA] = provider_error_result(ProviderErrorKind.NOT_FOUND, "provider_not_found")
    read.now[PR] = pr_result("b")
    later = poll(watch, PR_CHANGED, args, answer["cursor"])
    assert [e["data"]["change"] for e in later["events"]] == ["facts"]
    assert read.calls[-1] == ("github_pull_request", (PR,))
    # A client that restarted before saving: the target changed meanwhile, and the
    # extra's end keeps its id although it now comes second on the page.
    read.now[EXTRA] = pr_result("e2", state="merged", target=EXTRA)
    replay = poll(watch, PR_CHANGED, args, cursor)
    assert [e["data"]["change"] for e in replay["events"]] == ["facts", "ended"]
    assert replay["events"][1]["eventId"] == sent


@pytest.mark.parametrize(
    "name, args, subject",
    [
        (PR_ENDED, {"url": PR}, PR),
        (PR_CHANGED, {"url": PR}, PR),
        (PR_CHANGED, {"url": EXTRA, "also_wake_on": [PR]}, PR),
    ],
)
def test_a_first_poll_on_an_ended_pull_request_is_already_ended(
    name: str, args: dict[str, Any], subject: str
) -> None:
    # A null cursor replays nothing, so the end is never an event; the error tells
    # the subscriber at once that nothing will come.
    read = FakeRead()
    read.now[PR] = pr_result("a", state="closed", ended_at="2026-12-26T09:02:41Z")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    error = refused(make(read), name, args)
    assert error.code == ALREADY_ENDED
    assert error.data == {
        "reason": "already_ended",
        "subject": subject,
        "state": "closed",
        "endedAt": "2026-12-26T09:02:41Z",
    }


def test_a_first_poll_on_a_completed_run_is_already_ended() -> None:
    read = FakeRead()
    read.now[RUN] = run_result("completed", "success", completed_at="2026-12-26T08:00:00Z")
    error = refused(make(read), RUN_COMPLETED, {"url": RUN})
    assert error.code == ALREADY_ENDED
    assert error.data == {
        "reason": "already_ended",
        "subject": RUN,
        "state": "completed",
        "endedAt": "2026-12-26T08:00:00Z",
        "conclusion": "success",
    }


def test_timestamp_is_when_it_happened_upstream() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    read.now[RUN] = run_result("in_progress")
    watch = make(read)
    args = {"url": PR, "also_wake_on": [EXTRA]}
    changed = poll(watch, PR_CHANGED, args, None)["cursor"]
    ended = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    run = poll(watch, RUN_COMPLETED, {"url": RUN}, None)["cursor"]
    seen = "2027-01-15T08:00:00Z"  # NOW
    read.now[PR] = pr_result("b")
    read.now[EXTRA] = pr_result("e", state="merged", target=EXTRA, ended_at="2027-01-15T07:59:00Z")
    facts, extra = poll(watch, PR_CHANGED, args, changed)["events"]
    assert facts["timestamp"] == seen  # no provider time for a facts change
    assert extra["timestamp"] == "2027-01-15T07:59:00Z"
    read.now[PR] = pr_result("c", state="merged", ended_at="2027-01-15T07:58:00Z")
    [end] = poll(watch, PR_ENDED, {"url": PR}, ended)["events"]
    assert end["timestamp"] == "2027-01-15T07:58:00Z"
    read.now[RUN] = run_result("completed", "failure", completed_at="2027-01-15T07:57:00Z")
    [done] = poll(watch, RUN_COMPLETED, {"url": RUN}, run)["events"]
    assert done["timestamp"] == "2027-01-15T07:57:00Z"
    # A provider with no end time (Bitbucket): the time it was seen.
    read.now[PR] = pr_result("c", state="merged")
    [unknown] = poll(watch, PR_ENDED, {"url": PR}, ended)["events"]
    assert unknown["timestamp"] == seen


def test_max_age_passes_over_an_old_event_moves_the_cursor_and_says_truncated() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("b", state="merged", ended_at="2027-01-15T07:00:00Z")  # 1 h ago
    fresh = poll(watch, PR_ENDED, {"url": PR}, cursor, max_age_ms=2 * 3600 * 1000)
    assert len(fresh["events"]) == 1 and fresh["truncated"] is False
    old = poll(watch, PR_ENDED, {"url": PR}, cursor, max_age_ms=600_000)
    assert old["events"] == [] and old["truncated"] is True
    assert old["cursor"] == fresh["cursor"]
    # maxAgeMs does not apply to a null cursor, which replays nothing anyway.
    read.now[PR] = pr_result("a")
    assert poll(watch, PR_ENDED, {"url": PR}, None, max_age_ms=0)["truncated"] is False


def test_an_older_cursor_format_resets_to_now_with_truncated() -> None:
    import base64
    import json

    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    for version in (0, 1, 3, 99):
        old = json.dumps({"v": version, "k": "x", "n": 0}).encode()
        cursor = base64.urlsafe_b64encode(old).decode().rstrip("=")
        answer = poll(watch, PR_CHANGED, {"url": PR}, cursor)
        assert answer["events"] == [] and answer["truncated"] is True
        assert answer["cursor"] == poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]


def test_one_upstream_end_has_one_event_id_on_every_subscription() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    watch = make(read)
    as_extra = {"url": PR, "also_wake_on": [EXTRA]}
    on_extra = poll(watch, PR_CHANGED, as_extra, None)["cursor"]
    on_ended = poll(watch, PR_ENDED, {"url": EXTRA}, None)["cursor"]
    read.now[EXTRA] = pr_result("e2", state="merged", target=EXTRA, ended_at="2027-01-15T07:00:00Z")
    [a] = poll(watch, PR_CHANGED, as_extra, on_extra)["events"]
    [b] = poll(watch, PR_ENDED, {"url": EXTRA}, on_ended)["events"]
    assert a["eventId"] == b["eventId"]


def test_max_events_pages_with_has_more() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    watch = make(read)
    args = {"url": PR, "also_wake_on": [EXTRA]}
    cursor = poll(watch, PR_CHANGED, args, None)["cursor"]
    read.now[PR] = pr_result("b")
    read.now[EXTRA] = pr_result("e", state="merged", target=EXTRA)
    page = poll(watch, PR_CHANGED, args, cursor, max_events=1)
    assert page["hasMore"] is True and page["events"][0]["data"]["change"] == "facts"
    rest = poll(watch, PR_CHANGED, args, page["cursor"], max_events=1)
    assert rest["hasMore"] is False and rest["events"][0]["data"]["change"] == "ended"


def test_ended_fires_once_then_reads_nothing() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("b")
    assert poll(watch, PR_ENDED, {"url": PR}, cursor)["events"] == []
    read.now[PR] = pr_result("c", state="merged")
    answer = poll(watch, PR_ENDED, {"url": PR}, cursor)
    [event] = answer["events"]
    assert event["data"]["state"] == "merged"
    reads = len(read.calls)
    assert poll(watch, PR_ENDED, {"url": PR}, answer["cursor"])["events"] == []
    assert len(read.calls) == reads


def test_workflow_run_completed_fires_once() -> None:
    read = FakeRead()
    read.now[RUN] = run_result("in_progress")
    watch = make(read)
    cursor = poll(watch, RUN_COMPLETED, {"url": RUN}, None)["cursor"]
    assert read.calls[-1] == ("github_workflow_run", (RUN,))
    assert poll(watch, RUN_COMPLETED, {"url": RUN}, cursor)["events"] == []
    read.now[RUN] = run_result("completed", "failure")
    answer = poll(watch, RUN_COMPLETED, {"url": RUN}, cursor)
    [event] = answer["events"]
    assert event["data"]["conclusion"] == "failure"
    assert poll(watch, RUN_COMPLETED, {"url": RUN}, answer["cursor"])["events"] == []


def test_a_cursor_from_another_subscription_starts_again_and_says_so() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": EXTRA}, None)["cursor"]
    answer = poll(watch, PR_CHANGED, {"url": PR}, cursor)
    assert answer["events"] == [] and answer["truncated"] is True
    # Another interval is the same subscription.
    same = poll(watch, PR_CHANGED, {"url": PR, "interval_secs": 15}, answer["cursor"])
    assert same["truncated"] is False and same["nextPollMs"] == 15_000


@pytest.mark.parametrize(
    "name, args, cursor, code",
    [
        ("site.changed", {"url": PR}, None, NOT_FOUND),
        (PR_CHANGED, {}, None, INVALID_PARAMS),
        (PR_CHANGED, {"url": "https://example.com/x"}, None, INVALID_PARAMS),
        (PR_CHANGED, {"url": PR, "interval_secs": 14}, None, INVALID_PARAMS),
        (PR_CHANGED, {"url": PR, "interval_secs": True}, None, INVALID_PARAMS),
        (PR_CHANGED, {"url": PR, "extra": 1}, None, INVALID_PARAMS),
        (PR_ENDED, {"url": PR, "also_wake_on": [EXTRA]}, None, INVALID_PARAMS),
        (
            PR_CHANGED,
            {"url": PR, "also_wake_on": [f"{EXTRA}{n}" for n in range(4)]},
            None,
            INVALID_PARAMS,
        ),
        (
            PR_CHANGED,
            {"url": "https://bitbucket.org/acme/app/pull-requests/3", "also_wake_on": [EXTRA]},
            None,
            INVALID_PARAMS,
        ),
        (RUN_COMPLETED, {"url": PR}, None, INVALID_PARAMS),
        (PR_CHANGED, {"url": PR}, "not-a-cursor", INVALID_PARAMS),
        (PR_CHANGED, {"url": PR}, 5, INVALID_PARAMS),
        (PR_CHANGED, {"url": PR}, "", INVALID_PARAMS),
        (
            PR_CHANGED,
            {"url": PR, "also_wake_on": [EXTRA, EXTRA, f"{EXTRA}0", f"{EXTRA}1"]},
            None,
            INVALID_PARAMS,
        ),
    ],
)
def test_bad_requests_are_refused_before_any_read(
    name: str, args: dict[str, Any], cursor: object, code: int
) -> None:
    read = FakeRead()
    assert refused(make(read), name, args, cursor).code == code
    assert read.calls == []


def test_a_kind_this_process_has_no_provider_for_is_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.monitoring.targets as targets

    monkeypatch.setattr(targets, "infer_pull_request_kind", lambda url, gitlab_hosts: "acme_pr")
    monkeypatch.setattr(
        targets, "normalize_pull_request_target", lambda kind, url, gitlab_hosts: url
    )
    read = FakeRead()
    assert refused(make(read), PR_CHANGED, {"url": PR}).code == UNSUPPORTED


class _Recorder:
    def __init__(self) -> None:
        self.credentials: list[bool] = []

    def probe(self, subjects: Sequence[str], **kw: Any) -> dict[str, MonitorProbeResult]:
        self.credentials.append(kw["use_owner_credentials"])
        return {s: pr_result("a") for s in subjects}


@pytest.mark.parametrize(
    "kind, allowed",
    [
        ("github_pull_request", True),
        ("gitlab_merge_request", True),
        ("azure_devops_pull_request", False),
        ("bitbucket_pull_request", False),
    ],
)
def test_the_owner_credential_rule_is_the_agent_armed_monitors_rule(
    kind: str, allowed: bool
) -> None:
    from kirocrew_watch.providers import ProviderProbe

    probe = ProviderProbe()
    recorder = _Recorder()
    probe._providers[kind] = recorder  # type: ignore[assignment]
    asyncio.run(asyncio.wait_for(probe(kind, (PR,)), FALLBACK_TIMEOUT_SECS))
    assert recorder.credentials == [allowed]


def test_a_failed_checks_read_is_an_error_not_a_change() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("x", passed=(), supplemental=ProviderErrorKind.TRANSIENT)
    error = refused(watch, PR_CHANGED, {"url": PR}, cursor)
    assert error.code == PROVIDER_ERROR
    assert error.data == {"kind": "transient", "reason": "supplemental_transient", "subject": PR}
    # The same partial read is enough to see an end.
    read.now[PR] = pr_result("a")
    start = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("x", state="merged", supplemental=ProviderErrorKind.TRANSIENT)
    ended = poll(watch, PR_ENDED, {"url": PR}, start)
    assert ended["events"][0]["data"]["state"] == "merged"


def test_a_check_moving_beside_a_failing_one_is_a_change() -> None:
    # The provider's fingerprint names only the blockers while one check fails.
    read = FakeRead()
    read.now[PR] = pr_result("blockers", failed=["lint"], pending=["test"], passed=())
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("blockers", failed=["lint"], passed=["test"])
    [event] = poll(watch, PR_CHANGED, {"url": PR}, cursor)["events"]
    assert event["data"]["facts"]["checks"] == {
        "failed": 1,
        "passed": 1,
        "pending": 0,
        "unknown": 0,
    }


def test_the_cut_marker_is_not_counted_as_a_check() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("b", unknown=["checks:incomplete"], checks_complete=False)
    [event] = poll(watch, PR_CHANGED, {"url": PR}, cursor)["events"]
    assert event["data"]["facts"]["checks"]["unknown"] == 0
    # On a complete rollup the name is a real check's, and it counts.
    read.now[PR] = pr_result("b", unknown=["checks:incomplete"])
    [real] = poll(watch, PR_CHANGED, {"url": PR}, cursor)["events"]
    assert real["data"]["facts"]["checks"]["unknown"] == 1
    # A real check that happens to carry the marker's name still counts.
    read.now[PR] = pr_result("c", failed=["checks:incomplete"])
    [failed] = poll(watch, PR_CHANGED, {"url": PR}, cursor)["events"]
    assert failed["data"]["facts"]["checks"]["failed"] == 1


def test_a_reset_is_not_a_first_poll_and_passes_over_an_end() -> None:
    import base64
    import json

    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", state="merged", target=EXTRA, ended_at="2027-01-15T07:00:00Z")
    watch = make(read)
    args = {"url": PR, "also_wake_on": [EXTRA]}
    old = base64.urlsafe_b64encode(json.dumps({"v": 0, "k": "x"}).encode()).decode()
    answer = poll(watch, PR_CHANGED, args, old)
    assert answer["events"] == [] and answer["truncated"] is True
    # The extra's end was passed over by the reset: not sent later, not read again.
    assert poll(watch, PR_CHANGED, args, answer["cursor"])["events"] == []
    assert read.calls[-1] == ("github_pull_request", (PR,))
    read.now[RUN] = run_result("completed", "success")
    done = poll(watch, RUN_COMPLETED, {"url": RUN}, old)
    assert done["events"] == [] and done["truncated"] is True


def test_the_merge_seen_as_a_facts_change_is_the_same_upstream_event() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    changed = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    ended = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("m", state="merged", ended_at="2027-01-15T07:30:00Z")
    [facts] = poll(watch, PR_CHANGED, {"url": PR}, changed)["events"]
    [end] = poll(watch, PR_ENDED, {"url": PR}, ended)["events"]
    assert facts["eventId"] == end["eventId"]
    assert facts["timestamp"] == end["timestamp"] == "2027-01-15T07:30:00Z"
    # A facts change seen after the merge is stamped when it was seen.
    after = poll(watch, PR_CHANGED, {"url": PR}, changed)["cursor"]
    read.now[PR] = pr_result("m2", state="merged", ended_at="2027-01-15T07:30:00Z")
    [later] = poll(watch, PR_CHANGED, {"url": PR}, after)["events"]
    assert later["timestamp"] == "2027-01-15T08:00:00Z"
    assert later["eventId"] != end["eventId"]


def test_github_spelling_does_not_change_an_upstream_event_id() -> None:
    upper = "https://github.com/Acme/App/pull/7"
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[upper] = pr_result("a", target=upper)
    watch = make(read)
    low = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    up = poll(watch, PR_ENDED, {"url": upper}, None)["cursor"]
    read.now[PR] = pr_result("m", state="merged", ended_at="2027-01-15T07:30:00Z")
    read.now[upper] = pr_result("m", state="merged", target=upper, ended_at="2027-01-15T07:30:00Z")
    [a] = poll(watch, PR_ENDED, {"url": PR}, low)["events"]
    [b] = poll(watch, PR_ENDED, {"url": upper}, up)["events"]
    assert a["eventId"] == b["eventId"]
    assert b["data"]["subject"] == upper


def test_max_age_keeps_fractions_takes_integer_floats_and_marks_an_old_cursor() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    clock = [NOW]
    watch = Watch(read, clock=lambda: clock[0])
    cursor = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    # A merge 200 ms ago, inside a 500 ms window: its fraction is what keeps it in.
    clock[0] = NOW + 1.1
    read.now[PR] = pr_result("m", state="merged", ended_at="2027-01-15T08:00:00.900Z")
    [event] = poll(watch, PR_ENDED, {"url": PR}, cursor, max_age_ms=500.0)["events"]
    assert event["timestamp"] == "2027-01-15T08:00:00.900000Z"
    with pytest.raises(WatchError):
        asyncio.run(
            asyncio.wait_for(
                watch.poll(PR_ENDED, {"url": PR}, cursor, None, 1.5), FALLBACK_TIMEOUT_SECS
            )
        )
    # No change, but the floor passed the cursor's last read: truncated.
    read.now[PR] = pr_result("a")
    quiet = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    clock[0] = NOW + 3600
    answer = poll(watch, PR_CHANGED, {"url": PR}, quiet, max_age_ms=60_000)
    assert answer["events"] == [] and answer["truncated"] is True
    assert (
        poll(watch, PR_CHANGED, {"url": PR}, answer["cursor"], max_age_ms=60_000)["truncated"]
        is False
    )


def test_a_gitlab_host_not_allowed_is_forbidden() -> None:
    error = refused(
        make(FakeRead()), PR_CHANGED, {"url": "https://gitlab.example.com/a/b/-/merge_requests/1"}
    )
    assert error.code == FORBIDDEN
    assert error.data is not None and error.data["reason"] == "host_not_allowlisted"


def test_the_last_read_keeps_its_fraction() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    clock = [NOW + 0.9]
    watch = Watch(read, clock=lambda: clock[0])
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    clock[0] = NOW + 1.1  # 200 ms later, inside a 500 ms window
    assert poll(watch, PR_CHANGED, {"url": PR}, cursor, max_age_ms=500)["truncated"] is False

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

from kiro_crew.monitoring.models import (
    MonitorObservation,
    MonitorObservationStatus,
    MonitorProbeResult,
    ProviderErrorKind,
)
from kiro_crew.monitoring.pull_request import provider_error_result
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kirocrew_watch.watch import (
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
    return MonitorProbeResult(
        canonical=canonical,
        observation=MonitorObservation(
            fingerprint,
            MonitorObservationStatus.PENDING,
            supplemental_provider_error=supplemental,
        ),
    )


def run_result(status: str, conclusion: str = "") -> MonitorProbeResult:
    return MonitorProbeResult(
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
    assert error.code == PROVIDER_ERROR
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


def test_an_extra_already_ended_at_the_start_fires_on_the_next_poll() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", state="closed", target=EXTRA)
    watch = make(read)
    args = {"url": PR, "also_wake_on": [EXTRA]}
    cursor = poll(watch, PR_CHANGED, args, None)["cursor"]
    [event] = poll(watch, PR_CHANGED, args, cursor)["events"]
    assert event["data"]["state"] == "closed"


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
    read.now[PR] = pr_result("x", state="merged", supplemental=ProviderErrorKind.TRANSIENT)
    ended = poll(watch, PR_ENDED, {"url": PR}, poll(watch, PR_ENDED, {"url": PR}, None)["cursor"])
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

"""``kirocrew-watch``'s ``max_extra_read_errors``: an extra it cannot read is retired alone.

The recorded decision: an ``also_wake_on`` pull request that keeps failing to read is
retired on its own, with one wake, and never stops the watch. The count is the one
``monitoring.also_wake.apply_also_wake_results`` keeps, so both retire at the same read.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_kirocrew_watch import EXTRA, PR, FakeRead, make, poll, pr_result, refused

from kiro_crew.monitoring.github_provider_errors import REASON_SHARED_COOLDOWN
from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.monitoring.pull_request import provider_error_result
from kirocrew_watch.watch import FORBIDDEN, INVALID_PARAMS, PR_CHANGED, PROVIDER_ERROR

ARGS: dict[str, Any] = {"url": PR, "also_wake_on": [EXTRA], "max_extra_read_errors": 2}


def _gone() -> Any:
    return provider_error_result(ProviderErrorKind.NOT_FOUND, "provider_not_found")


def _start(read: FakeRead) -> str:
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    return poll(make(read), PR_CHANGED, ARGS, None)["cursor"]


def test_a_failing_extra_does_not_hide_the_pull_requests_change_and_retires_once() -> None:
    read = FakeRead()
    cursor = _start(read)
    watch = make(read)
    read.now[EXTRA] = _gone()
    read.now[PR] = pr_result("b")
    first = poll(watch, PR_CHANGED, ARGS, cursor)
    assert [e["data"]["change"] for e in first["events"]] == ["facts"]

    second = poll(watch, PR_CHANGED, ARGS, first["cursor"])
    [event] = second["events"]
    assert event["data"] == {
        "subject": EXTRA,
        "kind": "github_pull_request",
        "change": "ended",
        "state": "unreadable",
        "watching": PR,
        "reason_code": "provider_not_found",
    }
    # Retired: never read again, and nothing more about it.
    after = poll(watch, PR_CHANGED, ARGS, second["cursor"])
    assert after["events"] == []
    assert read.calls[-1] == ("github_pull_request", (PR,))
    # A client that restarted before saving gets the same event with the same id.
    replay = poll(watch, PR_CHANGED, ARGS, first["cursor"])
    assert [e["eventId"] for e in replay["events"]] == [event["eventId"]]


def test_a_good_read_resets_the_count() -> None:
    read = FakeRead()
    cursor = _start(read)
    watch = make(read)
    read.now[EXTRA] = _gone()
    cursor = poll(watch, PR_CHANGED, ARGS, cursor)["cursor"]
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    cursor = poll(watch, PR_CHANGED, ARGS, cursor)["cursor"]
    read.now[EXTRA] = _gone()
    answer = poll(watch, PR_CHANGED, ARGS, cursor)
    assert answer["events"] == []
    assert read.calls[-1] == ("github_pull_request", (PR, EXTRA))


@pytest.mark.parametrize(
    "shared",
    [
        provider_error_result(ProviderErrorKind.RATE_LIMITED, "provider_rate_limited"),
        provider_error_result(ProviderErrorKind.TRANSIENT, REASON_SHARED_COOLDOWN),
    ],
)
def test_a_shared_failure_on_an_extra_neither_counts_nor_resets(shared: Any) -> None:
    read = FakeRead()
    cursor = _start(read)
    watch = make(read)
    read.now[EXTRA] = _gone()
    cursor = poll(watch, PR_CHANGED, ARGS, cursor)["cursor"]
    read.now[EXTRA] = shared
    for _ in range(3):
        answer = poll(watch, PR_CHANGED, ARGS, cursor)
        assert answer["events"] == []
        cursor = answer["cursor"]
    read.now[EXTRA] = _gone()
    [event] = poll(watch, PR_CHANGED, ARGS, cursor)["events"]
    assert event["data"]["state"] == "unreadable"


@pytest.mark.parametrize(
    "kind, code",
    [
        (ProviderErrorKind.RATE_LIMITED, PROVIDER_ERROR),
        (ProviderErrorKind.NOT_FOUND, PROVIDER_ERROR),
        (ProviderErrorKind.AUTHORIZATION, FORBIDDEN),
    ],
)
def test_a_failed_read_of_the_watched_pull_request_still_fails_the_poll(
    kind: ProviderErrorKind, code: int
) -> None:
    read = FakeRead()
    cursor = _start(read)
    read.now[PR] = provider_error_result(kind, "provider_x")
    read.now[EXTRA] = _gone()
    assert refused(make(read), PR_CHANGED, ARGS, cursor).code == code


def test_a_first_poll_with_a_failing_extra_starts_and_counts_it() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = _gone()
    watch = make(read)
    cursor = poll(watch, PR_CHANGED, ARGS, None)["cursor"]
    [event] = poll(watch, PR_CHANGED, ARGS, cursor)["events"]
    assert event["data"]["state"] == "unreadable"


def test_max_events_before_the_retirement_keeps_the_count() -> None:
    read = FakeRead()
    cursor = _start(read)
    watch = make(read)
    read.now[EXTRA] = _gone()
    cursor = poll(watch, PR_CHANGED, ARGS, cursor)["cursor"]
    read.now[PR] = pr_result("b")
    page = poll(watch, PR_CHANGED, ARGS, cursor, max_events=1)
    assert [e["data"]["change"] for e in page["events"]] == ["facts"]
    assert page["hasMore"] is True
    [event] = poll(watch, PR_CHANGED, ARGS, page["cursor"])["events"]
    assert event["data"]["state"] == "unreadable"


def test_without_the_argument_a_failing_extra_fails_the_poll_as_before() -> None:
    read = FakeRead()
    old = {"url": PR, "also_wake_on": [EXTRA]}
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", target=EXTRA)
    cursor = poll(make(read), PR_CHANGED, old, None)["cursor"]
    read.now[EXTRA] = _gone()
    for _ in range(3):
        assert refused(make(read), PR_CHANGED, old, cursor).code == PROVIDER_ERROR
    # The argument does not change the subscription key: an older cursor goes on.
    assert poll(make(read), PR_CHANGED, ARGS, cursor)["truncated"] is False


def test_an_integer_float_count_counts_and_an_omitted_one_fails_the_poll() -> None:
    read = FakeRead()
    cursor = _start(read)
    read.now[EXTRA] = _gone()
    as_float = {**ARGS, "max_extra_read_errors": 2.0}
    cursor = poll(make(read), PR_CHANGED, as_float, cursor)["cursor"]
    [event] = poll(make(read), PR_CHANGED, as_float, cursor)["events"]
    assert event["data"]["state"] == "unreadable"
    # The key left out: the subscription before this argument, failing the poll.
    fresh = FakeRead()
    fresh_cursor = _start(fresh)
    fresh.now[EXTRA] = _gone()
    omitted = {k: v for k, v in ARGS.items() if k != "max_extra_read_errors"}
    assert refused(make(fresh), PR_CHANGED, omitted, fresh_cursor).code == PROVIDER_ERROR


@pytest.mark.parametrize("value", [0, 21, True, 2.5, "3", -1, None])
def test_a_bad_count_is_refused_before_any_read(value: object) -> None:
    read = FakeRead()
    args = {**ARGS, "max_extra_read_errors": value}
    assert refused(make(read), PR_CHANGED, args).code == INVALID_PARAMS
    assert read.calls == []

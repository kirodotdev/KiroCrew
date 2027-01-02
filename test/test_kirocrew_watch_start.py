"""``kirocrew-watch``'s ``start: "current"``: a first poll that sends the state now.

Without it a null cursor replays nothing (SEP-3415) and a pull request already over is
the error ``already_ended``. With it, the client's explicit opt-in, the first poll sends
the current observation as one ``pull_request.changed`` occurrence, with the cursor of
that same read, so no change can fall between the two.
"""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from typing import Any

import pytest
from test_kirocrew_watch import EXTRA, NOW, PR, FakeRead, make, poll, pr_result, refused

from kiro_crew.monitoring.models import MonitorCondition, ProviderErrorKind
from kiro_crew.monitoring.pull_request import provider_error_result
from kirocrew_watch.watch import INVALID_PARAMS, PR_CHANGED, PR_ENDED, PROVIDER_ERROR, Watch

START: dict[str, Any] = {"url": PR, "start": "current"}
ENDED_AT = "2026-12-26T09:02:41Z"


def test_the_first_poll_sends_the_current_observation_and_the_cursor_of_that_read() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a", failed=("lint",))
    watch = make(read)
    answer = poll(watch, PR_CHANGED, START, None)
    [event] = answer["events"]
    assert answer["truncated"] is False and answer["hasMore"] is False
    assert len(read.calls) == 1
    data = event["data"]
    assert data["change"] == "facts" and data["previous_fingerprint"] == ""
    assert data["facts"]["failed_checks"] == ["lint"]
    # The same facts a later event carries for this read: a plain subscription that
    # saw another value and then reads this one sends the same data.
    read.now[PR] = pr_result("z")
    plain = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("a", failed=("lint",))
    [later] = poll(watch, PR_CHANGED, {"url": PR}, plain)["events"]
    assert {**later["data"], "previous_fingerprint": ""} == data
    # The cursor is this read's: the same read again is no change, the next one is.
    assert poll(watch, PR_CHANGED, START, answer["cursor"])["events"] == []
    read.now[PR] = pr_result("b")
    [change] = poll(watch, PR_CHANGED, START, answer["cursor"])["events"]
    assert change["data"]["previous_fingerprint"] == data["fingerprint"]


def test_a_retried_first_poll_is_the_same_news_and_no_later_change_shares_its_id() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    first = poll(watch, PR_CHANGED, START, None)
    again = poll(watch, PR_CHANGED, START, None)
    assert first == again
    read.now[PR] = pr_result("b")
    cursor = poll(watch, PR_CHANGED, START, first["cursor"])["cursor"]
    read.now[PR] = pr_result("a")
    [back] = poll(watch, PR_CHANGED, START, cursor)["events"]
    assert back["eventId"] != first["events"][0]["eventId"]


def _with_keys(result: Any, *keys: str) -> Any:
    conditions = tuple(MonitorCondition(key=k) for k in keys)
    return replace(result, observation=replace(result.observation, conditions=conditions))


def test_a_first_read_with_other_condition_keys_is_new_news() -> None:
    # A review bot rewrote its comment beside the same failed check: the facts are
    # the same, the keys are not, so a retried first poll is a different occurrence.
    read = FakeRead()
    read.now[PR] = _with_keys(pr_result("a", failed=("lint",)), "red:lint", "rcb:1")
    watch = make(read)
    first = poll(watch, PR_CHANGED, START, None)["events"][0]
    read.now[PR] = _with_keys(pr_result("a", failed=("lint",)), "red:lint", "rcb:2")
    retry = poll(watch, PR_CHANGED, START, None)["events"][0]
    assert retry["data"]["fingerprint"] == first["data"]["fingerprint"]
    assert retry["eventId"] != first["eventId"]


def test_a_complete_first_poll_reports_no_gap_whatever_the_clock_reads() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    # A reading the cursor's millisecond time rounds down.
    watch = Watch(read, clock=lambda: NOW + 0.1234)
    answer = poll(watch, PR_CHANGED, START, None, max_age_ms=0)
    assert len(answer["events"]) == 1 and answer["truncated"] is False


def test_start_is_not_part_of_the_key_so_a_stored_cursor_keeps_working() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    with_start = watch.subscription(PR_CHANGED, START)
    assert with_start.key == watch.subscription(PR_CHANGED, {"url": PR}).key
    cursor = poll(watch, PR_CHANGED, {"url": PR}, None)["cursor"]
    answer = poll(watch, PR_CHANGED, START, cursor)
    assert answer["events"] == [] and answer["truncated"] is False


@pytest.mark.parametrize("extras", [[], [EXTRA]])
def test_an_ended_pull_request_sends_its_end_as_a_later_end_and_finishes(
    extras: list[str],
) -> None:
    read = FakeRead()
    read.now[PR] = pr_result("o")
    watch = make(read)
    ended_cursor = poll(watch, PR_ENDED, {"url": PR}, None)["cursor"]
    read.now[PR] = pr_result("m", state="merged", ended_at=ENDED_AT)
    read.now[EXTRA] = pr_result("e", state="closed", target=EXTRA, ended_at=ENDED_AT)
    [end] = poll(watch, PR_ENDED, {"url": PR}, ended_cursor)["events"]
    args = {**START, "also_wake_on": extras}
    answer = poll(watch, PR_CHANGED, args, None)
    [event] = answer["events"]
    # The id and time a pull_request.ended subscription and a later end give it.
    assert event["eventId"] == end["eventId"]
    assert event["timestamp"] == ENDED_AT
    assert event["data"]["change"] == "facts"
    assert event["data"]["facts"]["state"] == "merged"
    # Finished: nothing more, and nothing more is read.
    calls = len(read.calls)
    read.now[PR] = pr_result("m2", state="merged", ended_at=ENDED_AT)
    assert poll(watch, PR_CHANGED, args, answer["cursor"])["events"] == []
    assert len(read.calls) == calls


def test_an_extra_already_ended_fires_as_on_a_later_read_and_pages_by_max_events() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", state="merged", target=EXTRA, ended_at=ENDED_AT)
    watch = make(read)
    args = {**START, "also_wake_on": [EXTRA]}
    whole = poll(watch, PR_CHANGED, args, None)
    assert [e["data"]["change"] for e in whole["events"]] == ["facts", "ended"]
    assert whole["events"][1]["data"]["state"] == "merged"
    page = poll(watch, PR_CHANGED, args, None, max_events=1)
    assert page["hasMore"] is True
    assert [e["eventId"] for e in page["events"]] == [whole["events"][0]["eventId"]]
    rest = poll(watch, PR_CHANGED, args, page["cursor"])
    assert [e["eventId"] for e in rest["events"]] == [whole["events"][1]["eventId"]]
    assert poll(watch, PR_CHANGED, args, rest["cursor"])["events"] == []


def test_max_age_never_drops_the_current_state() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("m", state="closed", ended_at=ENDED_AT)
    answer = poll(make(read), PR_CHANGED, START, None, max_age_ms=0)
    assert len(answer["events"]) == 1 and answer["truncated"] is False
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = pr_result("e", state="merged", target=EXTRA, ended_at=ENDED_AT)
    args = {**START, "also_wake_on": [EXTRA]}
    answer = poll(make(read), PR_CHANGED, args, None, max_age_ms=0)
    assert len(answer["events"]) == 2 and answer["truncated"] is False


def _gone() -> Any:
    return provider_error_result(ProviderErrorKind.NOT_FOUND, "provider_not_found")


def test_an_unreadable_extra_counts_its_first_read_as_also_wake_does() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    read.now[EXTRA] = _gone()
    watch = make(read)
    # At a limit of one the first failed read retires it, as the monitor's first tick.
    once = {**START, "also_wake_on": [EXTRA], "max_extra_read_errors": 1}
    events = poll(watch, PR_CHANGED, once, None)["events"]
    assert [(e["data"]["change"], e["data"].get("state")) for e in events] == [
        ("facts", None),
        ("ended", "unreadable"),
    ]
    twice = {**once, "max_extra_read_errors": 2}
    first = poll(watch, PR_CHANGED, twice, None)
    assert [e["data"]["change"] for e in first["events"]] == ["facts"]
    [retired] = poll(watch, PR_CHANGED, twice, first["cursor"])["events"]
    assert retired["data"]["state"] == "unreadable"
    # Without the limit a failed extra read fails the poll, as without start.
    error = refused(watch, PR_CHANGED, {**START, "also_wake_on": [EXTRA]})
    plain = refused(watch, PR_CHANGED, {"url": PR, "also_wake_on": [EXTRA]})
    assert (
        (error.code, error.data)
        == (plain.code, plain.data)
        == (
            PROVIDER_ERROR,
            {"kind": "not_found", "reason": "provider_not_found", "subject": EXTRA},
        )
    )


@pytest.mark.parametrize(
    "result",
    [
        provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient"),
        pr_result("a", supplemental=ProviderErrorKind.TRANSIENT),
    ],
)
def test_a_failed_read_of_the_pull_request_stays_the_same_error(result: Any) -> None:
    read = FakeRead()
    read.now[PR] = result
    watch = make(read)
    error = refused(watch, PR_CHANGED, START)
    plain = refused(watch, PR_CHANGED, {"url": PR})
    assert (error.code, error.message, error.data) == (plain.code, plain.message, plain.data)


def test_a_reset_cursor_with_start_sends_the_current_state_and_says_truncated() -> None:
    read = FakeRead()
    read.now[PR] = pr_result("a")
    watch = make(read)
    old = base64.urlsafe_b64encode(json.dumps({"v": 0, "k": "x"}).encode()).decode()
    answer = poll(watch, PR_CHANGED, START, old)
    assert answer["truncated"] is True
    [event] = answer["events"]
    assert event == poll(watch, PR_CHANGED, START, None)["events"][0]
    assert poll(watch, PR_CHANGED, START, answer["cursor"])["events"] == []


@pytest.mark.parametrize(
    ("name", "args"),
    [
        (PR_CHANGED, {"url": PR, "start": "now"}),
        (PR_CHANGED, {"url": PR, "start": None}),
        (PR_CHANGED, {"url": PR, "start": True}),
        (PR_ENDED, {"url": PR, "start": "current"}),
    ],
)
def test_bad_start_is_refused_before_any_read(name: str, args: dict[str, Any]) -> None:
    read = FakeRead()
    assert refused(make(read), name, args).code == INVALID_PARAMS
    assert read.calls == []


def test_the_schema_offers_start_on_pull_request_changed_only() -> None:
    listed = {e["name"]: e for e in Watch.list_events()["events"]}
    schema = listed[PR_CHANGED]["inputSchema"]["properties"]["start"]
    assert schema["enum"] == ["current"]
    assert "start" not in listed[PR_ENDED]["inputSchema"]["properties"]

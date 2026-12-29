"""``pull_request.changed`` carries the typed observation the monitor decides on.

The read stands in for the provider the way the server's own read is made: one
:func:`build_pull_request_probe_result` with no previous reading, shared by every
subscription. Each case compares what ``kirocrew-watch`` sends with what
``monitor_watch`` builds today, where the provider is handed the last reading.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import pytest

from kiro_crew.monitoring.decision import decide_monitor, stamp_monitor_alerted
from kiro_crew.monitoring.models import (
    MonitorDecision,
    MonitorObservation,
    MonitorProbeResult,
    MonitorState,
    ProviderErrorKind,
)
from kiro_crew.monitoring.observation_wire import (
    CONDITIONS_MAX_BYTES,
    observation_from_payload,
)
from kiro_crew.monitoring.pull_request import (
    PullRequestCheck,
    PullRequestFacts,
    build_pull_request_probe_result,
    provider_error_result,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kirocrew_watch.watch import PR_CHANGED, Watch, WatchError

PR = "https://github.com/acme/app/pull/7"
#: Two heads, hexadecimal as a provider's head revision is.
H1 = "a1" * 20
H2 = "b2" * 20
START = 1_800_000_000.0
STEP = 300.0


def facts(
    *,
    head: str = H1,
    passed: Sequence[str] = ("build",),
    failed: Sequence[str] = (),
    pending: Sequence[str] = (),
    person: str = "p0",
    comments: str = "c0",
) -> PullRequestFacts:
    checks = (
        *(PullRequestCheck(name, "passed") for name in passed),
        *(PullRequestCheck(name, "failed") for name in failed),
        *(PullRequestCheck(name, "pending") for name in pending),
    )
    return PullRequestFacts(
        kind="github_pull_request",
        target="github.com/acme/app/pull/7",
        state="open",
        draft=False,
        head_revision=head,
        mergeability="mergeable",
        review_decision="review_required",
        checks=checks,
        unresolved_review_threads=0,
        review_threads_complete=True,
        pr_comment_body_digest=comments,
        person_comment_digest=person,
    )


class Read:
    """The server's shared read: the facts of now, built with no previous reading."""

    def __init__(self) -> None:
        self.result: MonitorProbeResult | None = None

    def set(self, value: PullRequestFacts | MonitorProbeResult) -> MonitorProbeResult:
        self.result = (
            build_pull_request_probe_result(value) if isinstance(value, PullRequestFacts) else value
        )
        return self.result

    async def __call__(self, kind: str, subjects: Sequence[str]) -> Mapping[str, Any]:
        return {s: self.result for s in subjects}


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


def poll(watch: Watch, cursor: str | None, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(
        asyncio.wait_for(watch.poll(PR_CHANGED, args or {"url": PR}, cursor), FALLBACK_TIMEOUT_SECS)
    )


def without_briefs(observation: MonitorObservation) -> MonitorObservation:
    return replace(
        observation,
        conditions=tuple(replace(c, brief="") for c in observation.conditions),
    )


def decide(state: MonitorState, observation: MonitorObservation, now: float) -> MonitorDecision:
    """One tick of the monitor's decision, with the writes its driver makes after it."""
    decision = decide_monitor(state, observation, now=now).decision
    state.last_fingerprint = observation.fingerprint
    if decision is MonitorDecision.WAKE_ACTIONABLE:
        stamp_monitor_alerted(state, now=now)
    return decision


def new_state() -> MonitorState:
    return MonitorState(
        kind="github_pull_request",
        target="github.com/acme/app/pull/7",
        objective="review_ready",
        created_ts=START,
    )


def cursor_state(cursor: str) -> dict[str, Any]:
    state: dict[str, Any] = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    return state


def cursor_of(state: Mapping[str, Any]) -> str:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


#: A watch's life: (what happened, the facts read, the condition keys it names).
LIFE: tuple[tuple[str, PullRequestFacts, set[str]], ...] = (
    (
        "a check fails",
        facts(passed=("build",), failed=("test",)),
        {"red:test", "review_comment_bodies:c0"},
    ),
    ("force-push", facts(head=H2, passed=(), pending=("build", "test")), set()),
    ("checks settle", facts(head=H2, passed=("build", "test")), {"checks_settled"}),
    ("a green check re-runs", facts(head=H2, passed=("build",), pending=("test",)), set()),
    (
        "it settles again and a person comments",
        facts(head=H2, passed=("build", "test"), person="p1", comments="c1"),
        {"person_comment"},
    ),
    ("a check fails again", facts(head=H2, passed=("build",), failed=("test",)), None),
    (
        "a bot rewrites its comment",
        facts(head=H2, passed=("build",), failed=("test",), comments="c2"),
        None,
    ),
)


def test_the_rebuilt_observation_gives_the_monitors_verdict_through_a_watchs_life() -> None:
    read, clock = Read(), Clock()
    watch = Watch(read, clock=clock)
    first = facts(pending=("test",))
    read.set(first)
    cursor = poll(watch, None)["cursor"]
    # What ``monitor_watch`` does: hand the provider the last reading, decide on it.
    previous = build_pull_request_probe_result(first).canonical
    today, rebuilt_state = new_state(), new_state()
    for state in (today, rebuilt_state):
        decide(state, build_pull_request_probe_result(first).observation, clock.now)
    verdicts = []
    for what, step, keys in LIFE:
        clock.now += STEP
        read.set(step)
        expected = build_pull_request_probe_result(step, previous_observation=previous)
        answer = poll(watch, cursor)
        [event] = answer["events"]
        rebuilt = observation_from_payload(event["data"]["observation"])
        assert rebuilt == without_briefs(expected.observation), what
        assert event["data"]["observation"]["conditions_complete"] is True
        if keys is not None:
            assert {c.key for c in rebuilt.conditions} == keys, what
        verdict = decide(today, expected.observation, clock.now)
        assert decide(rebuilt_state, rebuilt, clock.now) is verdict, what
        verdicts.append(verdict)
        # The same read again is no change, though this reading carries a latch the
        # shared read does not.
        assert poll(watch, answer["cursor"])["events"] == [], what
        previous, cursor = expected.canonical, answer["cursor"]
    assert MonitorDecision.WAKE_ACTIONABLE in verdicts
    # The bot's rewrite moved only a condition key, and today's watch wakes on it.
    assert verdicts[-1] is MonitorDecision.WAKE_ACTIONABLE


def test_a_force_push_is_a_head_change_once() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    read.set(facts(pending=("test",)))
    cursor = poll(watch, None)["cursor"]
    read.set(facts(head=H2, passed=(), pending=("build", "test")))
    [event] = poll(watch, cursor)["events"]
    assert event["data"]["observation"]["head_changed"] is True


def test_an_older_cursor_takes_the_current_reading_as_its_baseline() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    red = facts(failed=("test",))
    read.set(red)
    old = cursor_state(poll(watch, None)["cursor"])
    del old["p"], old["q"]
    upgraded = poll(watch, cursor_of(old))
    assert upgraded["events"] == []
    assert {"p", "q"} <= set(cursor_state(upgraded["cursor"]))
    # From then on, a change of the condition keys alone is a change.
    read.set(facts(failed=("test",), comments="c2"))
    [event] = poll(watch, upgraded["cursor"])["events"]
    assert any(
        c["key"].startswith("review_comment_bodies:")
        for c in event["data"]["observation"]["conditions"]
    )
    # An older cursor still sends a change of the facts, as it always did.
    read.set(facts(failed=("test", "lint")))
    assert len(poll(watch, cursor_of(old))["events"]) == 1


def test_a_repeated_poll_gives_the_same_edge_and_a_failed_read_moves_nothing() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    read.set(facts(head=H2, passed=(), pending=("build",)))
    cursor = poll(watch, None)["cursor"]
    settled = facts(head=H2, passed=("build",))
    read.set(settled)
    first = poll(watch, cursor)
    again = poll(watch, cursor)
    assert first["events"] == again["events"]
    [event] = first["events"]
    assert [c["key"] for c in event["data"]["observation"]["conditions"]] == ["checks_settled"]
    read.set(provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient"))
    with pytest.raises(WatchError):
        poll(watch, cursor)
    read.set(settled)
    assert poll(watch, cursor)["events"] == first["events"]


def test_two_subscriptions_on_one_shared_read_each_compare_with_their_own_view() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    behind = {"url": PR}
    current = {"url": PR, "interval_secs": 60}
    read.set(facts(passed=(), pending=("build",)))
    cursor_behind = poll(watch, None, behind)["cursor"]
    read.set(facts(head=H2, passed=(), pending=("build",), person="p1"))
    cursor_current = poll(watch, None, current)["cursor"]
    shared = read.set(facts(head=H2, passed=("build",), person="p1"))
    before = json.dumps(shared.canonical, sort_keys=True)
    [one] = poll(watch, cursor_behind, behind)["events"]
    [two] = poll(watch, cursor_current, current)["events"]
    assert one["data"]["observation"]["head_changed"] is True
    assert {c["key"] for c in one["data"]["observation"]["conditions"]} == {
        "checks_settled",
        "person_comment",
    }
    assert two["data"]["observation"]["head_changed"] is False
    assert [c["key"] for c in two["data"]["observation"]["conditions"]] == ["checks_settled"]
    assert json.dumps(shared.canonical, sort_keys=True) == before


def test_the_observation_has_no_provider_text_and_stays_bounded() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    read.set(facts(passed=(), pending=("build",)))
    cursor = poll(watch, None)["cursor"]
    many = tuple(f"matrix / {'x' * 150} / {index:03d}" for index in range(100))
    read.set(facts(failed=many))
    [event] = poll(watch, cursor)["events"]
    sent = event["data"]["observation"]
    assert "summary" not in sent
    assert all(set(c) == {"key", "severity", "resets_on"} for c in sent["conditions"])
    assert sent["conditions_complete"] is False
    assert len(json.dumps(sent["conditions"], separators=(",", ":"))) <= CONDITIONS_MAX_BYTES
    assert len(json.dumps(event)) < 20 * 1024
    assert len(poll(watch, cursor)["cursor"]) <= 4096


def test_the_payload_schema_names_the_observation() -> None:
    [changed] = [e for e in Watch.list_events()["events"] if e["name"] == PR_CHANGED]
    observation = changed["payloadSchema"]["properties"]["observation"]
    assert set(observation["properties"]) == {
        "fingerprint",
        "status",
        "reason_code",
        "head_changed",
        "in_flight",
        "conditions",
        "conditions_complete",
    }


def test_two_comment_rewrites_from_one_cursor_have_two_event_ids() -> None:
    read = Read()
    watch = Watch(read, clock=Clock())
    read.set(facts(failed=("test",)))
    cursor = poll(watch, None)["cursor"]
    read.set(facts(failed=("test",), comments="c1"))
    [one] = poll(watch, cursor)["events"]
    read.set(facts(failed=("test",), comments="c2"))
    [two] = poll(watch, cursor)["events"]
    assert one["eventId"] != two["eventId"]
    # A facts change keeps the id it had before condition keys were compared.
    read.set(facts(failed=("test", "lint"), comments="c1"))
    [facts_change] = poll(watch, cursor)["events"]
    read.set(facts(failed=("test", "lint"), comments="c2"))
    assert poll(watch, cursor)["events"][0]["eventId"] == facts_change["eventId"]


def test_an_extra_left_for_the_next_page_does_not_hold_back_the_previous_view() -> None:
    extra = "https://github.com/acme/app/pull/8"
    read = Read()
    watch = Watch(read, clock=Clock())
    args = {"url": PR, "also_wake_on": [extra]}
    read.set(facts(pending=("test",)))
    cursor = poll(watch, None, args)["cursor"]

    async def both(kind: str, subjects: Sequence[str]) -> Mapping[str, Any]:
        merged = replace(facts(), state="merged", target="github.com/acme/app/pull/8")
        return {PR: read.result, extra: build_pull_request_probe_result(merged)}

    paged = Watch(both, clock=Clock())
    read.set(facts(head=H2, passed=(), pending=("build", "test")))
    first = asyncio.run(
        asyncio.wait_for(paged.poll(PR_CHANGED, args, cursor, 1), FALLBACK_TIMEOUT_SECS)
    )
    assert first["hasMore"] is True
    [pushed] = first["events"]
    assert pushed["data"]["observation"]["head_changed"] is True
    read.set(facts(head=H2, passed=("build",), pending=("test",)))
    rest = asyncio.run(
        asyncio.wait_for(paged.poll(PR_CHANGED, args, first["cursor"]), FALLBACK_TIMEOUT_SECS)
    )
    target = [e for e in rest["events"] if e["data"]["change"] == "facts"]
    assert [e["data"]["observation"]["head_changed"] for e in target] == [False]


def test_the_wake_text_leaves_the_observation_out_and_keeps_the_events_fields() -> None:
    from kiro_crew.events.mcp_source import wake_text
    from kiro_crew.mcp_gateway.owned_targets import OWNED_TARGETS

    assert "kirocrew-watch" in OWNED_TARGETS
    row = {"id": "evs_1", "source": {"event": PR_CHANGED, "instruction": "Read it."}}
    data = {"status": "actionable", "reason_code": "checks_failed", "observation": {"x": 1}}
    event = {"eventId": "e1", "data": data}
    text = wake_text("kirocrew-watch", row, event, False)
    assert "checks_failed" in text and "observation" not in text
    assert "observation" in wake_text("another", row, event, False)
    assert "observation" in event["data"]


def test_the_condition_list_counts_its_brackets_and_commas() -> None:
    from kiro_crew.monitoring.models import MonitorCondition, MonitorObservationStatus
    from kiro_crew.monitoring.observation_wire import observation_payload

    observation = MonitorObservation(
        "f",
        MonitorObservationStatus.ACTIONABLE,
        conditions=tuple(MonitorCondition(key=f"red:{index:03d}{'x' * 68}") for index in range(64)),
    )
    sent = observation_payload(observation)
    size = len(json.dumps(sent["conditions"], separators=(",", ":")))
    assert size <= CONDITIONS_MAX_BYTES
    assert sent["conditions_complete"] is (len(sent["conditions"]) == 64)

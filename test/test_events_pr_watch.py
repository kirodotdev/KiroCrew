"""A pull request watch on MCP events (``events.pr_watch``) keeps ``monitor_watch``'s rules.

A real ``events.db`` holds the row; the holder is the double of ``test_events_mcp_source``.
Each page is what ``kirocrew-watch`` sends: the facts and the typed observation of a read
built by the monitor's own provider code (``build_pull_request_probe_result``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import DAY, _Holder, _Holders, _Inbox, _sent, _source
from test_kirocrew_watch_observation import H1, H2, facts

from kiro_crew.events import mcp_source, pr_watch
from kiro_crew.events.api import HEALTH_GONE, HEALTH_OK, HEALTH_RETRYING, SOURCE_MCP, SOURCE_WATCH
from kiro_crew.mcp_gateway.event_holder import ENDING, STORED, TEMPORARY
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MONITOR_STOP_APPROVAL_STALL,
    MONITOR_STOP_COMPLETION_UNAVAILABLE,
    MonitorActionDisposition,
    MonitorBudgets,
    MonitorDecision,
    MonitorObservationStatus,
    MonitorOutcome,
    MonitorState,
)
from kiro_crew.monitoring.observation_wire import observation_payload
from kiro_crew.monitoring.pull_request import PullRequestFacts, build_pull_request_probe_result
from kiro_crew.testing.wait import async_wait_until
from kirocrew_watch.watch import _facts

SESSION = "dashboard:s1"
ADDRESS = "inbox:chat"
SERVER = "kirocrew-watch"
PR = "https://github.com/acme/app/pull/7"
LISTED = [{"name": "pull_request.changed", "delivery": ["poll"], "inputSchema": {}}]


async def _halt(secs: float) -> None:
    import asyncio

    raise asyncio.CancelledError


def _event(n: int, read: PullRequestFacts, *, complete: bool = True) -> dict[str, Any]:
    result = build_pull_request_probe_result(read)
    observation = observation_payload(result.observation)
    if not complete:
        observation["conditions_complete"] = False
    return {
        "eventId": f"e{n}",
        "name": "pull_request.changed",
        "data": {
            "subject": PR,
            "change": "facts",
            "facts": _facts("github_pull_request", result.canonical),
            "observation": observation,
        },
    }


def _wake(wake: dict[str, Any]) -> tuple[str, str, str]:
    """The ``(row id, occurrence, inbox)`` the turn observer reports a wake's turn by."""
    rest = wake["id"][len("evt_") :]
    return rest[:16], rest[17:], ADDRESS


def _monitor(**budgets: int) -> MonitorState:
    return MonitorState(
        kind="github_pull_request",
        target=PR,
        objective="review_ready",
        created_ts=DAY,
        budgets=MonitorBudgets(**budgets),
    )


class _World:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.wall = [DAY + 3600.0]
        self.inbox = _Inbox()
        self.holder = _Holder(LISTED)
        self.stopped: list[tuple[str, MonitorState]] = []
        self.source = self.start()

    def start(self) -> mcp_source.McpSource:
        async def told(row: dict[str, Any], monitor: MonitorState) -> None:
            self.stopped.append((row["id"], monitor))

        return _source(
            self.tmp_path,
            self.inbox,
            _Holders({SERVER: self.holder}),
            wall=self.wall,
            sleep=_halt,
            on_watch_stop=told,
        )

    async def arm(self, monitor: MonitorState) -> str:
        state = {**pr_watch.new_state(monitor), "slot": "chat-1"}
        held = await self.source.subscribe(
            SESSION,
            ADDRESS,
            SERVER,
            "pull_request.changed",
            {"url": PR, "interval_secs": monitor.cadence_secs},
            "",
            kind=SOURCE_WATCH,
            state=state,
        )
        return str(held["id"])

    async def page(self, row_id: str, *events: dict[str, Any], after: float = 0.0) -> None:
        self.wall[0] += after
        await self.source.on_page(row_id, list(events), f"c{self.wall[0]}", False)
        await _sent(self.source)

    def row(self, row_id: str) -> dict[str, Any]:
        found = self.source._events.get(row_id)
        assert found is not None
        return found

    def watch(self, row_id: str) -> MonitorState:
        found = pr_watch.watch_of(self.row(row_id)["state"])
        assert found is not None
        return found

    def wakes(self) -> list[dict[str, Any]]:
        return [e for e in self.inbox.events if "watch" in (e["data"].get("payload") or {})]


@pytest.mark.asyncio
async def test_it_wakes_as_the_monitor_does_and_stops_on_its_own(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    # Only pending checks moving: recorded, no turn.
    await world.page(row_id, _event(1, facts(passed=(), pending=("build",))))
    assert world.wakes() == []
    # A check fails: one [Monitor wake] turn, with the monitor's envelope.
    await world.page(row_id, _event(2, facts(failed=("test",))), after=300)
    [wake] = world.wakes()
    text = wake["data"]["text"]
    assert text.startswith("[Monitor wake]") and "checks_failed" in text and PR in text
    assert world.watch(row_id).wake_in_flight
    # Its turn starts and ends: charged as a monitor's completion is, with only what
    # this turn added to the chat's billed totals.
    await world.source.watch_turn(*_wake(wake), billed=(900, 400))
    await world.source.watch_turn(*_wake(wake), ended=(MonitorActionDisposition.SUCCESS, 1000, 450))
    monitor = world.watch(row_id)
    assert (monitor.agent_turns, monitor.input_tokens, monitor.output_tokens) == (1, 100, 50)
    assert not monitor.wake_in_flight and monitor.wake_count == 1
    # Merged: the watch stops, turn-free, and its owner is told in the monitor's words.
    merged = facts(failed=())
    merged = PullRequestFacts(**{**merged.__dict__, "state": "merged"})
    await world.page(row_id, _event(3, merged), after=300)
    assert world.row(row_id)["health"] == HEALTH_GONE
    [(stopped_id, stopped)] = world.stopped
    assert stopped_id == row_id and stopped.outcome is MonitorOutcome.SUCCESS
    assert stopped.stopped_reason == "pull_request_merged"
    assert len(world.wakes()) == 1


@pytest.mark.asyncio
async def test_the_agent_turn_budget_stops_it_after_its_last_turn(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor(max_agent_turns=1))
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    await world.source.watch_turn(*_wake(wake))
    await world.source.watch_turn(*_wake(wake), ended=(MonitorActionDisposition.SUCCESS, 1, 1))
    [(_, stopped)] = world.stopped
    assert stopped.outcome is MonitorOutcome.BUDGET
    assert stopped.stopped_reason == "agent_turn_budget"


@pytest.mark.asyncio
async def test_the_turn_accounting_survives_a_restart(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    await world.source.watch_turn(*_wake(wake), billed=(10, 10))
    await world.source.close()
    # A new gateway on the same store: the turn's end still reaches its watch.
    world.source = world.start()
    await world.source.watch_turn(*_wake(wake), ended=(MonitorActionDisposition.SUCCESS, 17, 13))
    monitor = world.watch(row_id)
    assert monitor.agent_turns == 1 and not monitor.wake_in_flight
    assert monitor.input_tokens == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [True, False])
async def test_a_wake_whose_turn_never_reports_stops_the_watch(
    tmp_path: Path, started: bool
) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    if started:
        await world.source.watch_turn(*_wake(wake))
    await world.source.close()
    world.source = world.start()
    await world.page(row_id, after=MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS - 60)
    assert world.stopped == []
    await world.page(row_id, after=120)
    [(_, stopped)] = world.stopped
    assert stopped.outcome is MonitorOutcome.BLOCKED
    assert stopped.stopped_reason == MONITOR_STOP_COMPLETION_UNAVAILABLE


@pytest.mark.asyncio
async def test_provider_errors_do_not_extend_an_in_flight_wakes_deadline(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    await world.source.watch_turn(*_wake(wake))
    world.wall[0] += MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS - 1
    assert not await world.source.on_error(row_id, "transient", TEMPORARY, provider="transient")
    world.wall[0] += 1
    assert await world.source.on_error(row_id, "transient", TEMPORARY, provider="transient")
    [(_, stopped)] = world.stopped
    assert stopped.stopped_reason == MONITOR_STOP_COMPLETION_UNAVAILABLE
    assert pr_watch.flight_of(world.row(row_id)["state"]) is None


def test_an_incomplete_condition_list_masks_nothing_and_clears_nothing() -> None:
    monitor = _monitor()
    state = pr_watch.new_state(monitor)
    read = facts(failed=("test", "lint"))
    step = pr_watch.on_page(state, [_event(1, read)], target=PR, now=DAY)
    assert step.wake is not None
    occurrence = step.wake["occurrence"]
    step = pr_watch.turn_started(step.state, occurrence, ADDRESS, now=DAY)
    step = pr_watch.turn_ended(
        step.state,
        ADDRESS,
        MonitorActionDisposition.SUCCESS,
        occurrence=occurrence,
        input_tokens=1,
        output_tokens=1,
        now=DAY + 1,
    )
    before = pr_watch.watch_of(step.state)
    assert before is not None and before.coalesce_alerted
    # A cut list that names only one of the two red checks.
    cut = _event(2, facts(failed=("test",), comments="c9"), complete=False)
    step = pr_watch.on_page(step.state, [cut], target=PR, now=DAY + 600)
    after = pr_watch.watch_of(step.state)
    assert after is not None
    assert set(before.coalesce_alerted) <= set(after.coalesce_alerted)
    for key, at in before.coalesce_alerted.items():
        assert after.coalesce_alerted[key] >= at


@pytest.mark.asyncio
async def test_a_failed_read_that_can_heal_never_ends_the_watch(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor(max_provider_errors=2))
    await world.page(row_id, _event(1, facts(pending=("build",), passed=())))
    assert not await world.source.on_error(row_id, "transient", TEMPORARY, provider="transient")
    assert world.watch(row_id).consecutive_provider_errors == 1
    assert not await world.source.on_error(row_id, "transient", TEMPORARY, provider="transient")
    assert world.watch(row_id).consecutive_provider_errors == 2
    assert await world.source.on_error(row_id, "not_found", TEMPORARY, provider="not_found")
    [(_, stopped)] = world.stopped
    assert stopped.outcome is MonitorOutcome.BLOCKED


@pytest.mark.asyncio
async def test_access_lost_stops_it_with_the_monitors_reason(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(pending=("build",), passed=())))
    assert await world.source.on_error(row_id, "forbidden", ENDING, provider="authorization")
    [(_, stopped)] = world.stopped
    assert stopped.stopped_reason == "provider_authorization"


@pytest.mark.asyncio
async def test_a_build_that_reads_only_event_rows_never_loads_a_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.source.close()
    world.holder.polls.clear()
    # As a build that knows event rows and not watch rows polls: event rows only.
    monkeypatch.setattr(mcp_source, "POLLED_KINDS", (SOURCE_MCP,))
    world.source = world.start()
    await world.source.start()
    assert row_id not in world.holder.polls
    assert (await world.source.rows(SESSION, ADDRESS))["rows"] == []
    assert not await world.source.cancel(SESSION, ADDRESS, row_id)
    assert world.inbox.events == []
    assert json.loads(json.dumps(world.row(row_id)["source"]))["kind"] == SOURCE_WATCH


def test_the_first_reading_decides_at_once() -> None:
    state = pr_watch.new_state(_monitor())
    first = _event(0, facts(failed=("test",)))["data"]
    state[pr_watch.OBSERVED] = {
        "observation": first["observation"],
        "facts": first["facts"],
        "new": True,
    }
    step = pr_watch.on_page(state, [], target=PR, now=DAY)
    assert step.wake is not None
    monitor = pr_watch.watch_of(step.state)
    assert monitor is not None
    assert monitor.last_observation_status is MonitorObservationStatus.ACTIONABLE
    assert H1 != H2


@pytest.mark.asyncio
async def test_a_turn_whose_approval_went_unanswered_stops_the_watch(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    await world.source.watch_turn(*_wake(wake), billed=(0, 0))
    ended = (MonitorActionDisposition.APPROVAL_STALL, 1, 1)
    await world.source.watch_turn(*_wake(wake), ended=ended)
    [(_, stopped)] = world.stopped
    assert stopped.outcome is MonitorOutcome.BLOCKED
    assert stopped.stopped_reason == MONITOR_STOP_APPROVAL_STALL


@pytest.mark.asyncio
async def test_a_watch_armed_again_wakes_under_new_inbox_ids(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    await world.source.cancel(SESSION, ADDRESS, row_id)
    again = MonitorState(**{**_monitor().__dict__, "created_ts": DAY + 1})
    assert await world.arm(again) == row_id
    await world.page(row_id, _event(2, facts(failed=("test",))))
    ids = [wake["id"] for wake in world.wakes()]
    assert len(ids) == 2 and len(set(ids)) == 2


@pytest.mark.asyncio
async def test_a_good_page_after_trouble_reads_live_again(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.source.on_trouble([row_id], "the server is away")
    assert world.row(row_id)["health"] == HEALTH_RETRYING
    await world.page(row_id, after=1)
    assert world.row(row_id)["health"] == HEALTH_OK


def _live_state(watch: MonitorState) -> dict[str, Any]:
    """The fields both drivers own, as the monitor loop records them."""
    kept = {
        "probe_count", "last_decision", "last_observation_status",
        "last_observation_reason_code", "provider_error_count",
        "consecutive_provider_errors", "last_provider_error", "last_fingerprint",
        "last_wake_fingerprint", "last_wake_reason_code", "coalesce_windows",
        "coalesce_alerted", "wake_count", "agent_turns", "outcome", "stopped_reason",
        "token_usage_known",
    }  # fmt: skip
    return {name: getattr(watch, name) for name in sorted(kept)}


@pytest.mark.asyncio
async def test_the_loop_and_the_event_service_reach_the_same_state(tmp_path: Path) -> None:
    """One sequence through ``apply_monitor_probe`` and through ``pr_watch``: a pending
    read, a red check, a read the cooldown skipped, a supplemental read error, the
    same red again, a provider error, and red past the re-alert interval."""
    from unittest.mock import AsyncMock

    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.monitoring.github_provider_errors import REASON_SHARED_COOLDOWN
    from kiro_crew.monitoring.models import (
        DEFAULT_MONITOR_REALERT_SECS,
        MonitorActionCompletion,
        MonitorObservation,
        MonitorProbeResult,
        ProviderErrorKind,
    )

    pending = build_pull_request_probe_result(facts(passed=(), pending=("build",)))
    red = build_pull_request_probe_result(facts(failed=("test",)))
    skipped = MonitorProbeResult(
        canonical={},
        observation=MonitorObservation(
            "",
            MonitorObservationStatus.PROVIDER_ERROR,
            provider_error=ProviderErrorKind.RATE_LIMITED,
            reason_code=REASON_SHARED_COOLDOWN,
        ),
    )
    failed = MonitorProbeResult(
        canonical={},
        observation=MonitorObservation(
            "",
            MonitorObservationStatus.PROVIDER_ERROR,
            provider_error=ProviderErrorKind.TRANSIENT,
            reason_code="supplemental_transient",
        ),
    )
    steps: list[tuple[float, str, MonitorProbeResult]] = [
        (0.0, "page", pending),
        (300.0, "page", red),
        (600.0, "error", skipped),
        (900.0, "error", failed),
        (1200.0, "page", red),
        (1500.0, "error", failed),
        (DEFAULT_MONITOR_REALERT_SECS + 2000.0, "page", red),
    ]
    service = AutoNudgeService(base_dir=tmp_path / "loop", on_monitor_tick=AsyncMock())
    try:
        loop = await service.add_monitor(
            slot_key="chat-1",
            kind="github_pull_request",
            target=PR,
            objective="review_ready",
            cadence_secs=300,
            budgets=MonitorBudgets(max_runtime_secs=604_800),
            now=DAY,
        )
        assert loop.monitor is not None
        gen = loop.monitor.config_generation
        state = pr_watch.new_state(_monitor(max_runtime_secs=604_800))
        for at, how, result in steps:
            now = DAY + at
            verdict = await service.apply_monitor_probe(
                loop.id, result, now=now, config_generation=gen
            )
            if how == "page":
                event = _event(int(at), facts())
                event["data"]["observation"] = observation_payload(result.observation)
                step = pr_watch.on_page(state, [event], target=PR, now=now)
            else:
                error = result.observation
                said = (
                    pr_watch.SERVER_COOLDOWN_REASON
                    if error.reason_code == REASON_SHARED_COOLDOWN
                    else error.reason_code
                )
                assert error.provider_error is not None
                step = pr_watch.on_provider_error(state, error.provider_error.value, said, now=now)
            assert step.decision is verdict.decision, (at, how)
            state = step.state
            if verdict.decision is MonitorDecision.WAKE_ACTIONABLE:
                live = service._loops[loop.id].monitor
                assert live is not None
                await service.record_monitor_turn_completion(
                    MonitorActionCompletion(
                        monitor_id=loop.id,
                        fingerprint=live.last_wake_fingerprint,
                        disposition=MonitorActionDisposition.SUCCESS,
                        completed_ts=now,
                        input_tokens=1,
                        output_tokens=1,
                    )
                )
                assert step.wake is not None
                state = pr_watch.turn_started(
                    state, step.wake["occurrence"], ADDRESS, now=now, billed=(0, 0)
                ).state
                state = pr_watch.turn_ended(
                    state,
                    ADDRESS,
                    MonitorActionDisposition.SUCCESS,
                    occurrence=step.wake["occurrence"],
                    input_tokens=1,
                    output_tokens=1,
                    now=now,
                ).state
        live = service._loops[loop.id].monitor
        watched = pr_watch.watch_of(state)
        assert live is not None and watched is not None
        assert _live_state(watched) == _live_state(live)
    finally:
        service.stop()


class _TurnSource:
    """A source whose watch row *owned* takes the wakes; *fail* end writes raise."""

    def __init__(self, owned: str = "evs_0123456789ab", fail: int = 0) -> None:
        self.owned = owned
        self.fail = fail
        self.calls: list[tuple[Any, ...]] = []

    async def watch_turn(self, row_id: str, occurrence: str, chat: str, **kw: Any) -> bool:
        await asyncio.sleep(0)
        self.calls.append((row_id, occurrence, chat, kw))
        if "ended" in kw and self.fail:
            self.fail -= 1
            raise OSError("the store is busy")
        return row_id == self.owned

    def ends(self) -> list[str]:
        return [call[1] for call in self.calls if "ended" in call[3]]

    def wakes(self, chat: str) -> bool:
        return False

    def journal(self, drain: Any) -> None:
        self.drain = drain


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> Any:
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes
    from kiro_crew.dashboard import mcp_watch_turns

    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox=ADDRESS))
    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [])
    monkeypatch.setattr(mcp_watch_turns, "_RUNNING", {})
    monkeypatch.setattr(mcp_watch_turns, "_KEPT", [])
    monkeypatch.setattr(mcp_watch_turns, "_STALLED", set())
    # No wait between retries: the test waits on the stored end, not on time.
    monkeypatch.setattr(mcp_watch_turns, "RETRY_SECS", (0.0, 0.0))  # flake-ok: zero delays
    return mcp_watch_turns


def _slot(**kw: Any) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        **{"key": "chat-1", "_last_stop_reason": "end_turn", "_billed_usage": None, **kw}
    )


WAKE_ID = "evt_evs_0123456789ab_w9_3"


def _took(delivered: Any) -> dict[str, Any]:
    return {"meta": {"inboxDeliveryId": delivered}}


@pytest.mark.asyncio
async def test_the_turn_observer_settles_only_the_wake_its_turn_took(turns: Any) -> None:
    source = _TurnSource()
    turns._SOURCE[:] = [source]
    slot = _slot()
    # A turn that took no wake (a person's message, a turn after a restart) settles nothing.
    await turns.admitted(slot, _took("msg-1"))
    turns.retired(slot)
    assert source.calls == []
    # An approval in a slot that runs no watch wake keeps nothing.
    turns.approval_stalled("chat-1")
    assert turns._STALLED == set()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.approval_stalled("chat-1")
    turns.retired(slot)
    await async_wait_until(lambda: len(source.calls) == 2)
    assert source.calls[0][:3] == ("evs_0123456789ab", "w9_3", ADDRESS)
    # Nothing billed into the restored slot yet: this turn's charge starts from zero.
    assert source.calls[0][3]["billed"] == (0, 0)
    assert source.calls[1][:2] == ("evs_0123456789ab", "w9_3")
    assert source.calls[1][3]["ended"][0] is MonitorActionDisposition.APPROVAL_STALL
    await async_wait_until(lambda: turns._KEPT == [] and turns._RUNNING == {})


@pytest.mark.asyncio
async def test_a_watch_wake_batched_after_another_rows_event_is_found(turns: Any) -> None:
    source = _TurnSource()
    turns._SOURCE[:] = [source]
    slot = _slot()
    await turns.admitted(slot, _took(["evt_evs_ffffffffffff_e1", WAKE_ID]))
    assert turns._RUNNING[("chat-1", id(slot))]["wakes"] == [("evs_0123456789ab", "w9_3")]


@pytest.mark.asyncio
async def test_an_answered_approval_is_no_stall(turns: Any) -> None:
    source = _TurnSource()
    turns._SOURCE[:] = [source]
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.approval_stalled("chat-1")
    turns.approval_answered("chat-1")
    turns.retired(slot)
    await async_wait_until(lambda: len(source.calls) == 2)
    assert source.calls[1][3]["ended"][0] is MonitorActionDisposition.SUCCESS


@pytest.mark.asyncio
async def test_an_idle_chats_failed_end_write_is_retried(turns: Any) -> None:
    source = _TurnSource(fail=1)
    turns._SOURCE[:] = [source]
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.retired(slot)
    # No later turn in this chat: the bounded retry stores the end.
    await async_wait_until(lambda: source.ends() == ["w9_3", "w9_3"])
    await async_wait_until(lambda: turns._KEPT == [])


@pytest.mark.asyncio
async def test_an_idle_chats_end_kept_across_a_rebind_is_stored_at_bind(turns: Any) -> None:
    old, new = _TurnSource(), _TurnSource()
    await turns.bind(old)
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    # MCP sharing is switched while the turn runs: the source is closed and made again.
    turns.unbind(old)
    turns.retired(slot)
    await turns.bind(new)
    assert new.ends() == ["w9_3"]
    assert new.calls[0][3]["ended"][0] is MonitorActionDisposition.SUCCESS
    assert turns._KEPT == []


@pytest.mark.asyncio
async def test_a_wake_turn_started_with_no_source_is_told_at_bind(turns: Any) -> None:
    source = _TurnSource()
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.retired(slot)
    await turns.bind(source)
    assert [("billed" in call[3], call[1]) for call in source.calls] == [
        (True, "w9_3"),
        (False, "w9_3"),
    ]
    assert turns._KEPT == [] and turns._RUNNING == {}


@pytest.mark.asyncio
async def test_a_next_wake_in_the_chat_keeps_the_earlier_unstored_end(turns: Any) -> None:
    source = _TurnSource(fail=3)
    turns._SOURCE[:] = [source]
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.retired(slot)
    await async_wait_until(lambda: len(source.ends()) == 3)
    await turns.admitted(slot, _took("evt_evs_0123456789ab_w10_4"))
    turns.retired(slot)
    await async_wait_until(lambda: sorted(set(source.ends())) == ["w10_4", "w9_3"])
    await async_wait_until(lambda: turns._KEPT == [])


@pytest.mark.asyncio
async def test_two_flushes_at_once_store_an_end_once(turns: Any) -> None:
    source = _TurnSource()
    slot = _slot()
    await turns.admitted(slot, _took(WAKE_ID))
    turns.retired(slot)
    turns._SOURCE[:] = [source]
    await asyncio.gather(turns.flush(), turns.flush())
    assert source.ends() == ["w9_3"]


async def _red_wake(world: "_World") -> tuple[str, str]:
    """A watch on *world* with one wake in flight: its row id and its inbox delivery id."""
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    return row_id, str(wake["id"])


@pytest.mark.asyncio
async def test_a_source_closed_mid_scan_leaves_a_mixed_deliverys_wake_to_the_next(
    tmp_path: Path, turns: Any
) -> None:
    world = _World(tmp_path)
    row_id, wake_id = await _red_wake(world)
    old = world.source
    asked = old.watch_turn

    async def closed_first(*args: Any, **kw: Any) -> bool:
        # MCP sharing restarts as the first row of the delivery is looked up.
        turns.unbind(old)
        await old.close()
        return await asked(*args, **kw)

    old.watch_turn = closed_first  # type: ignore[method-assign]
    turns._SOURCE[:] = [old]
    slot = _slot()
    await turns.admitted(slot, _took(["evt_evs_ffffffffffff_e1", wake_id]))
    world.source = world.start()
    await turns.bind(world.source)
    turns.retired(slot)
    # The chat stays idle: the next source alone settles the wake.
    await async_wait_until(lambda: world.watch(row_id).agent_turns == 1)
    assert not world.watch(row_id).wake_in_flight


@pytest.mark.asyncio
async def test_a_source_closed_before_the_end_write_keeps_the_end(
    tmp_path: Path, turns: Any
) -> None:
    world = _World(tmp_path)
    row_id, wake_id = await _red_wake(world)
    old = world.source
    asked = old.watch_turn
    answered: list[Any] = []

    async def told(*args: Any, **kw: Any) -> bool:
        try:
            answer = await asked(*args, **kw)
        except Exception as error:
            answer = error
        if "ended" in kw:
            answered.append(answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    old.watch_turn = told  # type: ignore[method-assign]
    turns._SOURCE[:] = [old]
    slot = _slot()
    await turns.admitted(slot, _took(wake_id))
    # Closed while still bound: the turn's end reaches a source that can store nothing.
    await old.close()
    turns.retired(slot)
    await async_wait_until(lambda: bool(answered) and not any(t["busy"] for t in turns._KEPT))
    turns.unbind(old)
    world.source = world.start()
    await turns.bind(world.source)
    assert world.watch(row_id).agent_turns == 1
    assert not world.watch(row_id).wake_in_flight


@pytest.mark.asyncio
async def test_bind_returns_once_a_turn_claimed_on_the_old_source_is_stored(
    tmp_path: Path, turns: Any
) -> None:
    world = _World(tmp_path)
    row_id, wake_id = await _red_wake(world)
    old = world.source
    asked = old.watch_turn
    gate = asyncio.Event()

    async def slow_end(*args: Any, **kw: Any) -> bool:
        if "ended" in kw:
            await gate.wait()
        return await asked(*args, **kw)

    old.watch_turn = slow_end  # type: ignore[method-assign]
    turns._SOURCE[:] = [old]
    slot = _slot()
    await turns.admitted(slot, _took(wake_id))
    turns.retired(slot)
    await async_wait_until(lambda: bool(turns._KEPT) and turns._KEPT[0]["busy"])
    # The next source is bound while the old one still writes the end.
    bound = asyncio.ensure_future(turns.bind(world.start()))
    await asyncio.sleep(0)
    gate.set()
    await bound
    # Its watches poll again only now, and the end is already stored.
    assert world.watch(row_id).agent_turns == 1


@pytest.mark.asyncio
async def test_an_other_wakes_end_does_not_settle_the_owed_one(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    await world.page(row_id, _event(1, facts(failed=("test",))))
    [wake] = world.wakes()
    row, occurrence, chat = _wake(wake)
    await world.source.watch_turn(row, occurrence, chat, billed=(0, 0))
    ended = (MonitorActionDisposition.SUCCESS, 1, 1)
    await world.source.watch_turn(row, "w0_1", chat, ended=ended)
    assert world.watch(row_id).wake_in_flight


@pytest.mark.asyncio
async def test_the_same_arming_is_one_watch_and_other_settings_are_refused(
    tmp_path: Path,
) -> None:
    from kiro_crew.events.api import Refused

    world = _World(tmp_path)
    row_id = await world.arm(_monitor())
    assert await world.arm(_monitor()) == row_id
    with pytest.raises(Refused) as refused:
        await world.arm(MonitorState(**{**_monitor().__dict__, "wake_on_terminal": True}))
    assert refused.value.code == "settings_differ"
    assert world.watch(row_id).wake_on_terminal is False


def test_a_head_change_survives_a_page_that_comes_while_a_turn_runs() -> None:
    state = pr_watch.new_state(_monitor())
    step = pr_watch.on_page(state, [_event(1, facts(failed=("test",)))], target=PR, now=DAY)
    assert step.wake is not None
    pushed = _event(2, facts(head=H2, passed=(), pending=("test",)))
    pushed["data"]["observation"]["head_changed"] = True
    later = _event(3, facts(head=H2, failed=("test",)))
    state = pr_watch.on_page(step.state, [pushed], target=PR, now=DAY + 60).state
    state = pr_watch.on_page(state, [later], target=PR, now=DAY + 120).state
    assert state[pr_watch.OBSERVED]["observation"]["head_changed"] is True


def test_a_cut_list_stamps_only_what_it_named() -> None:
    state = pr_watch.new_state(_monitor())
    step = pr_watch.on_page(state, [_event(1, facts(failed=("test",)))], target=PR, now=DAY)
    before = pr_watch.watch_of(step.state)
    assert before is not None
    old = dict(before.coalesce_alerted)
    assert step.wake is not None
    owed = step.wake["occurrence"]
    step = pr_watch.turn_started(step.state, owed, ADDRESS, now=DAY)
    step = pr_watch.turn_ended(
        step.state,
        ADDRESS,
        MonitorActionDisposition.SUCCESS,
        occurrence=owed,
        input_tokens=None,
        output_tokens=None,
        now=DAY,
    )
    cut = _event(2, facts(failed=("lint",)), complete=False)
    cut["data"]["observation"]["conditions"] = [
        c for c in cut["data"]["observation"]["conditions"] if c["key"] == "red:lint"
    ]
    after = pr_watch.watch_of(
        pr_watch.on_page(step.state, [cut], target=PR, now=DAY + 7 * 3600).state
    )
    assert after is not None
    for key, at in old.items():
        assert after.coalesce_alerted.get(key) == at


def test_the_runtime_budget_reads_awake_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock(DAY)
    clock.install(monkeypatch, model)
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: 0.0)
    monitor = _monitor(max_runtime_secs=3600)
    state = pr_watch.new_state(monitor)
    quiet = _event(1, facts(passed=(), pending=("build",)))
    state = pr_watch.on_page(state, [quiet], target=PR, now=DAY).state
    # The host sleeps two hours: the wall clock moves, awake time does not.
    clock.advance(7200)
    step = pr_watch.on_page(state, [], target=PR, now=clock.time())
    assert step.stopped is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "reason"),
    [
        (lambda: facts(passed=("build",)), "review_ready"),
        (
            lambda: PullRequestFacts(**{**facts().__dict__, "state": "merged"}),
            "pull_request_merged",
        ),
    ],
)
async def test_a_first_page_that_finishes_the_watch_is_a_finished_watch(
    tmp_path: Path, first: Any, reason: str
) -> None:
    from kiro_crew.monitoring.models import MonitorBudgets as _Budgets

    world = _World(tmp_path)
    ready = first()
    if ready.state == "open":
        ready = PullRequestFacts(**{**ready.__dict__, "review_decision": "approved"})
        ready = PullRequestFacts(**{**ready.__dict__, "mergeability": "mergeable"})
    page = [_event(0, ready)]

    class _FirstPage(_Holder):
        def add(self, row_id: str, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
            first = super().add(row_id, *a, **kw)
            first.clear()

            async def poll() -> None:
                assert await world.source.on_page(row_id, page, "c0", False) == STORED
                first.set()

            import asyncio

            asyncio.ensure_future(poll())
            return first

    world.holder = _FirstPage(LISTED)
    world.source = world.start()
    monitor = MonitorState(**{**_monitor().__dict__, "budgets": _Budgets()})
    held = await world.source.subscribe(
        SESSION,
        ADDRESS,
        SERVER,
        "pull_request.changed",
        {"url": PR, "interval_secs": 300, "start": "current"},
        "",
        kind=SOURCE_WATCH,
        state={**pr_watch.new_state(monitor), "slot": "chat-1"},
    )
    assert held["finished"] == reason
    row = world.row(str(held["id"]))
    assert row["health"] == HEALTH_GONE
    [(_, stopped)] = world.stopped
    assert stopped.stopped_reason == reason


@pytest.mark.asyncio
async def test_a_first_poll_error_counts_against_the_watch(tmp_path: Path) -> None:
    world = _World(tmp_path)
    row_id = await world.arm(_monitor(max_provider_errors=1))
    assert await world.source.on_error(row_id, "not_found", TEMPORARY, provider="not_found")
    [(_, stopped)] = world.stopped
    assert stopped.outcome is MonitorOutcome.BLOCKED


def test_the_runtime_budget_runs_before_any_read() -> None:
    state = pr_watch.new_state(_monitor(max_runtime_secs=60))
    step = pr_watch.on_page(state, [], target=PR, now=DAY + 3600)
    assert step.stopped is not None and step.stopped.stopped_reason == "runtime_budget"


@pytest.mark.asyncio
async def test_a_chat_reopened_while_its_old_wake_turn_cancels_keeps_that_turns_end(
    turns: Any,
) -> None:
    """A chat closed and opened again: the old slot's running record is kept beside the new one's."""
    source = _TurnSource()
    turns._SOURCE[:] = [source]
    old = _slot(_turn_in_flight_generation=1)
    await turns.admitted(old, _took(WAKE_ID))
    # Closed and opened again under the same key; a turn starts in the new slot.
    new = _slot(_turn_in_flight_generation=1)
    await turns.admitted(new, _took("evt_evs_0123456789ab_w9_4"))
    turns.retired(old)  # The old turn finishes cancelling.
    await async_wait_until(lambda: "w9_3" in source.ends())
    assert source.ends() == ["w9_3"], "the new turn's end is its own, still to come"
    turns.retired(new)
    await async_wait_until(lambda: source.ends() == ["w9_3", "w9_4"])

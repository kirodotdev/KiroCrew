"""``monitor_start(deliver: "events")``: a gated pull-request watch on the Event service.

The row's ticks run the gated loop's own rules (``monitoring.gated_tick``); these tests
drive :mod:`kiro_crew.events.pr_watch_gated` with stubbed readings, and the tool's
refusals and the per-row permission ceiling.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from kiro_crew.events import pr_watch, pr_watch_gated
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MonitorActionDisposition,
    MonitorCreationSurface,
    MonitorState,
)
from kiro_crew.monitoring.registry import REVIEW_READY
from kiro_crew.probes import GH_PR, gh_pr

PR = "https://github.com/acme/widgets/pull/42"
SUBJECT = "acme/widgets#42"
DAY = 1_800_000_000.0
MESSAGE = f"Watch {PR} and fix what breaks."
RED = (gh_pr.CheckRow("CI / Lint", "Lint", "failing", "2026-09-25T01:00:00Z"),)
GREEN = (gh_pr.CheckRow("CI / Lint", "Lint", "passing", "2026-09-25T01:00:00Z"),)
PROBE = json.dumps({"repo": "acme/widgets", "pr": 42, "host": "github.com"})


def _reading(
    *, checks: tuple[Any, ...] = GREEN, status: str = gh_pr.STATUS_OK, state: str = "OPEN"
) -> gh_pr.PrObservation:
    return gh_pr.PrObservation(
        repo="acme/widgets",
        pr=42,
        host="github.com",
        status=status,
        observed_at=DAY,
        incomplete=() if status == gh_pr.STATUS_OK else ("checks page 1 unread",),
        state=state,
        head="a" * 40,
        merged_at="2026-12-30T01:00:00Z" if state == "MERGED" else "",
        checks=checks,
        checks_complete=True,
        mergeability="MERGEABLE",
        merge_state="CLEAN",
        remarks=(),
        remarks_total=0,
    )


def _state(**loop: Any) -> dict[str, Any]:
    monitor = MonitorState(
        kind=GH_PR,
        target=SUBJECT,
        objective=REVIEW_READY,
        created_ts=DAY,
        creation_surface=MonitorCreationSurface.DASHBOARD,
        cadence_secs=loop.pop("cadence", 60),
    )
    state = pr_watch_gated.new_state(
        monitor,
        row_hint="gw1",
        slot_key="chat-1",
        message=MESSAGE,
        judge=loop.pop("judge", {"wake_when": "a person asks for a change"}),
        max_cycles=loop.pop("max_cycles", 0),
        max_runtime_secs=loop.pop("max_runtime_secs", 0),
        probe=PROBE,
        now=DAY,
    )
    return state


class _Forge:
    def __init__(self, *readings: Any) -> None:
        self.readings = list(readings)
        self.asked: list[str] = []

    async def __call__(self, probe: str) -> Any:
        self.asked.append(probe)
        return self.readings.pop(0) if self.readings else None


def _change() -> list[dict[str, Any]]:
    return [{"eventId": "e", "data": {"subject": PR, "change": "facts"}}]


async def _page(
    state: dict[str, Any], forge: _Forge, *, at: float, change: bool = True, compose: Any = None
) -> Any:
    return await pr_watch_gated.on_page(
        state, _change() if change else [], target=PR, now=at, fetch=forge, compose=compose
    )


def _delivered(step: Any, at: float) -> dict[str, Any]:
    """The wake's turn starts and ends: the loop's delivered fire."""
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=at)
    ended = pr_watch_gated.turn_ended(
        started.state,
        "inbox:chat",
        MonitorActionDisposition.SUCCESS,
        occurrence=occurrence,
        now=at,
    )
    return ended.state


def _loop(state: dict[str, Any]) -> Any:
    loop = pr_watch_gated._loop_of(state)
    assert loop is not None
    return loop


@pytest.fixture(autouse=True)
def _no_judge(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No judge lane: the judge-less rules decide unless a test says otherwise."""

    async def none(_host: Any, _loop: Any) -> bool | None:
        return None

    _floor_monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", none)


@pytest.fixture(autouse=True)
def _fresh_process_maps(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test is its own gateway process: no anchor or re-read count carries over."""
    _floor_monkeypatch.setattr(pr_watch_gated, "_ANCHORS", {})
    _floor_monkeypatch.setattr(pr_watch_gated, "_REREADS", {}, raising=False)

    async def admitted() -> bool:
        return True

    # Host memory admits every tick unless a test says otherwise.
    _floor_monkeypatch.setattr(pr_watch_gated, "read_admission", admitted, raising=False)


@pytest.mark.asyncio
async def test_a_new_reading_wakes_with_the_owner_s_message_and_charges_at_turn_start() -> None:
    forge = _Forge(_reading())
    step = await _page(_state(), forge, at=DAY + 60)
    assert step.wake is not None
    assert step.wake["text"].startswith("[auto-nudge cycle 1]")
    assert step.wake["text"].endswith(MESSAGE)
    assert _loop(step.state).cycle_count == 0, "a wake no turn took charges nothing"
    state = _delivered(step, DAY + 61)
    assert _loop(state).cycle_count == 1


@pytest.mark.asyncio
async def test_the_same_whole_reading_is_quiet_and_counts_toward_the_floor() -> None:
    forge = _Forge(_reading(), _reading())
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    step = await _page(state, forge, at=DAY + 120, change=False)
    assert step.wake is None
    monitor = _loop(step.state).monitor
    assert (monitor.quiet_ticks, monitor.quiet_streak) == (1, 1)


@pytest.mark.asyncio
async def test_a_quiet_poll_before_the_interval_reads_nothing() -> None:
    forge = _Forge(_reading())
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    step = await _page(state, forge, at=DAY + 90, change=False)
    assert step.wake is None and forge.asked == [forge.asked[0]]


@pytest.mark.asyncio
async def test_a_new_red_check_wakes_whatever_the_judge_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def quiet(_host: Any, _loop: Any) -> bool | None:
        return True

    forge = _Forge(_reading(), _reading(checks=RED))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", quiet)
    step = await _page(state, forge, at=DAY + 120)
    assert step.wake is not None
    assert any("blocker not present at the last delivery" in line for line in step.notices)


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "wakes"), [(True, False), (False, True)])
async def test_the_judge_decides_a_changed_reading(
    monkeypatch: pytest.MonkeyPatch, answer: bool, wakes: bool
) -> None:
    """A quiet verdict skips the turn; a wake, an unsure or a failed one (all False) spends it."""

    async def judged(_host: Any, _loop: Any) -> bool | None:
        return answer

    forge = _Forge(_reading())
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", judged)
    forge.readings = [dataclasses.replace(_reading(), review_decision="CHANGES_REQUESTED")]
    step = await _page(state, forge, at=DAY + 120)
    assert (step.wake is not None) is wakes


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [None, "unavailable", "partial"])
async def test_a_failed_or_short_read_never_quiets_or_clears_a_blocker(failed: Any) -> None:
    forge = _Forge(_reading(checks=RED))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    assert _loop(state).monitor.delivered_failed_checks == ["CI / Lint"]
    after = (
        None
        if failed is None
        else _reading(
            checks=(),
            status=gh_pr.STATUS_PARTIAL if failed == "partial" else gh_pr.STATUS_UNAVAILABLE,
        )
    )
    forge.readings.append(after)
    step = await _page(state, forge, at=DAY + 120)
    assert step.wake is not None, "an unread board spends the turn"
    state = _delivered(step, DAY + 121)
    assert _loop(state).monitor.delivered_failed_checks == ["CI / Lint"]


@pytest.mark.asyncio
async def test_a_failed_read_is_the_kernel_s_fallback_and_asks_no_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[Any] = []

    async def judged(_host: Any, loop: Any) -> bool | None:
        asked.append(loop)
        return None

    forge = _Forge(_reading())
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", judged)
    forge.readings.append(_reading(checks=(), status=gh_pr.STATUS_UNAVAILABLE))
    step = await _page(state, forge, at=DAY + 120)
    assert step.wake is not None and asked == []
    assert _loop(step.state).monitor.gate_fallbacks == 1


@pytest.mark.asyncio
async def test_the_floor_debt_survives_a_restart_and_is_delivered_without_a_read() -> None:
    forge = _Forge(*[_reading() for _ in range(12)])
    state = _delivered(await _page(_state(judge={}), forge, at=DAY + 60), DAY + 61)
    at = DAY + 60
    step = None
    for _ in range(10):
        at += 60
        step = await _page(state, forge, at=at, change=False)
        state = step.state
        if step.wake is not None:
            break
    assert step is not None and step.wake is not None, "the tenth quiet tick delivers"
    assert _loop(state).monitor.floor_fire_pending is True
    # The turn never starts (the gateway stopped); the row is read anew after a restart.
    reread = json.loads(json.dumps(state))
    reread.pop(FLIGHT)
    asked = len(forge.asked)
    owed = await _page(reread, forge, at=at + 60, change=False)
    assert owed.wake is not None and len(forge.asked) == asked, "owed, so no read"
    state = _delivered(owed, at + 61)
    assert _loop(state).monitor.floor_fire_pending is False
    assert _loop(state).monitor.floor_ticks == 1


@pytest.mark.asyncio
async def test_a_wake_no_turn_ever_takes_keeps_its_debt_owed() -> None:
    forge = _Forge(_reading(), _reading())
    step = await _page(_state(), forge, at=DAY + 60)
    later = DAY + 60 + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS + 1
    again = await _page(step.state, forge, at=later)
    assert _loop(again.state).cycle_count == 0
    assert again.wake is not None, "the next tick delivers again"


@pytest.mark.asyncio
async def test_a_merge_gives_one_final_turn_then_the_watch_ends() -> None:
    # The third reading is the settlement's re-read, which confirms the merge.
    forge = _Forge(_reading(), _reading(state="MERGED"), _reading(state="MERGED"))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    final = await _page(state, forge, at=DAY + 120)
    assert final.wake is not None
    assert final.wake["text"].startswith("[monitor finished] PR acme/widgets#42 merged at")
    state = _delivered(final, DAY + 121)
    ended = await _page(state, forge, at=DAY + 180, change=False)
    assert ended.stopped is not None
    assert ended.stopped.stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON


@pytest.mark.asyncio
async def test_max_cycles_counts_delivered_turns() -> None:
    forge = _Forge(_reading(), _reading(checks=RED))
    state = _delivered(await _page(_state(max_cycles=1), forge, at=DAY + 60), DAY + 61)
    step = await _page(state, forge, at=DAY + 120)
    assert step.stopped is not None
    assert step.stopped.stopped_reason == pr_watch_gated.CYCLE_CAP_REASON


@pytest.mark.asyncio
async def test_the_header_and_the_runtime_stop_read_one_clock_across_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock(DAY + 60)
    clock.install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    monkeypatch.setattr(pr_watch_gated, "_ANCHORS", {})
    state = _state(max_runtime_secs=3600)
    forge = _Forge(_reading())
    step = await _page(state, forge, at=DAY + 60)
    assert "60s/3600s" in step.wake["text"] or "3540s" in step.wake["text"]
    # The host sleeps two hours: the wall clock steps, awake time does not.
    clock.advance(7200)
    awake[0] += 60
    reread = json.loads(json.dumps(_delivered(step, DAY + 61)))
    loop = _loop(reread)
    assert pr_watch_gated._elapsed(loop) == pytest.approx(120.0)
    # Past the budget in awake time: the stop and the header agree.
    awake[0] += 3600
    stopped = await _page(_loop_state(reread), _Forge(), at=DAY + 7400, change=False)
    assert stopped.stopped is not None
    assert stopped.stopped.stopped_reason == pr_watch_gated.RUNTIME_BUDGET_REASON


def _loop_state(state: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(state))


def test_a_gated_row_and_a_typed_watch_differ_in_settings() -> None:
    typed = pr_watch.new_state(_loop(_state()).monitor)
    assert not pr_watch.same_settings(_state(), typed)
    assert pr_watch.same_settings(_state(), _state())
    assert not pr_watch.same_settings(_state(), _state(max_cycles=3))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "asked"),
    [
        ({"tool": "kirocrew-core/monitor_start"}, "kirocrew-core/monitor_start"),
        ({}, "kirocrew-core/monitor_watch"),
        ({"tool": "kirocrew-core/shell"}, "kirocrew-core/monitor_watch"),
    ],
)
async def test_a_row_is_judged_by_the_tool_that_armed_it(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], asked: str
) -> None:
    from types import SimpleNamespace

    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver
    from kiro_crew.dashboard import mcp_owned_watch
    from kiro_crew.events.api import SOURCE_WATCH
    from kiro_crew.events.mcp_source import _tool_of

    seen: list[str] = []

    async def owned(*_a: Any, **_k: Any) -> bool:
        return True

    async def slot(*_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(key="chat-1")

    def permitted(_session: str, _agent: str, tool: str, **_k: Any) -> bool:
        seen.append(tool)
        return True

    monkeypatch.setattr(mcp_owned_watch, "registers_owned", owned)
    monkeypatch.setattr(deliver, "_resolve_slot", slot)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    monkeypatch.setattr("kiro_crew.autonudge_authz.loop_hosting_refusal", lambda _slot: "")
    # A row read back from the store after a restart names its tool the same way.
    row = json.loads(json.dumps({"source": {"kind": SOURCE_WATCH}, "state": state}))
    allowed = await mcp_owned_watch.owned_watch_permitted(
        object(), "dashboard:s1", "kirocrew-watch", "agent", "", **_tool_of(row)
    )
    assert allowed is True and seen == [asked]


def test_monitor_start_with_deliver_events_is_refused_without_one_pull_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools.control_parts import monitor

    payload = {
        "message": "m",
        "idle_secs": 300,
        "max_cycles": 0,
        "max_runtime_secs": 60,
        "gate": True,
    }
    said = monitor._events_start(payload, None, watch=None)
    assert said.startswith("Error:") and "ONE GitHub pull request" in said
    said = monitor._events_start({**payload, "gate": False}, None, watch=None)
    assert said.startswith("Error:") and "gate: false" in said


def test_monitor_start_with_deliver_events_is_refused_with_events_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.mcp_tools.control_parts import monitor

    off = SimpleNamespace(
        mcp_gateway=SimpleNamespace(event_subscriptions=SimpleNamespace(enabled=False))
    )
    monkeypatch.setattr(monitor.KiroCrewConfig, "load", staticmethod(lambda: off))
    monkeypatch.setattr(monitor.mcp_core, "directive_capture_active", lambda: False)
    gated = SimpleNamespace(kind=GH_PR, target=SUBJECT)
    payload = {
        "message": "m",
        "idle_secs": 300,
        "max_cycles": 0,
        "max_runtime_secs": 60,
        "gate": True,
    }
    said = monitor._events_start(payload, gated, watch=None)
    assert said.startswith("Error:") and "MCP event subscriptions" in said


@pytest.mark.asyncio
async def test_a_turn_lost_with_its_gateway_process_lets_the_watch_carry_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forge = _Forge(_reading(), _reading(checks=RED))
    step = await _page(_state(), forge, at=DAY + 60)
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=DAY + 61)
    # The gateway restarts while the turn runs: nothing will report the turn's end.
    monkeypatch.setattr(pr_watch_gated, "_PROCESS", "a-later-process", raising=False)
    stored = json.loads(json.dumps(started.state))
    later = DAY + 120 + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
    after = await _page(stored, forge, at=later)
    assert after.wake is not None, "the watch carries on, as the loop does after a restart"
    assert _loop(after.state).cycle_count == 1, "the lost turn was charged once, at its start"


@pytest.mark.asyncio
async def test_a_turn_still_running_in_this_process_is_never_cut_off_or_doubled() -> None:
    forge = _Forge(_reading(), _reading(checks=RED))
    step = await _page(_state(), forge, at=DAY + 60)
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=DAY + 61)
    much_later = DAY + 60 + 50 * MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
    held = await _page(started.state, forge, at=much_later)
    assert held.wake is None and held.stopped is None
    assert held.state[FLIGHT]["chat"] == "inbox:chat"
    assert forge.asked == [PROBE], "no read while the turn runs"


@pytest.mark.asyncio
async def test_a_closed_pull_request_reopened_before_its_final_turn_keeps_the_watch() -> None:
    forge = _Forge(_reading(), _reading(state="CLOSED"), _reading(checks=RED))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    final = await _page(state, forge, at=DAY + 120)
    assert final.wake is not None and "[monitor finished]" in final.wake["text"]
    # No turn took the final wake; meanwhile the pull request was reopened.
    later = DAY + 120 + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS + 1
    reopened = await _page(final.state, forge, at=later)
    assert _loop(reopened.state).monitor.terminal_pending == ""
    assert reopened.wake is not None and "[monitor finished]" not in reopened.wake["text"]
    state = _delivered(reopened, later + 1)
    assert _loop(state).monitor.terminal_delivered == ""
    quiet = await _page(state, _Forge(_reading(checks=RED)), at=later + 120)
    assert quiet.stopped is None


@pytest.mark.asyncio
async def test_a_pull_request_reopened_after_its_final_turn_is_read_before_the_watch_ends() -> None:
    forge = _Forge(_reading(), _reading(state="CLOSED"))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    state = _delivered(await _page(state, forge, at=DAY + 120), DAY + 121)
    assert _loop(state).monitor.terminal_delivered == "blocked"
    reopened = await _page(state, _Forge(_reading()), at=DAY + 180, change=False)
    assert reopened.stopped is None, "a reopened pull request keeps its watch"
    assert _loop(reopened.state).monitor.terminal_delivered == ""
    merged = await _page(reopened.state, _Forge(_reading(state="MERGED")), at=DAY + 240)
    assert merged.wake is not None and "merged at" in merged.wake["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [None, "unavailable"])
async def test_a_failed_read_clears_no_terminal_marker(failed: Any) -> None:
    forge = _Forge(_reading(), _reading(state="CLOSED"))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    state = _delivered(await _page(state, forge, at=DAY + 120), DAY + 121)
    unread = None if failed is None else _reading(status=gh_pr.STATUS_UNAVAILABLE)
    step = await _page(state, _Forge(unread), at=DAY + 180, change=False)
    assert step.stopped is None and step.wake is None
    assert _loop(step.state).monitor.terminal_delivered == "blocked"
    settled = await _page(step.state, _Forge(_reading(state="CLOSED")), at=DAY + 240)
    assert settled.stopped is not None
    assert settled.stopped.stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON


def _initial(monkeypatch: pytest.MonkeyPatch, **args: Any) -> Any:
    import asyncio

    from kiro_crew import autonudge
    from kiro_crew.dashboard import session_directive_apply_monitor as apply

    log = args.pop("log", None)
    monkeypatch.setattr(autonudge, "read_session_texts", lambda *_a, **_k: log)
    made = apply._gated_initial({"idle_secs": 60, **args}, "dashboard:s1")
    return asyncio.run(made) if asyncio.iscoroutine(made) else made


SECRET = "password=hunter2secret"


@pytest.mark.asyncio
async def test_a_credential_in_the_message_or_the_brief_reaches_neither_row_nor_wake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    judge = {"wake_when": f"someone posts {SECRET}", "targets": [PR]}
    initial, _url, _interval = await asyncio.to_thread(
        _initial, monkeypatch, message=f"{MESSAGE} {SECRET}", judge=judge
    )
    assert "hunter2secret" not in json.dumps(initial)
    step = await pr_watch_gated.on_page(initial, _change(), target=PR, now=DAY, fetch=_Forge())
    assert step.wake is not None and "hunter2secret" not in step.wake["text"]


def test_a_message_over_the_cap_after_redaction_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.session_directive_apply_monitor import _DirectiveDenied

    with pytest.raises(_DirectiveDenied, match="too long"):
        _initial(monkeypatch, message=f"{MESSAGE} {'x' * 8000}")


def test_the_row_reads_the_inferred_target_s_own_probe_with_its_host_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial, url, _interval = _initial(monkeypatch, message=MESSAGE)
    assert url == PR
    assert json.loads(initial[pr_watch_gated.PROBE]) == {
        "repo": "acme/widgets",
        "pr": 42,
        "host": "github.com",
    }


def test_a_bare_pr_number_resolves_from_the_session_log_on_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial, url, _interval = _initial(
        monkeypatch, message="Watch PR 42 and fix what breaks.", log=[f"opened {PR}"]
    )
    assert url == PR
    # Pinned to the host the holder polls, though the bare number resolved hostless.
    assert json.loads(initial[pr_watch_gated.PROBE]) == {
        "repo": "acme/widgets",
        "pr": 42,
        "host": "github.com",
    }


def test_a_bare_pr_number_the_gateway_replay_cannot_resolve_is_left_to_the_applier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools import control
    from kiro_crew.mcp_tools.control_parts import monitor

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(monitor.mcp_core, "directive_capture_active", lambda: True)
    # Through the facade: the name is bound by more than one owner.
    monkeypatch.setattr(control, "_emit_directive", lambda _n, payload, _ack: sent.append(payload))
    payload = {"message": "Watch PR 42.", "idle_secs": 300, "max_cycles": 0, "gate": True}
    said = monitor._events_start(payload, None, watch=None, deferred=True)
    assert not str(said).startswith("Error:")
    assert sent and sent[0]["deliver"] == "events"


def test_a_banner_is_refused_with_its_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.session_directive_apply_monitor import _DirectiveDenied
    from kiro_crew.mcp_tools.control_parts import monitor

    gated = SimpleNamespace(kind=GH_PR, target=SUBJECT)
    payload = {"message": MESSAGE, "idle_secs": 300, "gate": True, "banner": "PR 42"}
    said = monitor._events_start(payload, gated, watch=None)
    assert said.startswith("Error:") and "banner" in said
    with pytest.raises(_DirectiveDenied, match="banner"):
        _initial(monkeypatch, message=MESSAGE, banner="PR 42")


@pytest.mark.asyncio
async def test_a_final_turn_on_the_last_cycle_settles_as_a_finish_not_a_spent_cap() -> None:
    forge = _Forge(_reading(), _reading(state="MERGED"), _reading(state="MERGED"))
    state = _delivered(await _page(_state(max_cycles=2), forge, at=DAY + 60), DAY + 61)
    state = _delivered(await _page(state, forge, at=DAY + 120), DAY + 121)
    assert _loop(state).cycle_count == 2
    ended = await _page(state, forge, at=DAY + 180, change=False)
    assert ended.stopped is not None
    assert ended.stopped.stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON


@pytest.mark.asyncio
async def test_a_failed_read_breaks_the_quiet_streak_as_the_gate_does() -> None:
    forge = _Forge(_reading(), _reading(), _reading(status=gh_pr.STATUS_UNAVAILABLE))
    state = _delivered(await _page(_state(), forge, at=DAY + 60), DAY + 61)
    quiet = await _page(state, forge, at=DAY + 120)
    assert _loop(quiet.state).monitor.quiet_streak >= 1
    failed = await _page(quiet.state, forge, at=DAY + 180)
    monitor = _loop(failed.state).monitor
    assert failed.wake is not None
    assert monitor.quiet_streak == 0 and monitor.last_observed_at == DAY + 180


@pytest.mark.parametrize(
    ("disposition", "counted"),
    [
        (MonitorActionDisposition.FAILURE, 1),
        (MonitorActionDisposition.CANCELLATION, 0),
    ],
)
@pytest.mark.asyncio
async def test_only_a_failed_turn_counts_toward_the_stand_down(
    disposition: MonitorActionDisposition, counted: int
) -> None:
    step = await _page(_state(), _Forge(_reading()), at=DAY + 60)
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=DAY + 61)
    ended = pr_watch_gated.turn_ended(
        started.state, "inbox:chat", disposition, occurrence=occurrence, now=DAY + 62
    )
    assert _loop(ended.state).consecutive_failed_cycles == counted


def test_a_stopped_gated_row_is_told_as_the_gated_loop_it_ran_for() -> None:
    from types import SimpleNamespace

    from kiro_crew.autonudge_service.model import is_structured_monitor_loop
    from kiro_crew.dashboard import mcp_watch_turns

    told: list[Any] = []
    state = _state(max_cycles=4)
    loop = _loop(state)
    monitor = loop.monitor
    monitor.stopped_reason = pr_watch_gated.MONITOR_TERMINAL_REASON
    row = {"id": "evs_1", "state": {**state, "slot": "chat-1"}}
    callback = mcp_watch_turns.stop_notice(SimpleNamespace(_notify_nudge_expired=told.append))
    import asyncio

    asyncio.run(callback(row, monitor))
    (notified,) = told
    assert not is_structured_monitor_loop(notified)
    assert notified.stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON
    assert notified.max_cycles == 4 and notified.message == MESSAGE


def test_a_session_target_is_refused_when_the_watch_is_armed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.session_directive_apply_monitor import _DirectiveDenied
    from kiro_crew.mcp_tools.control_parts import monitor

    message = f"{MESSAGE} Also watch worker chat-abc123."
    with pytest.raises(_DirectiveDenied, match="names a session"):
        _initial(monkeypatch, message=message)
    gated = SimpleNamespace(kind=GH_PR, target=SUBJECT)
    payload = {"message": message, "idle_secs": 300, "gate": True}
    said = monitor._events_start(payload, gated, watch=None)
    assert said.startswith("Error:") and "names a session" in said

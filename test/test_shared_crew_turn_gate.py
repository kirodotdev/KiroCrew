"""Every chat turn faces fair admission once, charged to its initiator.

Drives ``turn_gate.gate_turn`` against a real ``AdmissionService`` over a real
work store, plus the gateway wiring that publishes capability sources and the
People usage reader.
"""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from shared_crew_host_isolation import host_isolation  # noqa: F401

from conftest import MockSlackClient
from kiro_crew.config.sections_shared_crew import effective_limits, shared_crew_config_from
from kiro_crew.shared_crew import admission_entry as entry
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew import capabilities, people, turn_gate, wiring
from kiro_crew.shared_crew.admission import Liveness
from kiro_crew.shared_crew.attribution import author_meta
from kiro_crew.shared_crew.containment import ContainmentReport, SliceManager
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    CapabilityState,
    EnforcementLevel,
    Principal,
    Provenance,
    Transport,
)
from kiro_crew.shared_crew.identity import local_operator_principal, tailnet_principal
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.taskq import lanes
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until

ALICE = tailnet_principal("alice@example.com", "laptop.tail.ts.net", Provenance.TAILSCALE_SERVE)
BOB = tailnet_principal("bob@example.com", "phone.tail.ts.net", Provenance.TAILSCALE_SERVE)


def _author(principal: Principal) -> dict:
    return author_meta(ActorContext(principal=principal, request_id="r", transport=Transport.HTTP))


class _Slot:
    def __init__(self, key: str) -> None:
        self.key = key
        self.rows: list[tuple[str, str]] = []

    def append(self, role: str, text: str, cls: str = "", **_kw: object) -> dict:
        self.rows.append((role, text))
        return {}


@pytest.fixture(autouse=True)
def _clear_unadmitted_running():
    # The registry is module-global and outlives each test's loop.
    turn_gate._UNADMITTED_RUNNING.clear()
    yield
    turn_gate._UNADMITTED_RUNNING.clear()


@pytest.fixture
def service(tmp_path, monkeypatch):
    clock = ManualClock(start=50_000.0)
    store = WorkStore(TaskStore(tmp_path / "t.db", clock=clock.time).open(), clock=clock.time)
    limits = effective_limits(
        shared_crew_config_from(
            {"admission_enabled": True, "principal_concurrency": 1, "crew_concurrency": 2}
        ),
        auto_crew_concurrency=8,
    )
    report = ContainmentReport(
        platform="linux",
        available=True,
        reason="",
        cpu=True,
        memory=True,
        pids=True,
        level=EnforcementLevel.BEST_EFFORT,
        hard_ready=True,
        slices_enabled=True,
    )
    svc = ag.AdmissionService(
        store,
        limits=limits,
        clock=clock.time,
        containment_probe=lambda: report,
        slices=SliceManager(
            runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            systemctl="/usr/bin/systemctl",
        ),
        liveness=lambda ref: Liveness.STOPPED,
    )

    async def _current():
        return svc

    monkeypatch.setattr(ag, "current_service", _current)
    monkeypatch.setattr(ag, "_SERVICE", svc)
    monkeypatch.setattr(lanes, "_LANE_RESOLVER", svc.budget_for_session)
    monkeypatch.setattr("kiro_crew.dashboard.chat_slack.slot_is_live", lambda _s, _slot: True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.effective_session_key", lambda s: s.key)
    yield svc
    entry._PENDING_SLOTS.clear()


_STATE = SimpleNamespace(push_slots_update=lambda: None)


def test_budget_is_initiator_then_automation_then_unknown():
    assert turn_gate.turn_budget({}, ALICE.id) == ALICE.id
    assert turn_gate.turn_budget({"_turn_actor": "cron"}) == ag.AUTOMATION_PRINCIPAL.id
    assert turn_gate.turn_budget({"_synthetic_payload": True}) == ag.AUTOMATION_PRINCIPAL.id
    assert turn_gate.turn_budget({"_turn_actor": "user"}) == Principal.unknown().id
    assert turn_gate.turn_budget({}) == Principal.unknown().id


def test_queued_initiator_needs_one_live_author():
    assert turn_gate.queued_initiator([{"meta": {"author": _author(ALICE)}}]) == ALICE.id
    two = [{"meta": {"author": _author(ALICE)}}, {"meta": {"author": _author(BOB)}}]
    assert turn_gate.queued_initiator(two) == ""
    restored = [{"meta": {"author": _author(ALICE)}, "_restored_from_disk": True}]
    assert turn_gate.queued_initiator(restored) == ""
    assert turn_gate.queued_initiator([{"meta": {}}]) == ""


@pytest.mark.usefixtures("host_isolation")
def test_a_queued_owner_message_drains_on_the_budget_it_was_parked_on():
    startup, app = (local_operator_principal(s) for s in ("local-startup", "local-app"))
    actor = ActorContext(principal=startup, request_id="r", transport=Transport.HTTP)
    parked_on = ag.actor_budget({ACTOR_REQUEST_KEY: actor})
    assert turn_gate.queued_initiator([{"meta": {"author": _author(startup)}}]) == parked_on
    merged = [{"meta": {"author": _author(startup)}}, {"meta": {"author": _author(app)}}]
    assert turn_gate.queued_initiator(merged) == parked_on


@pytest.mark.asyncio
async def test_turn_without_a_service_runs_unchanged(monkeypatch):
    monkeypatch.setattr(ag, "_SERVICE", None)
    ran: list[str] = []

    async def run():
        ran.append("x")

    await turn_gate.gate_turn(_STATE, _Slot("s"), "hi", {}, run)
    assert ran == ["x"]


@pytest.mark.asyncio
async def test_drained_turn_is_charged_to_its_author_and_queues_at_the_limit(service):
    release = asyncio.Event()
    order: list[str] = []

    def turn(name):
        async def run():
            order.append(name + ":start")
            await release.wait()
            order.append(name + ":end")

        return run

    with turn_gate.initiated_by(ALICE.id):
        first = asyncio.create_task(turn_gate.gate_turn(_STATE, _Slot("a"), "one", {}, turn("a1")))
    await async_wait_until(lambda: order == ["a1:start"], describe=lambda: order)
    with turn_gate.initiated_by(ALICE.id):
        second = asyncio.create_task(turn_gate.gate_turn(_STATE, _Slot("b"), "two", {}, turn("a2")))
    await async_wait_until(lambda: entry.admission_pending("b"), describe=lambda: order)
    # Alice's own limit is one: her second turn waits, and is marked pending so a
    # later send cannot steer into it.
    assert order == ["a1:start"]
    assert entry.admission_pending("b")
    principal, _crew = service.scheduler.usage(ALICE.id)
    assert (principal.active, principal.queued) == (1, 1)
    release.set()
    await await_until(asyncio.gather(first, second))
    assert order == ["a1:start", "a1:end", "a2:start", "a2:end"]


@pytest.mark.asyncio
async def test_admitted_work_is_not_admitted_twice_and_children_face_admission(service):
    seen: list[str] = []

    async def child():
        seen.append("child")

    async def parent():
        seen.append(turn_gate.admitted_work() or "consumed")
        # A task this turn creates (the queue drain's next entry) must face
        # admission itself rather than inherit the parent's admitted work.
        task = asyncio.create_task(turn_gate.gate_turn(_STATE, _Slot("c"), "next", {}, child))
        await await_until(task)

    with turn_gate.mark_admitted("w-parent"):
        outer = asyncio.create_task(turn_gate.gate_turn(_STATE, _Slot("p"), "hi", {}, parent))
    await await_until(outer)
    assert seen == ["consumed", "child"]
    # Only the child was admitted: the parent ran inside its own admitted work.
    _principal, crew = service.scheduler.usage(Principal.unknown().id)
    assert crew.active == 0


@pytest.mark.asyncio
async def test_nested_prompt_turn_runs_inside_its_parent(service):
    ran: list[str] = []

    async def run():
        ran.append("nested")

    await turn_gate.gate_turn(_STATE, _Slot("n"), "x", {"_prompt_depth": 1}, run)
    assert ran == ["nested"]


@pytest.mark.asyncio
async def test_refused_turn_never_runs_and_leaves_a_visible_note(service, monkeypatch):
    async def refuse(**_kw):
        return ag.Admission(service, "rejected", reason=ag.ReasonCode.CREW_QUEUE_FULL)

    monkeypatch.setattr(service, "admit", refuse)
    slot = _Slot("r")
    ran: list[str] = []

    async def run():
        ran.append("ran")

    await turn_gate.gate_turn(_STATE, slot, "hi", {"_turn_actor": "cron"}, run)
    assert ran == []
    assert slot.rows and slot.rows[0][0] == "error"
    assert "did not start" in slot.rows[0][1]


@pytest.mark.asyncio
async def test_wiring_publishes_truthful_capabilities_and_usage(service, monkeypatch):
    monkeypatch.setattr(capabilities, "_REGISTRY", {})
    monkeypatch.setattr(people, "_usage_source", None)
    await service.containment_report(refresh=True)
    wiring.install()
    wiring.install()  # idempotent
    try:
        caps = capabilities.aggregate_capabilities().capabilities
        assert caps.queueing is CapabilityState.AVAILABLE
        assert caps.containment is CapabilityState.AVAILABLE
        assert caps.containment_level is EnforcementLevel.BEST_EFFORT
        assert caps.presence is CapabilityState.AVAILABLE
        assert caps.attribution is CapabilityState.AVAILABLE
        assert caps.authoritative_directory is CapabilityState.UNAVAILABLE
        assert caps.membership_link == ""
        assert wiring.admission_usage() == {}
    finally:
        wiring.uninstall()


def test_wiring_with_admission_off_claims_no_queueing_or_containment(monkeypatch):
    monkeypatch.setattr(capabilities, "_REGISTRY", {})
    monkeypatch.setattr(people, "_usage_source", None)
    monkeypatch.setattr(ag, "_SERVICE", None)
    wiring.install()
    try:
        caps = capabilities.aggregate_capabilities().capabilities
        assert caps.queueing is CapabilityState.DISABLED
        assert caps.containment is CapabilityState.DISABLED
        assert caps.containment_level is EnforcementLevel.NONE
        with pytest.raises(people.UsageOff):
            wiring.admission_usage()
        # The People page reads it as a setting, not as a failed count.
        view = people.people_view(
            local_operator_principal("local-app"), [], reg=people.ObservedPeople()
        )
        assert view["usage_off"] is True
        assert view["usage_available"] is False
    finally:
        wiring.uninstall()


@pytest.mark.asyncio
async def test_channel_turn_is_charged_to_unknown_and_refusal_is_answered(service, monkeypatch):
    seen: dict = {}

    async def run():
        return "answered"

    async def refused(reason):
        return f"refused:{reason.value if reason else ''}"

    out = await turn_gate.run_channel_turn(
        session_key="slack:1", text="hi", automation=False, run=run, refused=refused, owner=""
    )
    assert out == "answered"

    async def refuse(**kw):
        seen.update(kw)
        return ag.Admission(service, "rejected", reason=ag.ReasonCode.CREW_QUEUE_FULL)

    monkeypatch.setattr(service, "admit", refuse)
    out = await turn_gate.run_channel_turn(
        session_key="slack:2", text="hi", automation=True, run=run, refused=refused, owner=""
    )
    assert out == "refused:crew_queue_full"
    assert seen["budget_key"] == ag.AUTOMATION_PRINCIPAL.id
    assert seen["operation"].value == "channel_turn"


def test_admission_active_reads_the_installed_service(service, monkeypatch):
    assert turn_gate.admission_active() is True
    monkeypatch.setattr(ag, "_SERVICE", None)
    assert turn_gate.admission_active() is False


@pytest.mark.asyncio
async def test_slack_message_reenters_its_handler_once_inside_admission(service, monkeypatch):
    calls: list[bool] = []
    posted: list[tuple] = []

    class _Slack:
        async def post_message(self, channel, text, ts):
            posted.append((channel, text, ts))

    async def handler(**kwargs):
        # The real handler checks in_channel_turn() and runs its body on re-entry.
        calls.append(turn_gate.in_channel_turn())

    args = {
        "slack": _Slack(),
        "channel": "C1",
        "user_id": "U1",
        "text": "hi",
        "thread_ts": None,
        "msg_ts": "1.2",
    }
    await turn_gate.run_slack_message(handler, args)
    assert calls == [True]

    async def refuse(**_kw):
        return ag.Admission(service, "rejected", reason=ag.ReasonCode.PRINCIPAL_QUEUE_FULL)

    monkeypatch.setattr(service, "admit", refuse)
    await turn_gate.run_slack_message(handler, args)
    assert calls == [True]
    assert posted and posted[0][0] == "C1" and posted[0][2] == "1.2"
    assert "principal queue full" in posted[0][1]


@pytest.fixture
def native_slack(monkeypatch):
    from kiro_crew import platform_compat
    from kiro_crew import safety_override as overrides
    from kiro_crew.slack import handler

    grant = overrides.SafetyOverride()
    monkeypatch.setattr(overrides, "sel", Mock())
    monkeypatch.setattr(overrides, "yolo_policy_permits", lambda: True)
    monkeypatch.setattr(overrides, "_yolo_policy_permitted_now", lambda: True)
    monkeypatch.setattr(platform_compat, "deadline_now", ManualClock(start=50_000.0).monotonic)
    monkeypatch.setattr(handler, "safety_override", lambda: grant)
    monkeypatch.setattr(handler, "_owner_id", "UOWNER")
    monkeypatch.setattr(handler, "_dashboard_state", None)
    monkeypatch.setattr(handler, "_cached_default_agent", "kirocrew")
    monkeypatch.setattr(handler, "_thread_agents", {})
    monkeypatch.setattr(handler, "_hydrate_thread_overrides", AsyncMock())
    monkeypatch.setattr(handler, "_hydrate_conv_header", AsyncMock())
    monkeypatch.setattr(handler, "_hydrate_conv_flags", Mock())
    monkeypatch.setattr(handler, "channel_inbound_permitted", AsyncMock(return_value=True))
    monkeypatch.setattr(handler, "channel_refusal", lambda *_a, **_kw: "")
    monkeypatch.setattr(handler, "admit_inbound_callback", AsyncMock(return_value=True))
    monkeypatch.setattr(handler, "_apply_privacy_mode", AsyncMock())
    monkeypatch.setattr(handler, "expire_slack_options", AsyncMock())
    monkeypatch.setattr(handler, "_run_turn", AsyncMock(return_value=False))
    monkeypatch.setattr(handler, "sel", Mock())
    return (
        handler,
        grant,
        MockSlackClient(),
        SimpleNamespace(get_session_for_thread=lambda _t: None),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,user,revoked,queued",
    [
        ("!yolo off", "UOWNER", True, False),
        ("  <@UBOT|crew> !yolo off  ", "UOWNER", True, False),
        ("!incognito !yolo off", "UOWNER", True, False),
        ("!yolo off", "UOTHER", False, False),
        ("!unknown", "UOWNER", False, False),
        ("please answer", "UOWNER", False, True),
        ("!incognito please answer", "UOWNER", False, True),
    ],
)
async def test_native_slack_controls_do_not_wait_for_model_capacity(
    service, native_slack, text, user, revoked, queued
):
    handler, grant, slack, sessions = native_slack
    await service.set_limits(replace(service.limits, crew_active=1))
    assert (await asyncio.to_thread(grant.activate, "slack", ttl=3600)).active
    started, release = asyncio.Event(), asyncio.Event()

    async def running():
        started.set()
        await await_until(release)

    async def refused(reason):
        pytest.fail(f"capacity holder refused: {reason}")

    holder = asyncio.create_task(
        turn_gate.run_channel_turn(
            session_key="slack:occupied",
            text="hold",
            automation=False,
            run=running,
            refused=refused,
            owner="",
        )
    )
    command = None
    try:
        await await_until(started)
        command = asyncio.create_task(
            handler.handle_message(slack, sessions, "D1", text, "1.2", "1.3", user)
        )
        await async_wait_until(
            lambda: command.done()
            or service.scheduler.usage(Principal.unknown().id)[1].queued == 1,
            describe=lambda: service.scheduler.usage(Principal.unknown().id),
        )
        # Queue usage includes reservations whose durable acceptance is still in flight.
        async with service._lock:
            pass
        await service.tick(now=service._clock() + service.limits.queue_expiry_seconds + 1)
        await await_until(command)
        assert not holder.done()
        assert grant.has_grant() is not revoked
        handler._run_turn.assert_not_awaited()
        records = await service.list_work(session_key="slack:1.2")
        if queued:
            assert len(records) == 1
            assert records[0].state is ag.S.EXPIRED
            assert records[0].reason is ag.ReasonCode.QUEUE_EXPIRED
        else:
            assert records == []
        replies = [payload["text"] for kind, payload in slack.actions if kind == "post"]
        if revoked:
            assert "🔒 YOLO mode disabled." in replies
        if user == "UOTHER":
            assert any(reply.startswith("⛔ Only the owner can use that.") for reply in replies)
    finally:
        release.set()
        if command is not None and not command.done():
            command.cancel()
        await await_until(
            asyncio.gather(holder, *([command] if command else []), return_exceptions=True)
        )


@pytest.mark.asyncio
async def test_native_slack_admits_an_options_answer_that_reads_like_a_command(
    service, native_slack
):
    handler, _grant, slack, sessions = native_slack
    observed = []

    async def run(turn):
        observed.append((turn.text, turn_gate.in_channel_turn()))
        return False

    handler._run_turn.side_effect = run
    await handler.handle_message(
        slack, sessions, "D1", "!yolo off", "1.2", "1.3", "UOWNER", interpret_commands=False
    )
    assert observed == [("!yolo off", True)]
    [record] = await service.list_work(session_key="slack:1.2")
    assert record.state is ag.S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["please answer", "!incognito please answer"])
async def test_native_slack_admits_only_the_dispatched_turn_once(service, native_slack, text):
    handler, _grant, slack, sessions = native_slack
    observed = []

    async def run(turn):
        observed.append((turn.text, turn_gate.in_channel_turn()))
        return False

    handler._run_turn.side_effect = run
    await handler.handle_message(slack, sessions, "D1", text, "1.2", "1.3", "UOWNER")
    assert observed == [("please answer", True)]
    handler.admit_inbound_callback.assert_awaited_once()
    if text.startswith("!"):
        handler._apply_privacy_mode.assert_awaited_once()
    else:
        handler._apply_privacy_mode.assert_not_awaited()
    [record] = await service.list_work(session_key="slack:1.2")
    assert record.state is ag.S.COMPLETED


def _overlap(first: asyncio.Event, second: asyncio.Event) -> tuple[asyncio.Task, asyncio.Task]:
    """Two turns of one chat, with fair admission off, each running until its event."""

    async def _turn(person: str, ends: asyncio.Event) -> None:
        with turn_gate._running_unadmitted("chat-1", person):
            await ends.wait()

    return asyncio.ensure_future(_turn("ann", first)), asyncio.ensure_future(_turn("ben", second))


@pytest.mark.asyncio
async def test_a_turn_that_ended_under_a_later_one_is_not_put_back():
    """A queued message's turn starts before the turn ahead of it has left."""
    first, second = asyncio.Event(), asyncio.Event()
    ahead, queued = _overlap(first, second)
    await async_wait_until(lambda: turn_gate.unadmitted_slots(["ben"]) == ["chat-1"])
    first.set()
    await await_until(ahead)
    assert turn_gate.unadmitted_slots(["ann", "ben"]) == ["chat-1"]
    second.set()
    await await_until(queued)
    assert turn_gate._UNADMITTED_RUNNING == {}


@pytest.mark.asyncio
async def test_a_turn_still_running_under_a_later_one_stays_listed():
    first, second = asyncio.Event(), asyncio.Event()
    ahead, queued = _overlap(first, second)
    await async_wait_until(lambda: turn_gate.unadmitted_slots(["ben"]) == ["chat-1"])
    second.set()
    await await_until(queued)
    assert turn_gate.unadmitted_slots(["ann"]) == ["chat-1"]
    assert turn_gate.cancel_unadmitted("chat-1") is True
    with pytest.raises(asyncio.CancelledError):
        await await_until(ahead)
    assert turn_gate._UNADMITTED_RUNNING == {}


@pytest.mark.asyncio
async def test_the_oldest_of_three_turns_stays_listed_until_it_ends():
    """Three plans share one key; the middle one ends first, then the newest."""
    ends = {person: asyncio.Event() for person in ("ann", "ben", "cat")}
    turns = {}

    async def _turn(person: str) -> None:
        with turn_gate._running_unadmitted("", person):
            await ends[person].wait()

    for person in ends:
        turns[person] = asyncio.ensure_future(_turn(person))
        await async_wait_until(lambda p=person: turn_gate.unadmitted_slots([p]) == [""])
    for person in ("ben", "cat"):
        ends[person].set()
        await await_until(turns[person])
        assert turn_gate.unadmitted_slots(["ann"]) == [""]
        assert turn_gate.unadmitted_slots([person]) == []
    ends["ann"].set()
    await await_until(turns["ann"])
    assert turn_gate._UNADMITTED_RUNNING == {}


@pytest.mark.asyncio
async def test_a_turn_whose_task_goes_on_after_it_ended_is_not_listed():
    """The task still sends its reply when the later turn ends."""
    ends, left, sent = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _turn_then_reply() -> None:
        with turn_gate._running_unadmitted("chat-1", "ann"):
            await ends.wait()
        left.set()
        await sent.wait()

    ahead = asyncio.ensure_future(_turn_then_reply())
    await async_wait_until(lambda: turn_gate.unadmitted_slots(["ann"]) == ["chat-1"])
    with turn_gate._running_unadmitted("chat-1", "ben"):
        ends.set()
        await await_until(left)
    assert turn_gate._UNADMITTED_RUNNING == {}
    sent.set()
    await await_until(ahead)

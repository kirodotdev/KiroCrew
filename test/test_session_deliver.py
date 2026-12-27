"""The row a delivery writes follows its sender, on the idle and the running path.

``session_deliver.deliver`` is the session-side entry point for cron, app and
automation-wake text. The sender names its origin; the session picks idle (a row
and a turn) or running (a queued card, or a steer for a wake). These tests pin
the row each origin yields on both paths, and that each caller routes through it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard import session_control
from kiro_crew.dashboard import session_deliver as sd
from kiro_crew.dashboard.chat_delivery import STEER_REQUEUED, STEER_STEERED, STEER_UNAVAILABLE
from kiro_crew.dashboard.chat_utils import (
    CRON_NOTIFICATION_KIND,
    MCP_APP_MESSAGE_KIND,
    effective_session_key,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    RESOURCE_WAKE_KIND,
    TEXT_INJECTED_META_KEY,
    resource_inject_row,
)
from kiro_crew.dashboard.state_parts.slot_transcript import _MAX_SLOT_MESSAGES
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.testing.wait import await_until

CRON_TEXT = '[Cron notification from "nightly"]\nstill red\n[End of cron notification]'
APP_TEXT = '[MCP app message from "srv/tool"]\nhello\n[End of MCP app message]'
WAKE_TEXT = "[work-ledger wake] item=it_1 status=done"
RESOURCE_TEXT = "[Webhook wake]\nInstruction: use the queued instruction"
RESOURCE_ID = "rsub_0000000000000007"
RESOURCE_URI = "resource://current"
RESOURCE_DAY = "2026-10-29"


def _resource_service(session_key: str, current_id: str | None, pause: str = "") -> MagicMock:
    subscription = SimpleNamespace(
        id=current_id, instruction="current instruction", wake_day="", wakes=0, steer=False
    )
    record = SimpleNamespace(
        server="srv",
        paused_reason="offline" if pause == "holder" else "",
        paused_uris={RESOURCE_URI: "refused"} if pause == "uri" else {},
        subscriptions={RESOURCE_URI: subscription},
    )
    service = MagicMock()

    def find_subscription(candidate_session: str, subscription_id: str):
        if candidate_session == session_key and subscription_id == subscription.id:
            return record, RESOURCE_URI
        return None

    service.record = record
    service.find_subscription.side_effect = find_subscription
    service.paused.side_effect = lambda _session, _server, uri: bool(
        record.paused_reason or uri in record.paused_uris
    )
    return service


def _wake_dispatcher(state, slot) -> tuple[MagicMock, rw.ResourceWakeDispatcher, rw.Key]:
    """A dispatcher owing *slot*'s session one wake, its charge and refund mocked."""
    session_key = effective_session_key(slot)
    service = _resource_service(session_key, RESOURCE_ID)
    service.subscription.side_effect = lambda *_args: service.record.subscriptions.get(RESOURCE_URI)
    service.charge_wake = AsyncMock(return_value=1)
    service.refund_wake = AsyncMock()
    dispatcher = rw.ResourceWakeDispatcher(service, lambda: state, today=lambda: RESOURCE_DAY)
    key = (session_key, "srv", RESOURCE_URI)
    dispatcher._pending[key] = rw._Pending()
    return service, dispatcher, key


def _resource_rows(slot) -> list[dict]:
    """The resource inject rows *slot*'s transcript holds for the subscription."""
    return [
        row
        for row in slot.messages
        if row.get("role") == "inject"
        and (row.get("meta") or {}).get("resourceSubscription") == RESOURCE_ID
    ]


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    return st


class TestIdle:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "origin, text, role, injected",
        [
            (
                sd.cron("nightly"),
                CRON_TEXT,
                "inject",
                {"injectKind": "cron", "cronLabel": "nightly"},
            ),
            (sd.app("srv/tool"), APP_TEXT, "inject", {"injectKind": "mcp_app"}),
        ],
    )
    async def test_an_idle_slot_gets_the_origins_row_and_a_turn(
        self, state, origin, text, role, injected
    ):
        slot = state.get_or_create_slot("idle")
        run_chat = MagicMock(return_value=MagicMock())
        turn = MagicMock(name="turn")
        with (
            patch("kiro_crew.dashboard.chat_runner._run_chat", run_chat),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=turn),
        ):
            assert await sd.deliver(state, slot, text, origin) == sd.DELIVERED_TURN

        # Queued, then drained into the turn: the card left the queue.
        assert slot._queue == []

        rows = [m for m in slot.messages if m.get("content") == text]
        assert [r["role"] for r in rows] == [role]
        assert injected.items() <= rows[0]["meta"].items()
        assert slot.task is turn
        kwargs = run_chat.call_args.kwargs
        assert kwargs["_turn_actor"] == origin.kind
        assert kwargs["_directive_user_origin"] is False
        assert kwargs["_synthetic_payload"] is (origin.kind == sd.ORIGIN_APP)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("_stop_state", "soft_pending"),
            ("_stopping", True),
            ("_last_turn_auth_required", True),
            ("_turn_admission_reserved", True),
        ],
    )
    async def test_an_idle_slot_that_cannot_admit_a_turn_keeps_the_card_queued(
        self, state, field, value
    ):
        """A Stop being resolved, a sign-in hold or a send's reservation: the
        message waits as a card for the next drain instead of starting a turn."""
        slot = state.get_or_create_slot("idle")
        setattr(slot, field, value)
        spawn = MagicMock()
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", spawn):
            assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly")) == (
                sd.DELIVERED_QUEUED
            )

        spawn.assert_not_called()
        assert [entry["kind"] for entry in slot._queue] == [CRON_NOTIFICATION_KIND]

    @pytest.mark.asyncio
    async def test_an_idle_resource_wake_that_lapses_before_the_next_drain_is_dropped(self, state):
        from kiro_crew.dashboard import chat_runner

        slot = state.get_or_create_slot("idle")
        slot._stop_state = "soft_pending"
        service = _resource_service(effective_session_key(slot), RESOURCE_ID)
        with patch.object(rs, "active_service", return_value=service):
            assert (
                await sd.deliver(state, slot, RESOURCE_TEXT, sd.resource("srv", RESOURCE_ID))
                == sd.DELIVERED_QUEUED
            )
            service.find_subscription.side_effect = lambda *_args: None
            slot._stop_state = "idle"
            spawn = MagicMock()
            with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", spawn):
                assert await chat_runner._start_next_queued_turn(state, slot) is False

        spawn.assert_not_called()
        assert slot._queue == []
        assert [row for row in slot.messages if row.get("role") == "queued"] == []

    @pytest.mark.asyncio
    async def test_an_entry_already_queued_runs_before_the_new_message(self, state):
        """A message parked in the queue keeps its place ahead of the delivery."""
        slot = state.get_or_create_slot("idle")
        slot.queue_append("parked earlier")
        run_chat = MagicMock(return_value=MagicMock())
        with (
            patch("kiro_crew.dashboard.chat_runner._run_chat", run_chat),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=MagicMock()),
        ):
            assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly")) == (
                sd.DELIVERED_QUEUED
            )

        assert run_chat.call_args.args[2] == "parked earlier"
        assert [entry["kind"] for entry in slot._queue] == [CRON_NOTIFICATION_KIND]

    @pytest.mark.asyncio
    async def test_a_wake_delivered_into_a_full_transcript_keeps_its_charge(self, state):
        """At the cap each append trims the oldest row, here this subscription's last
        wake, so delivering the next one leaves its row count unchanged."""
        slot = state.get_or_create_slot("idle")
        service, dispatcher, key = _wake_dispatcher(state, slot)
        role, cls, meta = resource_inject_row("srv", RESOURCE_ID)
        earlier_wake = {"role": role, "content": "an earlier wake", "cls": cls, "meta": meta}
        filler = [{"role": "assistant", "content": ""} for _ in range(_MAX_SLOT_MESSAGES - 1)]
        slot.messages = [earlier_wake, *filler]
        with (
            patch.object(rs, "active_service", return_value=service),
            patch("kiro_crew.dashboard.chat_runner._run_chat", MagicMock()),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=MagicMock()),
        ):
            await dispatcher._fire(key)

        try:
            wake = rw.build_wake_text("srv", RESOURCE_ID, RESOURCE_URI, "current instruction")
            assert [row["content"] for row in _resource_rows(slot)] == [wake]
            service.refund_wake.assert_not_awaited()
            assert dispatcher._pending == {}
        finally:
            await dispatcher.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mutation", ["pause", "remove"])
    @pytest.mark.parametrize("entry_ahead", [True, False])
    async def test_a_gate_dropped_wake_is_refunded_even_when_an_entry_ahead_starts(
        self, state, monkeypatch, mutation, entry_ahead
    ):
        slot = state.get_or_create_slot("idle")
        service, dispatcher, key = _wake_dispatcher(state, slot)
        if entry_ahead:
            slot.queue_append("parked earlier")
        state.notify = MagicMock()
        reached_delivery = asyncio.Event()
        real_deliver = rw.session_deliver.deliver

        async def marked_deliver(*args, **kwargs):
            reached_delivery.set()
            return await real_deliver(*args, **kwargs)

        monkeypatch.setattr(rw.session_deliver, "deliver", marked_deliver)
        run_chat = MagicMock(return_value=MagicMock())
        with (
            patch.object(rs, "active_service", return_value=service),
            patch("kiro_crew.dashboard.chat_runner._run_chat", run_chat),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=MagicMock()),
        ):
            await slot._lock.acquire()
            fire = asyncio.create_task(dispatcher._fire(key))
            try:
                await await_until(reached_delivery, what="the wake reaching delivery")
                if mutation == "pause":
                    service.record.paused_reason = "offline"
                    event_kind = rw.EVENT_PAUSED
                else:
                    service.record.subscriptions.clear()
                    service.find_subscription.side_effect = lambda *_args: None
                    event_kind = rw.EVENT_REMOVED
                dispatcher.handle(rw.ResourceEvent(event_kind, *key, reason="offline"))
            finally:
                slot._lock.release()
            await await_until(fire, what="the held wake finishing")

        try:
            assert _resource_rows(slot) == []
            if entry_ahead:
                assert run_chat.call_args.args[2] == "parked earlier"
            else:
                run_chat.assert_not_called()
            service.refund_wake.assert_awaited_once_with(*key, RESOURCE_ID, day=RESOURCE_DAY)
            assert (key in dispatcher._missed) is (mutation == "pause")
        finally:
            await dispatcher.close()

    @pytest.mark.asyncio
    async def test_a_closing_slot_takes_nothing(self, state):
        """A card queued on a closing slot would be dropped with it, so the
        caller is told nothing was delivered and falls back."""
        slot = state.get_or_create_slot("idle")
        slot._closing = 1
        assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly")) == sd.NOT_DELIVERED
        assert slot._queue == [] and slot.messages == []

    @pytest.mark.asyncio
    async def test_an_idle_delivery_during_shutdown_queues_nothing(self, state, monkeypatch):
        """An idle cron falls back because an in-memory queue cannot survive shutdown."""
        shutdown = MagicMock()
        shutdown.is_set.return_value = True
        monkeypatch.setattr("kiro_crew.session.shutdown_event", shutdown)
        slot = state.get_or_create_slot("idle")

        assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly")) == sd.NOT_DELIVERED
        assert slot._queue == [] and slot.messages == []

    @pytest.mark.asyncio
    async def test_an_idle_wake_is_left_to_the_autonudge_fire(self, state):
        slot = state.get_or_create_slot("idle")
        assert await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1")) == sd.NOT_DELIVERED
        assert slot.messages == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True])
    async def test_a_wake_with_a_turn_starter_runs_it_only_on_an_idle_slot(self, state, running):
        slot = _running_slot(state) if running else state.get_or_create_slot("idle")
        start = AsyncMock(return_value="the starter's answer")
        steer = AsyncMock()
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1"), start_turn=start)
        assert out == (sd.NOT_DELIVERED if running else "the starter's answer")
        assert start.await_count == (0 if running else 1)
        steer.assert_not_awaited()
        assert slot.messages == [] and slot._queue == []

    @pytest.mark.asyncio
    async def test_a_wake_on_a_running_slot_leaves_the_waiting_entries_queued(self, state):
        slot = _running_slot(state)
        slot.queue_append("waiting entry")
        start = AsyncMock()
        out = await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1"), start_turn=start)
        assert out == sd.NOT_DELIVERED
        start.assert_not_awaited()
        assert [entry["content"] for entry in slot._queue] == ["waiting entry"]

    @pytest.mark.asyncio
    async def test_a_wake_behind_only_a_restored_card_starts_its_own_turn(self, state):
        """An unsent restored card waits for the person, so the drain starts nothing."""
        from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

        slot = state.get_or_create_slot("idle")
        slot.queue_append("restored card")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        start = AsyncMock(return_value="the starter's answer")
        with patch("kiro_crew.dashboard.chat_runner._run_chat", AsyncMock()) as run_chat:
            out = await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1"), start_turn=start)
        assert out == "the starter's answer"
        start.assert_awaited_once()
        run_chat.assert_not_called()
        assert [entry["content"] for entry in slot._queue] == ["restored card"]


class TestRunning:
    @pytest.mark.asyncio
    async def test_a_running_slot_queues_a_cron_notification(self, state):
        slot = _running_slot(state)
        assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly")) == sd.DELIVERED_QUEUED
        assert [q["kind"] for q in slot._queue] == [CRON_NOTIFICATION_KIND]
        assert [m["role"] for m in slot.messages] == ["queued"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("evict", [True, False])
    async def test_a_full_queue_drops_its_oldest_entry_only_when_asked(self, state, evict):
        slot = _running_slot(state)
        await sd.deliver(state, slot, "old report", sd.cron("nightly"))
        with patch("kiro_crew.dashboard.slot_queue_repository.MAX_LIVE_QUEUE_ENTRIES", 1):
            out = await sd.deliver(
                state, slot, "new report", sd.cron("nightly"), evict_oldest=evict
            )
        assert out == sd.DELIVERED_QUEUED
        expected = ["new report"] if evict else ["old report", "new report"]
        assert [q["content"] for q in slot._queue] == expected
        cards = [m["content"] for m in slot.messages if m["role"] == "queued"]
        assert cards == expected

    @pytest.mark.asyncio
    async def test_a_running_slot_queues_an_app_message_with_its_admission(self, state):
        slot = _running_slot(state)
        admission = {"queued_containment": {"x": 1}}
        out = await sd.deliver(state, slot, APP_TEXT, sd.app("srv/tool"), admission=admission)
        assert out == sd.DELIVERED_QUEUED
        entry = slot._queue[0]
        assert entry["kind"] == MCP_APP_MESSAGE_KIND
        assert entry["meta"] == {"appLabel": "srv/tool", **admission}
        assert slot.messages[0]["meta"]["kind"] == MCP_APP_MESSAGE_KIND

    @pytest.mark.asyncio
    async def test_a_queued_resource_wake_draws_its_card_live(self, state):
        # Open dashboards draw queue cards from frames, not from the slot's rows.
        slot = _running_slot(state)
        out = await sd.deliver(state, slot, RESOURCE_TEXT, sd.resource("srv", RESOURCE_ID))
        assert out == sd.DELIVERED_QUEUED
        pushed = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_push"]
        assert [p["queue_id"] for p in pushed] == [slot._queue[0]["id"]]
        assert pushed[0]["meta"]["kind"] == RESOURCE_WAKE_KIND

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("steer", "steer_outcome", "expected", "queued"),
        [
            (True, "steered", sd.DELIVERED_STEERED, 0),
            (True, "requeued", sd.DELIVERED_REQUEUED, 0),
            (True, "unavailable", sd.DELIVERED_QUEUED, 1),
            (False, "steered", sd.DELIVERED_QUEUED, 1),
        ],
    )
    async def test_a_running_slot_steers_a_resource_wake_only_when_it_asks(
        self, state, steer, steer_outcome, expected, queued
    ):
        slot = _running_slot(state)
        admission = session_control.containment_meta(state, slot)
        mock = AsyncMock(return_value=steer_outcome)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", mock):
            out = await sd.deliver(
                state,
                slot,
                RESOURCE_TEXT,
                sd.resource("srv", RESOURCE_ID, steer=steer),
                admission=admission,
            )
        assert out == expected
        assert len(slot._queue) == queued
        if steer:
            assert mock.await_args.kwargs == {
                "user_origin": False,
                "admission": admission,
                "nudge_meta": {
                    "cycle": 0,
                    "loop_id": f"resource:{RESOURCE_ID}",
                    sd.RESOURCE_STEER_IDENTITY: {
                        "resourceServer": "srv",
                        "resourceSubscription": RESOURCE_ID,
                        # The containment marks of the queued wake; a URI-only wake
                        # carries no outside text, so it is not a foreign steer.
                        "commands_off": True,
                    },
                },
                "loop_wake": None,
            }
        else:
            mock.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("turn_ended", [False, True])
    async def test_a_steered_resource_wake_a_stop_refused_queues_while_the_turn_runs(
        self, state, turn_ended
    ):
        """A Stop during the steer queues the wake; a turn that ended leaves it owed."""
        slot = _running_slot(state)

        async def _stopped(*_a, **_kw):
            slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            if turn_ended:
                slot.task = None
            return "unavailable"

        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", _stopped):
            out = await sd.deliver(
                state, slot, RESOURCE_TEXT, sd.resource("srv", RESOURCE_ID, steer=True)
            )
        if turn_ended:
            assert out == sd.NOT_DELIVERED and slot._queue == []
        else:
            assert out == sd.DELIVERED_QUEUED
            assert [e["kind"] for e in slot._queue] == [RESOURCE_WAKE_KIND]

    def test_a_queued_resource_wake_cannot_be_edited_into_the_persons_words(self, state):
        slot = _running_slot(state)
        qid = slot.queue_append("wake", kind=RESOURCE_WAKE_KIND, meta={"resourceServer": "srv"})
        assert slot.queue_edit_by_id(qid, "my own words") is False
        assert slot._queue[0]["content"] == "wake"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("case", "starts"),
        [
            ("current", True),
            ("removed", False),
            ("new_id", False),
            ("uri_paused", False),
            ("holder_paused", False),
            ("slot_rebound", False),
            ("no_service", False),
            ("in_place_resubscribe", True),
        ],
    )
    async def test_a_running_slot_revalidates_a_resource_wake_before_drain(
        self, state, case, starts
    ):
        from kiro_crew.dashboard import chat_runner

        slot = _running_slot(state)
        if case == "slot_rebound":
            slot.linked_session_key = "dashboard:original"
        queued_session = effective_session_key(slot)
        admission = session_control.containment_meta(state, slot)
        assert (
            await sd.deliver(
                state,
                slot,
                RESOURCE_TEXT,
                sd.resource("srv", RESOURCE_ID),
                admission=admission,
            )
            == sd.DELIVERED_QUEUED
        )
        (entry,) = slot._queue
        assert entry["kind"] == RESOURCE_WAKE_KIND
        assert entry["meta"] == {
            "resourceServer": "srv",
            "resourceSubscription": RESOURCE_ID,
            # Server-written text: its drained turn runs no slash command.
            "commands_off": True,
            **admission,
        }

        current_id = None if case == "removed" else RESOURCE_ID
        if case == "new_id":
            current_id = "rsub_0000000000000008"
        pause = "uri" if case == "uri_paused" else "holder" if case == "holder_paused" else ""
        service = _resource_service(queued_session, current_id, pause)
        if case == "in_place_resubscribe":
            service.record.subscriptions[RESOURCE_URI].instruction = "replacement instruction"
        if case == "slot_rebound":
            slot.linked_session_key = "dashboard:replacement"
        active_service = None if case == "no_service" else service
        slot.task = None
        run_chat = MagicMock(return_value=MagicMock())
        with (
            patch.object(rs, "active_service", return_value=active_service),
            patch("kiro_crew.dashboard.chat_runner._run_chat", run_chat),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=MagicMock()),
        ):
            started = await chat_runner._start_next_queued_turn(state, slot)

        assert started is starts
        assert slot._queue == []
        if starts:
            assert run_chat.call_args.args[2] == RESOURCE_TEXT
        else:
            run_chat.assert_not_called()
            assert [row for row in slot.messages if row.get("role") == "queued"] == []

    @pytest.mark.asyncio
    async def test_a_subscription_removed_during_the_admission_awaits_drops_its_wake(self, state):
        from kiro_crew.dashboard import chat_runner

        slot = _running_slot(state)
        admission = session_control.containment_meta(state, slot)
        assert (
            await sd.deliver(
                state,
                slot,
                RESOURCE_TEXT,
                sd.resource("srv", RESOURCE_ID),
                admission=admission,
            )
            == sd.DELIVERED_QUEUED
        )
        service = _resource_service(effective_session_key(slot), RESOURCE_ID)

        async def removal_commits_while_parked_work_is_read(_work_ids):
            service.record.subscriptions[RESOURCE_URI].id = "rsub_0000000000000008"
            return None

        admission_service = MagicMock()
        admission_service._cancelled_parked = removal_commits_while_parked_work_is_read
        slot.task = None
        run_chat = MagicMock(return_value=MagicMock())
        with (
            patch.object(rs, "active_service", return_value=service),
            patch(
                "kiro_crew.shared_crew.admission_gate.installed_service",
                return_value=admission_service,
            ),
            patch(
                "kiro_crew.shared_crew.admission_entry.queued_work_ids",
                return_value=["work-1"],
            ),
            patch("kiro_crew.dashboard.chat_runner._run_chat", run_chat),
            patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", return_value=MagicMock()),
        ):
            started = await chat_runner._start_next_queued_turn(state, slot)

        assert started is False
        run_chat.assert_not_called()
        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_a_full_queue_writes_nothing(self, state):
        slot = _running_slot(state)
        with patch("kiro_crew.dashboard.slot_queue_repository.MAX_LIVE_QUEUE_ENTRIES", 0):
            assert await sd.deliver(state, slot, APP_TEXT, sd.app("srv/tool")) == sd.QUEUE_FULL
        assert slot._queue == [] and slot.messages == []

    @pytest.mark.asyncio
    async def test_a_running_slot_steers_a_cron_notification_that_asks(self, state):
        slot = _running_slot(state)
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client

        out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True))

        assert out == sd.DELIVERED_STEERED
        assert slot._queue == []
        client.steer.assert_awaited_once()
        rows = [m for m in slot.messages if m.get("content") == CRON_TEXT]
        assert [r["role"] for r in rows] == ["user"]
        assert rows[0]["meta"]["steer"] is True
        assert rows[0]["meta"][TEXT_INJECTED_META_KEY] is True
        assert HUMAN_TURN_META_KEY not in rows[0]["meta"]
        # A cron is the owner's own crew at work (``note_steer``): with no teammate
        # it leaves the turn's chat mode alone, as a loop's or a conductor's text does.
        assert getattr(slot, "_turn_foreign_steered", False) is False
        # The harness is told the host wrote it, not the user.
        assert client.steer.await_args.kwargs == {"origin": "automation"}

    @pytest.mark.asyncio
    async def test_a_peer_steer_still_tells_the_harness_nothing(self, state):
        slot = _running_slot(state)
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client
        out = await sd.deliver(state, slot, "hi", sd.peer(steer=True), admission={})
        assert out == sd.DELIVERED_STEERED
        assert client.steer.await_args.kwargs == {}

    @pytest.mark.asyncio
    async def test_a_cron_steer_the_turn_cannot_take_is_queued_as_before(self, state):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=STEER_UNAVAILABLE)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True))
        assert out == sd.DELIVERED_QUEUED
        assert steer.await_args.kwargs["user_origin"] is False
        assert steer.await_args.kwargs["automation_origin"] is True
        # The containment is captured before the steer, so a requeue has a baseline.
        assert steer.await_args.kwargs["admission"] == session_control.containment_meta(state, slot)
        assert [q["kind"] for q in slot._queue] == [CRON_NOTIFICATION_KIND]

    @pytest.mark.asyncio
    async def test_a_cron_steer_whose_audience_changed_meanwhile_goes_nowhere(self, state):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=STEER_UNAVAILABLE)
        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer),
            patch(
                "kiro_crew.dashboard.session_control.newly_held_constraints",
                return_value=["mirror"],
            ),
        ):
            out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True))
        assert out == sd.DROPPED_AUDIENCE_CHANGED
        assert slot._queue == []
        assert [m for m in slot.messages if m.get("content") == CRON_TEXT] == []
        # Never silent: the chat shows why the message is not there.
        notices = [m for m in slot.messages if m.get("role") == "notice"]
        assert len(notices) == 1 and "Queued message dropped" in notices[0]["content"]

    @pytest.mark.asyncio
    async def test_a_requeued_cron_steer_is_not_queued_twice(self, state):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=STEER_REQUEUED)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True))
        assert out == sd.DELIVERED_REQUEUED
        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_a_cron_steer_whose_turn_ended_meanwhile_takes_the_idle_path(self, state):
        slot = _running_slot(state)
        idle = AsyncMock(return_value=sd.DELIVERED_TURN)

        async def turn_ends(*_args, **_kwargs):
            slot.task = None
            return STEER_UNAVAILABLE

        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", turn_ends),
            patch.object(sd, "_deliver_idle", idle),
        ):
            out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True))
        assert out == sd.DELIVERED_TURN
        assert idle.await_args.args[3] == sd.cron("nightly")

    @pytest.mark.asyncio
    async def test_a_cron_notification_that_does_not_ask_never_steers(self, state):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=STEER_STEERED)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly"))
        assert out == sd.DELIVERED_QUEUED
        steer.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_running_slot_steers_a_wake_as_a_nudge_row(self, state):
        slot = _running_slot(state)
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client

        out = await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1"), admission={})

        assert out == sd.DELIVERED_STEERED
        rows = [m for m in slot.messages if m.get("content") == WAKE_TEXT]
        assert [r["role"] for r in rows] == ["nudge"]
        assert rows[0]["meta"]["nudge"] == {"cycle": 3, "loop_id": "l1"}
        assert rows[0]["meta"]["steer"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "steer_outcome, expected",
        [("requeued", sd.DELIVERED_REQUEUED), ("unavailable", sd.NOT_DELIVERED)],
    )
    async def test_a_wake_steer_outcome_maps_to_a_delivery(self, state, steer_outcome, expected):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=steer_outcome)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, WAKE_TEXT, sd.automation(3, "l1"))
        assert out == expected
        assert steer.await_args.kwargs["nudge_meta"] == {"cycle": 3, "loop_id": "l1"}
        assert steer.await_args.kwargs["user_origin"] is False


class TestPeer:
    """A peer's text is a ``user`` row on both paths, never the human stamp."""

    @pytest.mark.asyncio
    async def test_an_idle_slot_runs_a_peer_send_as_a_user_row(self, state):
        from kiro_crew.history import HUMAN_TURN_META_KEY

        slot = state.get_or_create_slot("idle")
        ran: list[tuple[str, bool]] = []

        async def _fake_run_chat(_state, _slot, prompt, **kwargs):
            ran.append((prompt, kwargs.get("_sound_automation") is True))

        with patch("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat):
            out = await sd.deliver(state, slot, "peer text", sd.peer(steer=False))
            await slot.task
        assert out == sd.DELIVERED_TURN
        assert ran == [("peer text", True)]
        rows = [m for m in slot.messages if m.get("content") == "peer text"]
        assert [r["role"] for r in rows] == ["user"]
        assert HUMAN_TURN_META_KEY not in (rows[0].get("meta") or {})

    @pytest.mark.asyncio
    async def test_an_idle_peer_send_row_is_pushed_live(self, state):
        """No composer drew the row a peer's text starts, so it is pushed to the open chat."""
        slot = state.get_or_create_slot("idle")
        pushed: list[dict] = []
        slot._on_message = lambda key, msg: pushed.append(msg)
        slot._has_reader = False

        async def _fake_run_chat(_state, _slot, prompt, **_kwargs):
            return None

        with patch("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat):
            out = await sd.deliver(state, slot, "peer text", sd.peer(steer=False))
            await slot.task
        assert out == sd.DELIVERED_TURN
        rows = [m for m in pushed if m.get("role") == "user"]
        assert [r["content"] for r in rows] == ["peer text"]
        stored = next(m for m in slot.messages if m.get("content") == "peer text")
        assert rows[0]["meta"]["mid"] == stored["meta"]["mid"]

    @pytest.mark.asyncio
    async def test_an_idle_peer_send_row_reaches_the_chat_while_a_reader_is_attached(self, state):
        """A finishing stream reader still attached: the row goes out as one identified frame."""
        slot = state.get_or_create_slot("idle")
        slot._on_message = MagicMock()
        slot._has_reader = True
        frames: list[tuple[str, dict]] = []
        state.broadcast_ws = lambda kind, payload: frames.append((kind, payload))

        async def _fake_run_chat(_state, _slot, prompt, **_kwargs):
            return None

        with patch("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat):
            out = await sd.deliver(state, slot, "peer text", sd.peer(steer=False))
            await slot.task
        assert out == sd.DELIVERED_TURN
        slot._on_message.assert_not_called()
        stored = next(m for m in slot.messages if m.get("content") == "peer text")
        sent = [p for kind, p in frames if kind == "chat_message" and p.get("role") == "user"]
        assert [p.get("content") for p in sent] == ["peer text"]
        assert sent[0]["meta"]["mid"] == stored["meta"]["mid"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [False, True])
    async def test_only_the_owners_verified_words_start_a_turn_of_the_owner(self, state, owner):
        slot = state.get_or_create_slot("idle")
        ran: list[dict] = []

        async def _fake_run_chat(_state, _slot, prompt, **kwargs):
            ran.append(kwargs)

        with patch("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat):
            out = await sd.deliver(state, slot, "hi", sd.peer(steer=False, owner=owner))
            await slot.task
        assert out == sd.DELIVERED_TURN
        # The owner's: a turn of the chat's mode, as a typed send; a peer's: no mark.
        assert ran[0].get("_directive_owner_origin", False) is owner
        assert ran[0].get("_directive_user_origin", False) is owner

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [False, True])
    async def test_only_the_owners_verified_steer_keeps_the_owners_turn(self, state, owner):
        slot = _running_slot(state)
        steer = AsyncMock(return_value="steered")
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, "hi", sd.peer(steer=True, owner=owner))
        assert out == sd.DELIVERED_STEERED
        kwargs = steer.await_args.kwargs
        assert (kwargs["owner_origin"], kwargs["user_origin"]) == (owner, owner)
        assert kwargs["automation_origin"] is not owner

    @pytest.mark.asyncio
    async def test_a_peer_send_the_drain_starts_past_a_restored_card_counts_as_started(self, state):
        """An unsent restored card waits for the person; the peer text behind it runs."""
        from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

        slot = state.get_or_create_slot("idle")
        slot.queue_append("restored card")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        ran: list[str] = []

        async def _fake_run_chat(_state, _slot, prompt, **_kwargs):
            ran.append(prompt)

        with patch("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat):
            out = await sd.deliver(state, slot, "peer text", sd.peer(steer=False))
            await slot.task
        assert out == sd.DELIVERED_TURN
        assert ran == ["peer text"]
        assert [entry["content"] for entry in slot._queue] == ["restored card"]

    @pytest.mark.asyncio
    async def test_a_steer_that_finds_the_turn_ended_delivers_nothing(self, state):
        """The steer arm alone: the caller's fallback is the one delivery."""
        slot = state.get_or_create_slot("idle")
        steer = AsyncMock()
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, "late", sd.peer(steer=True), admission={})
        assert out == sd.NOT_DELIVERED
        steer.assert_not_awaited()
        assert slot.messages == [] and slot._queue == [] and slot.task is None

    @pytest.mark.asyncio
    async def test_a_running_slot_queues_a_peer_send_that_did_not_ask_to_steer(self, state):
        slot = _running_slot(state)
        steer = AsyncMock()
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(
                state, slot, "later", sd.peer(steer=False), queue_meta={"sendOrigin": "x"}
            )
        assert out == sd.DELIVERED_QUEUED
        steer.assert_not_awaited()
        assert slot._queue[0]["content"] == "later"
        assert slot._queue[0]["meta"]["sendOrigin"] == "x"
        assert slot._queue[0]["meta"][sd.SOUND_AUTOMATION_META_KEY] is True

    @pytest.mark.asyncio
    async def test_a_running_slot_steers_a_peer_send_as_a_user_row(self, state):
        slot = _running_slot(state)
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client

        out = await sd.deliver(state, slot, "now", sd.peer(steer=True), admission={})

        assert out == sd.DELIVERED_STEERED
        rows = [m for m in slot.messages if m.get("content") == "now"]
        assert [r["role"] for r in rows] == ["user"]
        assert rows[0]["meta"]["steer"] is True
        assert "nudge" not in rows[0]["meta"]
        assert slot._run_automation_started is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "steer_outcome, expected",
        [("requeued", sd.DELIVERED_REQUEUED), ("unavailable", sd.NOT_DELIVERED)],
    )
    async def test_a_peer_steer_outcome_maps_to_a_delivery(self, state, steer_outcome, expected):
        slot = _running_slot(state)
        steer = AsyncMock(return_value=steer_outcome)
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            out = await sd.deliver(state, slot, "now", sd.peer(steer=True), admission={"a": 1})
        assert out == expected
        assert steer.await_args.kwargs["user_origin"] is False
        assert steer.await_args.kwargs["automation_origin"] is True
        assert steer.await_args.kwargs["admission"] == {"a": 1}
        assert "nudge_meta" not in steer.await_args.kwargs


def test_origin_row_is_the_one_mapping():
    assert sd.origin_row(sd.automation(2, "l"))[:2] == ("nudge", "msg msg-nudge")
    assert sd.origin_row(sd.cron("c"))[0] == "inject"
    assert sd.origin_row(sd.app("a"))[0] == "inject"
    with pytest.raises(ValueError):
        sd.origin_row(sd.Origin("person"))


class TestCallersRouteThroughDeliver:
    """Each sender names its origin and leaves idle-vs-running to the session."""

    @pytest.mark.asyncio
    async def test_a_script_cron_result_is_delivered_as_cron(self):
        from test_slack_gateway_cron_exec_coverage import (
            _cron_cb,
            _job,
            _make_orchestrator,
            _mock_dashboard_state,
            _mock_slot,
        )

        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        slot = _mock_slot(running=False)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2")
        deliver = AsyncMock(return_value=sd.DELIVERED_TURN)
        with patch.object(sd, "deliver", deliver):
            async with _cron_cb(orch, script_result={"status": "report", "message": "ok"}) as cb:
                await cb(job)
        origin = deliver.await_args.args[3]
        assert origin.kind == sd.ORIGIN_CRON
        assert deliver.await_args.args[1] is slot

    @pytest.mark.asyncio
    async def test_a_work_ledger_wake_is_delivered_as_automation(self):
        from test_work_ledger_wake_delivery import _ledger_loop, _orchestrator, _slot

        orch = _orchestrator()
        loop = _ledger_loop()
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        deliver = AsyncMock(side_effect=[sd.NOT_DELIVERED, sd.DELIVERED_STEERED])
        with (
            patch.object(sd, "deliver", deliver),
            patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
            patch.object(orch, "_work_ledger_wake_text", AsyncMock(return_value=WAKE_TEXT)),
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
        # The running slot declines the fire's turn starter; the steer is a second
        # delivery that brings none.
        fire, steer = deliver.await_args_list
        assert "start_turn" in fire.kwargs and "start_turn" not in steer.kwargs
        origin = steer.args[3]
        assert origin.kind == sd.ORIGIN_AUTOMATION
        assert origin.nudge == {
            "cycle": loop.cycle_count + 1,
            "loop_id": loop.id,
            sd.WAKE_GENERATION: loop.config_generation,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True])
    async def test_the_session_picks_whether_a_nudge_fire_starts_its_turn(self, running):
        from test_work_ledger_wake_delivery import _ledger_loop, _orchestrator, _slot

        from kiro_crew.monitoring.models import MonitorDispatchResult

        orch = _orchestrator()
        loop = _ledger_loop()
        orch.dashboard_state.get_slot = MagicMock(return_value=_slot(running=running))
        start = AsyncMock(return_value=MonitorDispatchResult.DISPATCHED)
        with (
            patch.object(orch, "_start_dashboard_wake_turn", start),
            patch.object(orch, "_work_ledger_wake_text", AsyncMock(return_value="")),
        ):
            assert await orch._fire_dashboard_nudge(loop) is not running
        assert start.await_count == (0 if running else 1)


class TestRequeuedCronSteer:
    """A cron's steer the turn accepted but never read goes back as its cron card."""

    def _requeued(self, state):
        from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers
        from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY

        slot = state.get_or_create_slot("cronsteer")
        slot.queue_append("please also fix the login bug", directive_user_origin=True)
        slot._pending_steers = [CRON_TEXT]
        slot._steer_attachment_meta = {CRON_TEXT: {WIRE_AUTOMATION_META_KEY: True}}
        _requeue_unconsumed_steers(state, slot)
        return slot

    def test_the_requeued_entry_is_a_cron_notification(self, state):
        from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY

        head = self._requeued(state)._queue[0]
        assert head["content"] == CRON_TEXT
        assert head["kind"] == CRON_NOTIFICATION_KIND
        assert head["meta"][WIRE_AUTOMATION_META_KEY] is True

    def test_a_new_mirror_drops_it_like_a_plain_entry(self, state):
        from kiro_crew.dashboard.chat_turn.steer_queue import _drop_stale_admissions

        slot = self._requeued(state)
        head_id = slot._queue[0]["id"]
        slot._queue[0]["meta"]["containment"] = {"mirror": None}
        with patch(
            "kiro_crew.dashboard.session_control.newly_held_constraints",
            side_effect=lambda now, meta, **_k: (
                ["mirror"] if meta and meta.get("containment") else []
            ),
        ):
            _drop_stale_admissions(state, slot)
        assert head_id not in [q["id"] for q in slot._queue]

    def test_a_plain_cron_card_stays_exempt(self, state):
        from kiro_crew.dashboard.chat_turn.steer_queue import _drop_stale_admissions

        slot = _running_slot(state, "plaincron")
        slot.queue_append(CRON_TEXT, kind=CRON_NOTIFICATION_KIND, meta={"containment": {}})
        with patch(
            "kiro_crew.dashboard.session_control.newly_held_constraints",
            return_value=["mirror"],
        ):
            _drop_stale_admissions(state, slot)
        assert [q["content"] for q in slot._queue] == [CRON_TEXT]

    def test_it_is_not_a_persons_follow_up(self, state):
        from kiro_crew.dashboard.chat_turn.steer_queue import _has_user_queued_followup

        slot = self._requeued(state)
        slot._queue = slot._queue[:1]
        assert _has_user_queued_followup(slot) is False

    def test_the_drain_never_merges_it_into_the_persons_text(self, state):
        from kiro_crew.dashboard.chat_utils import _dequeue_next_message

        slot = self._requeued(state)
        first, first_items = _dequeue_next_message(slot, merge_enabled=True)
        assert (first, len(first_items)) == (CRON_TEXT, 1)

    @pytest.mark.asyncio
    async def test_it_drains_as_the_cron_actor_and_keeps_a_pending_synthesis(self, state):
        from kiro_crew.dashboard import chat_runner

        slot = self._requeued(state)
        slot._pending_synthesis = True
        slot._synthesis_completion_turns = 2
        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", return_value=MagicMock()) as run_chat,
        ):
            assert await chat_runner._start_next_queued_turn(state, slot, end_batch=True) is True
        assert run_chat.call_args.kwargs.get("_turn_actor") == "cron"
        assert slot._pending_synthesis is True
        assert slot._synthesis_completion_turns == 2

    @pytest.mark.asyncio
    async def test_its_cron_card_replaces_the_steer_row(self, state):
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers

        slot = _running_slot(state, "cronsteer2")
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client
        assert await sd.deliver(state, slot, CRON_TEXT, sd.cron("nightly", steer=True)) == (
            sd.DELIVERED_STEERED
        )
        # The turn ends before reading it.
        slot.task = None
        _requeue_unconsumed_steers(state, slot)
        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
        ):
            assert await chat_runner._start_next_queued_turn(state, slot) is True
        rows = [m for m in slot.messages if m.get("content") == CRON_TEXT]
        assert [(r["role"], (r.get("meta") or {}).get("steerState")) for r in rows] == [
            ("user", "superseded"),
            ("inject", None),
        ]


def test_a_pending_cron_steer_is_not_a_person_stepping_in():
    from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY
    from kiro_crew.dashboard.steer_wire_origin import person_pending_steers

    slot = SimpleNamespace(
        _pending_steers=[CRON_TEXT, "stop, do not delete it"],
        _steer_attachment_meta={CRON_TEXT: {WIRE_AUTOMATION_META_KEY: True}},
    )
    assert person_pending_steers(slot) == ["stop, do not delete it"]

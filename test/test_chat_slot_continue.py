"""Tests for POST /api/chat/slots/{slot}/continue.

The frontend decides whether to OFFER Continue (it holds the transcript locally).
This endpoint is the authority that AUTHORIZES it: the client's view is a lagging
WS snapshot, so a press landing as a turn starts — or a second browser tab acting
on a stale cache — must be refused here rather than dispatching a duplicate turn
against one slot.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.chat_handlers import (
    _is_interrupted,
    api_chat_slot_continue,
    session_start_failure_streak,
)
from kiro_crew.dashboard.chat_utils import SESSION_START_FAILED_KIND, SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.deny_override import opener_is_outside
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.system_notice_kinds import SESSION_SWITCH_KIND


def _make_app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/continue", api_chat_slot_continue)
    return app


def _mock_state(slot: _ChatSlot | None = None) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {}
    if slot:
        state._slots[slot.key] = slot
    state.push_slots_update = MagicMock()
    state.broadcast_ws = MagicMock()
    # Explicit "this slot has no background children". Left as a MagicMock the
    # sub-agent guard would see a truthy running list and refuse EVERY test, and
    # left off the spec entirely it would be skipped silently — either way the
    # other guards would stop being what the tests actually exercise.
    state.subagents = None
    return state


@pytest.fixture
def _patched(monkeypatch):
    """Neutralize SEL and the real turn dispatcher.

    Deliberately does NOT stub a readiness gate: Continue is an ordinary send and
    is not readiness-gated (``test_not_readiness_gated`` pins that). Stubbing one
    here is what hid the defect where a slow ``kiro-cli`` probe refused every
    press with a 503.
    """
    mock_sel = MagicMock()
    mock_sel.log_tool_invocation = MagicMock()
    started = AsyncMock(return_value=True)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=mock_sel),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", started),
    ):
        yield started


class TestIsInterrupted:
    """The predicate mirrors `selectTurnInterrupted` in website/src/store/chat/selectors.ts."""

    def test_empty_transcript_is_not_interrupted(self):
        assert _is_interrupted(_ChatSlot("s")) is False

    def test_trailing_user_row_is_interrupted(self):
        # Gateway restarted mid-turn: the task died and nothing was appended.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        assert _is_interrupted(slot) is True

    def test_clean_completion_is_not_interrupted(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("assistant", "all done", "msg msg-a")
        assert _is_interrupted(slot) is False

    def test_error_after_assistant_is_interrupted(self):
        # Streamed partway then died — shape-identical to a clean completion
        # except for the trailing error row.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("assistant", "starting…", "msg msg-a")
        slot.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
        assert _is_interrupted(slot) is True

    def test_superseded_error_is_not_interrupted(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("error", "boom", "msg msg-err")
        slot.append("user", "again", "msg msg-u")
        slot.append("assistant", "done", "msg msg-a")
        assert _is_interrupted(slot) is False

    def test_compaction_notice_is_not_the_floor(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("assistant", "Auto-compacted at 80%.", "msg msg-a", meta={"kind": "compaction"})
        assert _is_interrupted(slot) is True


class TestContinueSlotTurnRestored:
    """allow_restored_queue=False keeps the pre-PR refusal for agent-tool callers."""

    @pytest.mark.asyncio
    async def test_agent_tool_path_refuses_restored_queue_on_interrupted_slot(self, _patched):
        # session_retry / session_continue leave allow_restored_queue=False (the
        # default). Even when the slot is interrupted and every queue entry is
        # restored, the agent-tool path refuses with slot_queue_pending.
        # Restored cards must not be auto-dispatched by an agent call.
        from kiro_crew.dashboard.chat_handlers import continue_slot_turn

        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append(
            "error",
            "This turn was interrupted when the app restarted.",
            "msg msg-err",
            meta={"kind": "gateway_restart_interruption"},
        )
        slot.queue_append("restored item")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        state = _mock_state(slot)
        from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal

        with pytest.raises(SlotContinueRefusal) as exc_info:
            await continue_slot_turn(
                state,
                slot,
                directive_user_origin=False,
                via="session_control",
                require_interrupted=True,
                # allow_restored_queue=False (default) — agent-tool path
            )
        assert exc_info.value.code == "slot_queue_pending"
        assert exc_info.value.status == 409
        # Queue unchanged; no recovery inserted.
        assert len(slot._queue) == 1
        assert slot._queue[0]["content"] == "restored item"


class TestQueueEntryViewRestored:
    """queue_entry_view projects restored=True for entries tagged RESTORED_QUEUE_KEY."""

    def test_restored_entry_carries_meta_restored(self):
        from kiro_crew.dashboard.chat_delivery import queue_entry_view

        entry = {
            "id": "q1",
            "content": "do something",
            RESTORED_QUEUE_KEY: True,
        }
        view = queue_entry_view(entry)
        assert view.get("meta", {}).get("restored") is True

    def test_live_entry_has_no_meta_restored(self):
        from kiro_crew.dashboard.chat_delivery import queue_entry_view

        live_entry = {"id": "q2", "content": "do something else"}
        view = queue_entry_view(live_entry)
        assert "restored" not in (view.get("meta") or {})


class TestChatSlotContinue:
    @pytest.mark.asyncio
    async def test_unknown_slot_returns_404_with_code(self, _patched):
        state = _mock_state()
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/missing/continue")
            assert resp.status == 404
            assert (await resp.json())["code"] == "slot_not_found"

    @pytest.mark.asyncio
    async def test_running_slot_is_refused(self, _patched):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.task = MagicMock()
        slot.task.done = MagicMock(return_value=False)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_running"

    @pytest.mark.asyncio
    async def test_queued_on_finished_slot_is_refused(self, _patched):
        # A settled conversation + live queue: the runner is about to pick up the
        # next item on its own, so adding a continuation here would double-fire.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("assistant", "done", "msg msg-a")
        slot.queue_append("next one")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_queue_pending"

    @pytest.mark.asyncio
    async def test_queued_on_interrupted_slot_is_allowed(self, _patched):
        # A gateway-restart interruption with a restored queue must not block
        # Resume: the restored queue is never auto-drained on boot, so there is
        # no double-fire risk. The recovery is inserted at the head (position 0)
        # and runs before the restored items.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append(
            "error",
            "This turn was interrupted when the app restarted.",
            "msg msg-err",
            meta={"kind": "gateway_restart_interruption"},
        )
        slot.queue_append("also do this")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        # The recovery is at the head; the restored queue item is behind it.
        assert slot._queue[0]["content"].startswith("[Continue ")
        assert slot._queue[1]["content"] == "also do this"

    @pytest.mark.asyncio
    async def test_resume_with_restored_queue_orders_recovery_first(self, _patched):
        # The order contract: recovery (interrupted turn) at position 0, then
        # each restored queue item in their original order. Nothing is dropped
        # or duplicated. _start_next_queued_turn is mocked, so the queue holds
        # all entries after the call.
        slot = _ChatSlot("s")
        slot.append("user", "first request", "msg msg-u")
        slot.append(
            "error",
            "This turn was interrupted when the app restarted.",
            "msg msg-err",
            meta={"kind": "gateway_restart_interruption"},
        )
        slot.queue_append("do A next")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        slot.queue_append("do B after A")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        # Exact order: recovery first, then the two restored items unchanged.
        assert len(slot._queue) == 3
        assert slot._queue[0].get("kind") == "synthetic_recovery"
        assert slot._queue[0]["content"].startswith("[Continue ")
        assert slot._queue[1]["content"] == "do A next"
        assert slot._queue[2]["content"] == "do B after A"

    @pytest.mark.asyncio
    async def test_second_resume_on_interrupted_with_pending_recovery_is_noop(self, _patched):
        # Once the first Resume press inserts a recovery at the queue head,
        # a second press before that recovery starts running must be refused:
        # inserting a duplicate recovery would run the interrupted turn twice.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append(
            "error",
            "This turn was interrupted when the app restarted.",
            "msg msg-err",
            meta={"kind": "gateway_restart_interruption"},
        )
        slot.queue_append("queued item")
        slot._queue[-1][RESTORED_QUEUE_KEY] = True
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            # First press: recovery inserted at head.
            resp1 = await client.post("/api/chat/slots/s/continue")
            assert resp1.status == 200
            assert slot._queue[0].get("kind") == "synthetic_recovery"
            # Second press: recovery already at head -- must be a no-op.
            resp2 = await client.post("/api/chat/slots/s/continue")
            assert resp2.status == 409
            assert (await resp2.json())["code"] == "slot_queue_pending"
        # Queue is unchanged since the first insert; no duplicate.
        assert len(slot._queue) == 2
        assert slot._queue[0].get("kind") == "synthetic_recovery"
        assert slot._queue[1]["content"] == "queued item"

    @pytest.mark.asyncio
    async def test_parked_recovery_second_resume_returns_slot_queue_pending(self, monkeypatch):
        # (c) Second Resume on a slot whose recovery is parked.
        #
        # The first Resume inserts a recovery at the queue head; with memory
        # preparation still running, _start_next_queued_turn returns False and
        # it stays parked there. The second press hits case 1b: that recovery
        # has no RESTORED_QUEUE_KEY, so it is refused with 409
        # slot_queue_pending and no second recovery is inserted.
        mock_sel = MagicMock()
        mock_sel.log_tool_invocation = MagicMock()
        # Parked: _start_next_queued_turn returns False; recovery stays at head.
        started = AsyncMock(return_value=False)
        with (
            patch("kiro_crew.dashboard.chat_handlers.sel", return_value=mock_sel),
            patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", started),
        ):
            slot = _ChatSlot("s")
            slot.append("user", "hi", "msg msg-u")
            slot.append(
                "error",
                "This turn was interrupted when the app restarted.",
                "msg msg-err",
                meta={"kind": "gateway_restart_interruption"},
            )
            slot.queue_append("queued item")
            slot._queue[-1][RESTORED_QUEUE_KEY] = True
            state = _mock_state(slot)
            async with TestClient(TestServer(_make_app(state))) as client:
                # First press: recovery inserted at head. Parked -- does not start.
                resp1 = await client.post("/api/chat/slots/s/continue")
                assert resp1.status == 200
                assert slot._queue[0].get("kind") == "synthetic_recovery"
                started.assert_called_once()
                # Second press: case 1b fires (recovery has no RESTORED_QUEUE_KEY) -> 409, no duplicate.
                resp2 = await client.post("/api/chat/slots/s/continue")
                assert resp2.status == 409
                assert (await resp2.json())["code"] == "slot_queue_pending"
            assert len(slot._queue) == 2
            assert slot._queue[0].get("kind") == "synthetic_recovery"
            assert slot._queue[1]["content"] == "queued item"

    @pytest.mark.asyncio
    async def test_live_queue_on_interrupted_slot_is_refused(self, _patched):
        # (d) Live (non-restored) queue entry on an interrupted slot is refused.
        #
        # sanitize_restored_queue tags entries restored at boot with
        # RESTORED_QUEUE_KEY; an entry added in THIS process has no tag. A live
        # held entry (sign-in or memory-preparation hold) may drain once the
        # hold clears, so Resume would race that drain: any untagged entry ->
        # case 1b -> SlotContinueRefusal.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append(
            "error",
            "This turn was interrupted when the app restarted.",
            "msg msg-err",
            meta={"kind": "gateway_restart_interruption"},
        )
        # This entry is LIVE (no RESTORED_QUEUE_KEY), as if added after restart
        # by a sign-in / memory-preparation hold.
        slot.queue_append("live item from this process")
        # No slot._queue[-1][RESTORED_QUEUE_KEY] = True -- intentionally absent.
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_queue_pending"
        # Queue unchanged; no recovery inserted.
        assert len(slot._queue) == 1
        assert slot._queue[0]["content"] == "live item from this process"
        _patched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_settled_conversation_is_allowed_as_a_plain_continue(self, _patched):
        # A clean completion is NOT refused: os._exit on a force-quit runs no
        # cleanup, so a killed turn writes no error row and reads exactly like
        # this. Refusing this shape is what left a force-quit with no way back.
        # The wording is what changes, not the availability.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("assistant", "all done", "msg msg-a")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        entry = slot._queue[0]
        assert entry["content"].startswith("[Continue — requested by the user]")
        # Must NOT tell a model that finished cleanly it was interrupted — that
        # sends it hunting for half-done work that does not exist.
        assert "was interrupted before it finished" not in entry["content"]
        assert "pressed Continue" in entry["content"]

    @pytest.mark.asyncio
    async def test_running_subagents_are_refused(self, _patched):
        # slot.running is False here — the PARENT turn ends while its children
        # keep going — so no other guard catches this. A synthetic recovery entry
        # satisfies is_system_injection_item, so the queue's hold_users gate would
        # drain it straight through and interleave a parent turn with its own
        # children's completion injections.
        slot = _ChatSlot("s")
        slot.append("user", "spawn some agents", "msg msg-u")
        slot.append("assistant", "Spawned 2 agents, waiting…", "msg msg-a")
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=["agent-1"])
        state.subagents._queued_depth = MagicMock(return_value=0)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"
        # Refused on the RUNNING child alone, with an empty queue.
        state.subagents.running_agents_for.assert_called_with("dashboard:s")
        assert not slot._queue
        _patched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_subagent_probe_failure_fails_closed(self, _patched):
        # running_agents_for returning None is the probe FAILING, not "no
        # children". Treating the two alike would dispatch the very interleaved
        # turn the guard exists to prevent.
        slot = _ChatSlot("s")
        slot.append("user", "spawn some agents", "msg msg-u")
        slot.append("assistant", "Spawned 2 agents, waiting…", "msg msg-a")
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=None)
        state.subagents._queued_depth = MagicMock(return_value=0)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"
        assert not slot._queue

    @pytest.mark.asyncio
    async def test_queued_subagents_are_refused(self, _patched):
        # A spawn that hit the concurrency/stagger gate is deliberately NOT in
        # `_agents` (SubagentInfo.queued), so running_agents_for returns [] while
        # a child is still pending — and it WILL start on its own and write
        # concurrently with the turn this endpoint would dispatch.
        slot = _ChatSlot("s")
        slot.append("user", "spawn a wave", "msg msg-u")
        slot.append("assistant", "Spawned 8 agents.", "msg msg-a")
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=[])
        state.subagents._queued_depth = MagicMock(return_value=3)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"
        assert not slot._queue
        _patched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_channel_born_slot_probes_its_linked_session_key(self, _patched):
        # A slot born on a channel carries the channel key, and its children
        # register under THAT. Probing "dashboard:<key>" would match nothing and
        # wave the continuation straight through.
        slot = _ChatSlot("s")
        slot.linked_session_key = "slack:1700000000.123456"
        slot.append("user", "spawn some agents", "msg msg-u")
        slot.append("assistant", "Spawned 2 agents.", "msg msg-a")
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=["agent-1"])
        state.subagents._queued_depth = MagicMock(return_value=0)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"
        state.subagents.running_agents_for.assert_called_with("slack:1700000000.123456")

    @pytest.mark.asyncio
    async def test_unreadable_queue_fails_closed(self, _patched):
        # An exploding queue probe is UNKNOWN children, not zero children.
        slot = _ChatSlot("s")
        slot.append("user", "spawn a wave", "msg msg-u")
        slot.append("assistant", "Spawned some agents.", "msg msg-a")
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=[])
        state.subagents._queued_depth = MagicMock(side_effect=RuntimeError("boom"))
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"

    @pytest.mark.asyncio
    async def test_inflight_result_delivery_is_refused(self, _patched):
        # The last child can finish — emptying BOTH probes — while its completion
        # injection is still landing. A turn started in that window interleaves
        # with the injection and corrupts transcript order. The runner's own
        # synthesis gate pairs these two conditions for the same reason.
        slot = _ChatSlot("s")
        slot.append("user", "spawn some agents", "msg msg-u")
        slot.append("assistant", "Spawned 2 agents.", "msg msg-a")
        slot._subagent_deliveries_inflight = 1
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=[])
        state.subagents._queued_depth = MagicMock(return_value=0)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_subagents_running"
        assert not slot._queue
        _patched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_finished_subagents_do_not_block(self, _patched):
        # The guard must not be a permanent veto on any slot that ever spawned:
        # no running children, an empty queue AND no delivery in flight is a slot
        # whose children are genuinely done.
        slot = _ChatSlot("s")
        slot.append("user", "spawn some agents", "msg msg-u")
        slot.append("assistant", "All 2 agents reported back.", "msg msg-a")
        assert slot._subagent_deliveries_inflight == 0
        state = _mock_state(slot)
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=[])
        state.subagents._queued_depth = MagicMock(return_value=0)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        assert len(slot._queue) == 1

    @pytest.mark.asyncio
    async def test_brand_new_session_is_refused(self, _patched):
        state = _mock_state(_ChatSlot("s"))
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_empty"

    @pytest.mark.asyncio
    async def test_scaffolding_only_transcript_is_refused(self, _patched):
        # A compaction notice is assistant-ROLE but not conversation: a
        # continuation queued here would reach the model with nothing under it.
        slot = _ChatSlot("s")
        slot.append("assistant", "Auto-compacted at 80%.", "msg msg-a", meta={"kind": "compaction"})
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            assert (await resp.json())["code"] == "slot_empty"

    @pytest.mark.asyncio
    async def test_not_readiness_gated(self, _patched):
        """A not-ready readiness service must not refuse Continue.

        Continue is an ordinary send, so the ACP attempt decides; a ``kiro-cli`` probe
        timeout would read as signed-out and answer 503. The service is wired both ways
        ``kiro_readiness._service`` resolves it.
        """
        service = MagicMock()
        service.session_ready = AsyncMock(return_value=False)
        service.verified_ready = AsyncMock(return_value=False)
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        state = _mock_state(slot)
        state.kiro_prerequisite_service = service
        app = _make_app(state)
        app["kiro_prerequisite_service"] = service
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
        _patched.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_interrupted_turn_queues_the_continuation_and_dispatches(self, _patched):
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
            assert (await resp.json())["ok"] is True
        # Dispatch goes through the runner's own dequeue path so the row lands as
        # an `inject` (folding into RecoveryCard) rather than a user bubble.
        _patched.assert_awaited_once()
        assert len(slot._queue) == 1
        entry = slot._queue[0]
        assert entry["kind"] == SYNTHETIC_RECOVERY_KIND
        assert entry["content"].startswith("[Continue — requested by the user]")
        # An unanswered user row IS visible evidence, so this arm keeps the
        # resume wording.
        assert "was interrupted before it finished" in entry["content"]

    @pytest.mark.asyncio
    async def test_trailing_error_keeps_the_resume_wording(self, _patched):
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        slot.append("assistant", "starting…", "msg msg-a")
        slot.append("error", "⟳ Connection lost — please retry.", "msg msg-e")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        assert "was interrupted before it finished" in slot._queue[0]["content"]

    @pytest.mark.asyncio
    async def test_app_token_cannot_continue_a_foreign_slot(self, _patched):
        # Not a read: resuming dispatches an agent turn that runs tools and writes
        # to the repo, so an app token must not reach a slot it does not own. The
        # response is the same indistinguishable 404 as the send path, so it cannot
        # serve to probe which foreign slots exist.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot._app = "other-app"
        state = _mock_state(slot)
        app = _make_app(state)

        @web.middleware
        async def _as_app(request, handler):
            request["app"] = "attacker-app"
            return await handler(request)

        app.middlewares.append(_as_app)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 404
            assert (await resp.json())["code"] == "slot_not_found"
        assert not slot._queue

    @pytest.mark.asyncio
    async def test_app_token_can_continue_its_own_slot(self, _patched):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot._app = "my-app"
        state = _mock_state(slot)
        app = _make_app(state)

        @web.middleware
        async def _as_app(request, handler):
            request["app"] = "my-app"
            return await handler(request)

        app.middlewares.append(_as_app)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200

    @pytest.mark.asyncio
    async def test_continuation_never_claims_prior_work_exists(self, _patched):
        # The runner's POSTTOKEN continuation asserts "the work already done
        # above ... is preserved". On a zero-output interruption that is false, so
        # the manual continuation must not reuse that wording.
        slot = _ChatSlot("s")
        slot.append("user", "first ever prompt", "msg msg-u")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post("/api/chat/slots/s/continue")
        body = slot._queue[0]["content"]
        assert "already done above" not in body
        assert "if nothing was done yet" in body


_START_TIMEOUT = (
    "Request session/new timed out after 90s (4/4 session-injected MCP server(s) reported)"
)


def _start_failed(slot: _ChatSlot) -> None:
    """Append the terminal error row a session start that timed out leaves behind.

    Same shape ``chat_runner`` writes: an ``error`` row stamped with the
    structural ``session_start_failed`` kind, decided from the exception's tag
    and never from the prose.
    """
    slot.append("error", _START_TIMEOUT, "msg msg-err", meta={"kind": SESSION_START_FAILED_KIND})


def _resumed(slot: _ChatSlot) -> None:
    """Append the ``inject`` row a Resume press lands as (the RecoveryCard row)."""
    slot.append(
        "inject",
        "[Continue — requested by the user] …",
        "msg msg-inject",
        meta={"injectKind": "recovery"},
    )


def _typed_switch(slot: _ChatSlot, agent: str = "B") -> None:
    """Append the line a typed ``/agent`` switch leaves (``agent_switch`` route)."""
    slot.append(
        "assistant",
        f"Switched to agent: {agent}",
        "msg msg-a",
        meta={"kind": SESSION_SWITCH_KIND, "announced": True},
    )


def _picker_switch(slot: _ChatSlot) -> None:
    """Append the boundary row the agent picker leaves: the notice kind, no mark."""
    slot.append("assistant", "Switched agent to B", "msg msg-a", meta={"kind": SESSION_SWITCH_KIND})


class TestSessionStartFailureStreak:
    """The predicate mirrors `sessionStartFailureStreak` in website/src/lib/chatErrorRecovery.ts."""

    def test_no_failures(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        assert session_start_failure_streak(slot.messages) == 0

    def test_one_failure(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1

    def test_resume_rows_between_failures_do_not_break_the_streak(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        _resumed(slot)
        _start_failed(slot)
        _resumed(slot)
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 3

    def test_a_new_user_message_resets_the_streak(self):
        # Typing again is a deliberate retry with a new request behind it, so the
        # count starts over; only the failures since that row are consecutive.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        _resumed(slot)
        _start_failed(slot)
        slot.append("user", "try again", "msg msg-u")
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1

    def test_a_different_error_kind_ends_the_streak(self):
        # Two errors in a row are not two SESSION-START failures: a plain
        # connection-lost row between them is a different failure, so the
        # start-specific guidance must not fire on it.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        slot.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
        assert session_start_failure_streak(slot.messages) == 0
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1

    def test_a_turn_opening_row_ends_the_streak(self):
        # A failure that belongs to an EARLIER turn must not cost this turn its
        # first Resume: a cron injection, a synthesis row, a nudge or a sub-agent
        # completion each begin new work, so the walk stops there. A `recovery`
        # inject (the Resume row) continues the same turn and is walked past.
        for opener in (
            lambda slot: slot.append(
                "inject", '[Cron notification from "job"] …', "x", meta={"injectKind": "cron"}
            ),
            lambda slot: slot.append("inject", "synthesis", "x", meta={"injectKind": "synthesis"}),
            lambda slot: slot.append("inject", "workflow", "x", meta={"injectKind": "workflow"}),
            lambda slot: slot.append("inject", "heartbeat", "x", meta={"injectKind": "heartbeat"}),
            lambda slot: slot.append(
                "inject", "[Webhook wake] …", "x", meta={"injectKind": "resource"}
            ),
            lambda slot: slot.append("nudge", "[auto-nudge cycle 2]", "x"),
            lambda slot: slot.append("subagent", "[Subagent completion event] …", "x"),
        ):
            slot = _ChatSlot("s")
            slot.append("user", "hi", "msg msg-u")
            _start_failed(slot)
            opener(slot)
            _start_failed(slot)
            assert session_start_failure_streak(slot.messages) == 1

    def test_an_untagged_timeout_row_is_not_counted(self):
        # The kind is the discriminator, never the prose: a row that merely SAYS
        # "timed out" (an older gateway's row, or a copy edit) counts for nothing.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        slot.append("error", _START_TIMEOUT, "msg msg-err")
        assert session_start_failure_streak(slot.messages) == 0

    def test_a_typed_agent_switch_starts_the_count_over(self):
        # The next start runs on the agent just typed, so the old agent's
        # failure is not part of its streak.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        _typed_switch(slot)
        _resumed(slot)
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1

    def test_two_typed_switches_each_start_the_count_over(self):
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        _typed_switch(slot, "B")
        _resumed(slot)
        _start_failed(slot)
        _typed_switch(slot, "C")
        assert session_start_failure_streak(slot.messages) == 0
        _resumed(slot)
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1

    def test_the_picker_switch_notice_is_walked_past(self):
        # Only the typed line carries the mark; the picker's notice row keeps
        # the walk going, as on main.
        slot = _ChatSlot("s")
        slot.append("user", "hi", "msg msg-u")
        _start_failed(slot)
        _picker_switch(slot)
        _resumed(slot)
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 2

    def test_a_user_row_carrying_the_mark_still_ends_the_streak(self):
        slot = _ChatSlot("s")
        _start_failed(slot)
        slot.append(
            "user", "again", "msg msg-u", meta={"kind": SESSION_SWITCH_KIND, "announced": True}
        )
        _start_failed(slot)
        assert session_start_failure_streak(slot.messages) == 1


class TestChatSlotContinueAfterRepeatedStartFailures:
    @pytest.mark.asyncio
    async def test_first_resume_after_a_start_failure_is_unchanged(self, _patched):
        # ONE failed start is exactly what Resume exists for: the first press
        # queues the same continuation it always did, with the resume wording.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
        _patched.assert_awaited_once()
        assert len(slot._queue) == 1
        assert slot._queue[0]["kind"] == SYNTHETIC_RECOVERY_KIND
        assert "was interrupted before it finished" in slot._queue[0]["content"]

    @pytest.mark.asyncio
    async def test_second_consecutive_start_failure_refuses_the_rerun(self, _patched):
        # The loop from the field report: Resume -> same session/new -> same 90s
        # wall -> Resume. Continue has no new information on the second press
        # (nothing changed between the two identical starts), so re-issuing the
        # start is refused and the response names the remedy.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        _start_failed(slot)
        _resumed(slot)
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            body = await resp.json()
        assert body["code"] == "session_start_repeat"
        assert "kirocrew restart" in body["error"]
        assert not slot._queue
        _patched.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_typed_message_after_the_refusal_starts_the_count_over(self, _patched):
        # The refusal is not a latch on the slot. Typing is still allowed and IS
        # a new attempt; if that one fails once, Resume is offered again.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        _start_failed(slot)
        _resumed(slot)
        _start_failed(slot)
        slot.append("user", "once more", "msg msg-u")
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
        assert len(slot._queue) == 1

    @pytest.mark.asyncio
    async def test_two_unrelated_errors_are_not_a_start_failure_streak(self, _patched):
        # A connection-lost row followed by a start timeout is two different
        # failures; the guidance is specific to the SAME start failing twice.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        slot.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
        _resumed(slot)
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()

    @pytest.mark.asyncio
    async def test_a_typed_agent_switch_keeps_the_new_agents_first_resume(self, _patched):
        # Agent A's start times out, the person types /agent B and resumes, and
        # B's first start times out too: that is B's first failure, so its
        # first Resume is offered, not refused as a repeat.
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        _start_failed(slot)
        _typed_switch(slot)
        _resumed(slot)
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
        assert len(slot._queue) == 1

    @pytest.mark.asyncio
    async def test_a_picker_switch_between_failures_still_refuses(self, _patched):
        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u")
        _start_failed(slot)
        _picker_switch(slot)
        _resumed(slot)
        _start_failed(slot)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 409
            body = await resp.json()
        assert body["code"] == "session_start_repeat"

    @pytest.mark.asyncio
    async def test_resume_after_a_typed_switch_resends_the_unsent_prompt(self, _patched):
        # The prompt failed before dispatch, so the agent never got it; the
        # typed switch line after the error must not hide it from Resume.
        slot = _ChatSlot("s")
        slot.append("user", "Leave the watchers on", "msg msg-u")
        meta = {"code": "memory_unavailable"}
        error = slot.append("error", "memory_unavailable: nothing sent", "msg msg-err", meta=meta)
        slot._unsent_resends = (error, "Leave the watchers on", {"files": ["/w/a.png"]})
        _typed_switch(slot)
        async with TestClient(TestServer(_make_app(_mock_state(slot)))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
        (entry,) = list(slot._queue)
        assert entry["content"] == "Leave the watchers on"
        assert entry["meta"]["files"] == ["/w/a.png"]


@pytest.mark.asyncio
async def test_a_failing_audit_write_does_not_strand_the_queued_continue():
    # The recovery entry is committed to the queue before the SEL audit line is
    # written. If a raising audit write aborted the request there, the entry would
    # sit undispatched and every later press would be refused with
    # slot_queue_pending, so the session could never be resumed again.
    slot = _ChatSlot("s")
    slot.append("user", "hi", "msg msg-u")
    slot.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
    state = _mock_state(slot)
    mock_sel = MagicMock()
    mock_sel.log_tool_invocation = MagicMock(side_effect=OSError("sel disk full"))
    started = AsyncMock(return_value=True)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=mock_sel),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", started),
    ):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200, await resp.text()
    mock_sel.log_tool_invocation.assert_called_once()
    started.assert_awaited_once()


class TestContinueOfACardTurn:
    """Resume and Continue re-run "the user's most recent request". When that request is a
    Dashboard card's, the continuation is a card turn: the queued entry carries the mark
    the drain reads, and it has no person's authority over session directives."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("card_row", [True, False])
    async def test_the_queued_continuation_carries_the_cards_mark(self, _patched, card_row):
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        slot = _ChatSlot("s")
        meta = {CARD_ORIGIN_META_KEY: True} if card_row else None
        slot.append("user", "[Dashboard card] go", "msg msg-u", meta=meta)
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        (entry,) = list(slot._queue)
        assert (entry.get("meta") or {}).get(CARD_ORIGIN_META_KEY) is (True if card_row else None)


_OUTSIDE = {"outsideText": True}


class TestContinueKeepsWhoseRequestItIs:
    """A Continue adds no words, so its turn takes the chat's Trust or YOLO only when the
    request it continues did, and never when another person or an app presses it."""

    @staticmethod
    def _entry_takes_no_mode(slot) -> bool:
        (entry,) = list(slot._queue)
        return opener_is_outside(SimpleNamespace(_queued_entries=(entry,)))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("claims", "row_meta", "owner", "outside"),
        [
            ({"app": "", "user": "local-app"}, None, True, False),
            ({"app": "", "user": "local-app"}, _OUTSIDE, False, True),
            ({"app": "", "user": "telegram:4242"}, None, False, True),
            ({"internal_auth": True}, None, False, False),
            ({"internal_auth": True}, _OUTSIDE, False, True),
        ],
        ids=["owner", "owner_of_theirs", "another_person", "the_cli", "the_cli_of_theirs"],
    )
    async def test_the_route(self, _patched, claims, row_meta, owner, outside):
        @web.middleware
        async def _claims(request, handler):
            for key, value in claims.items():
                request[key] = value
            return await handler(request)

        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u", meta=row_meta)
        state = _mock_state(slot)
        state.owner_id = ""
        app = _make_app(state)
        app.middlewares.append(_claims)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/s/continue")
            assert resp.status == 200
        assert self._entry_takes_no_mode(slot) is outside
        assert slot._queue[0].get("_directive_owner_origin", False) is owner

    @pytest.mark.asyncio
    @pytest.mark.parametrize("row_meta", [None, _OUTSIDE], ids=["the_crews", "another_persons"])
    async def test_a_continue_no_person_pressed(self, _patched, row_meta):
        """A usage limit that reset, or Resume all (``directive_owner_origin`` unset)."""
        from kiro_crew.dashboard.chat_handlers import continue_slot_turn

        slot = _ChatSlot("s")
        slot.append("user", "do the thing", "msg msg-u", meta=row_meta)
        await continue_slot_turn(_mock_state(slot), slot, directive_user_origin=True)
        assert self._entry_takes_no_mode(slot) is (row_meta is not None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marked", [True, False])
    async def test_a_request_the_window_no_longer_holds(self, _patched, monkeypatch, marked):
        from kiro_crew.dashboard import card_send, prompt_above
        from kiro_crew.dashboard.chat_handlers import continue_slot_turn

        row = {"role": "user", "content": "do it", "meta": _OUTSIDE if marked else {}}
        monkeypatch.setattr(card_send, "older_request_is_card", lambda *_a: False)
        monkeypatch.setattr(
            prompt_above, "newest_durable_prompt_before", lambda *_a, **_k: (0, row)
        )
        slot = _ChatSlot("s")
        slot.append("assistant", "working on it", "msg msg-a")
        slot._disk_older_count = slot._disk_older_durable_count = 3
        state = _mock_state(slot)
        state.conversation_log = object()
        await continue_slot_turn(state, slot, directive_user_origin=True)
        assert self._entry_takes_no_mode(slot) is marked

    @pytest.mark.asyncio
    @pytest.mark.parametrize("remembered", [True, False], ids=["remembered", "restarted"])
    async def test_a_request_a_teammates_words_reached(self, _patched, remembered):
        """The Continue names whose words the request ran (``turn_sender.of_rows``); with
        nobody named here (a restart) it takes no chat mode and no owner rights."""
        from kiro_crew.dashboard.chat_handlers import continue_slot_turn
        from kiro_crew.shared_crew import turn_sender

        who = ("ssm:a11ce0000001",)
        slot = _ChatSlot("s")
        row = slot.append("user", "do the thing", "msg msg-u")
        turn_sender.note_row(slot, row, who)
        if not remembered:
            slot._row_senders.clear()
        await continue_slot_turn(
            _mock_state(slot), slot, directive_user_origin=True, directive_owner_origin=True
        )
        (entry,) = list(slot._queue)
        assert self._entry_takes_no_mode(slot) is (not remembered)
        # Nobody named here: it rests on words no one can name, never admitted.
        assert entry.get("_directive_teammate_origin", ()) == (
            who if remembered else turn_sender.UNNAMED
        )
        assert entry.get("_directive_owner_origin", False) is remembered

    @pytest.mark.asyncio
    async def test_a_request_out_of_the_window_with_its_steer_still_in_it(
        self, _patched, monkeypatch
    ):
        """The saved request is read back past the steer that stayed in the window."""
        from kiro_crew.dashboard import card_send, prompt_above
        from kiro_crew.dashboard.chat_handlers import continue_slot_turn
        from kiro_crew.shared_crew import turn_sender

        request = {
            "role": "user",
            "content": "do it",
            "meta": {"mid": "m-req", turn_sender.TEAMMATE_WORDS_META_KEY: True},
        }
        steer = {"role": "user", "content": "also this", "meta": {"steer": True, "mid": "m-s"}}
        found = {3: (2, steer), 2: (0, request)}
        monkeypatch.setattr(card_send, "older_request_is_card", lambda *_a: False)
        monkeypatch.setattr(
            prompt_above,
            "newest_durable_prompt_before",
            lambda _log, _key, before, **_k: found.get(before),
        )
        slot = _ChatSlot("s")
        slot.append("user", "and more", "msg msg-u", meta={"steer": True})
        slot.append("assistant", "working on it", "msg msg-a")
        slot._disk_older_count = slot._disk_older_durable_count = 3
        state = _mock_state(slot)
        state.conversation_log = object()
        await continue_slot_turn(
            state, slot, directive_user_origin=True, directive_owner_origin=True
        )
        assert self._entry_takes_no_mode(slot) is True, "nobody here names the request's"

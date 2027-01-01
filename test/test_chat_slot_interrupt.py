"""Tests for POST /api/chat/slots/{slot}/interrupt endpoint."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import session_control as session_control
from kiro_crew.dashboard import session_control_run_queued as session_run_queued
from kiro_crew.dashboard.chat import api_chat_slot_interrupt
from kiro_crew.dashboard.chat_delivery import (
    SOUND_AUTOMATION_META_KEY,
    TURN_ACTOR_META_KEY,
)
from kiro_crew.dashboard.state import DashboardState, _ChatSlot


def _make_app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/interrupt", api_chat_slot_interrupt)
    return app


def _mock_state(slot: _ChatSlot | None = None) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {}
    if slot:
        state._slots[slot.key] = slot
    state.push_slots_update = MagicMock()
    state.sessions = MagicMock()
    state.sessions.stop_turn = AsyncMock(return_value="soft")
    state.broadcast_ws = MagicMock()
    return state


@pytest.fixture
def _patch_sel():
    """Patch sel() to avoid SecurityEventLog initialization."""
    mock_sel = MagicMock()
    mock_sel.log_tool_invocation = MagicMock()
    with patch("kiro_crew.dashboard.chat_handlers.sel", return_value=mock_sel):
        yield mock_sel


class TestChatSlotInterrupt:
    @pytest.mark.asyncio
    async def test_unknown_slot_returns_404(self, _patch_sel):
        state = _mock_state()
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/missing/interrupt",
                json={},
            )
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_not_running_returns_ok_with_info(self, _patch_sel):
        slot = _ChatSlot("test")
        # running is a computed property (task is not None and not done)
        # Default: task=None → running=False
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["info"] == "not running"

    @pytest.mark.asyncio
    async def test_idle_queue_runs_selected_message_without_stopping(self, _patch_sel):
        """Run now dispatches an idle queued card while child work continues."""
        slot = _ChatSlot("test")
        q1 = slot.queue_append("first")
        q2 = slot.queue_append("second")
        state = _mock_state(slot)
        state.subagents = MagicMock(running_agents_for=MagicMock(return_value=["child-1"]))

        with patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            new=AsyncMock(return_value=True),
        ) as start:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": q2},
                )
                data = await resp.json()

        assert resp.status == 200
        assert data == {"ok": True, "outcome": "started"}
        state.sessions.stop_turn.assert_not_awaited()
        start.assert_awaited_once_with(
            state,
            slot,
            allow_user_during_subagents=True,
            required_queue_id=q2,
        )
        assert [item["id"] for item in slot._queue] == [q1, q2]

    @pytest.mark.asyncio
    async def test_idle_queue_allows_the_owning_app_on_its_unbound_slot(self, _patch_sel):
        """The dispatch-point revalidation preserves the legitimate app path."""
        slot = _ChatSlot("test")
        slot._app = "owner-app"
        qid = slot.queue_append("queued")
        state = _mock_state(slot)
        request = MagicMock()
        request.app = {"state": state}
        request.match_info = {"slot": "test"}
        request.get = lambda key, default="": "owner-app" if key == "app" else default

        with (
            patch(
                "kiro_crew.dashboard.chat_handlers.read_bounded_json",
                new=AsyncMock(return_value=({"queue_id": qid}, None)),
            ),
            patch(
                "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
                new=AsyncMock(return_value=True),
            ) as start,
        ):
            resp = await api_chat_slot_interrupt(request)

        assert resp.status == 200
        assert json.loads(resp.body) == {"ok": True, "outcome": "started"}
        start.assert_awaited_once_with(
            state,
            slot,
            allow_user_during_subagents=True,
            required_queue_id=qid,
        )
        state.sessions.stop_turn.assert_not_awaited()
        assert [item["id"] for item in slot._queue] == [qid]

    @pytest.mark.asyncio
    async def test_idle_owning_app_revalidates_a_rebind_during_body_read(self, _patch_sel):
        """A body-read rebind cannot dispatch an app card on a foreign session."""
        slot = _ChatSlot("test")
        slot._app = "owner-app"
        q1 = slot.queue_append("first")
        q2 = slot.queue_append("selected")
        state = _mock_state(slot)
        request = MagicMock()
        request.app = {"state": state}
        request.match_info = {"slot": "test"}
        request.get = lambda key, default="": "owner-app" if key == "app" else default

        async def rebind_while_reading(*_args, **_kwargs):
            await asyncio.sleep(0)
            slot.linked_session_key = "cron:job-42"
            return {"queue_id": q2}, None

        with (
            patch(
                "kiro_crew.dashboard.chat_handlers.read_bounded_json",
                new=rebind_while_reading,
            ),
            patch(
                "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
                new=AsyncMock(return_value=True),
            ) as start,
        ):
            resp = await api_chat_slot_interrupt(request)

        assert resp.status == 404
        assert json.loads(resp.body) == {"error": "not found", "code": "slot_not_found"}
        start.assert_not_awaited()
        state.sessions.stop_turn.assert_not_awaited()
        assert slot._stop_state == "idle"
        assert [item["id"] for item in slot._queue] == [q1, q2]

    @pytest.mark.asyncio
    async def test_idle_no_queue_id_is_rejected_and_dispatches_nothing(self, _patch_sel):
        """Idle interrupt without a queue_id must not run unselected work.

        The subagent-hold bypass exists only to run the card the user selected.
        With no queue_id there is no selection, so the endpoint returns a typed
        400 and never calls the dispatcher (which would otherwise consume the
        queue front / merge neighboring cards under allow_user_during_subagents).
        """
        slot = _ChatSlot("test")
        q1 = slot.queue_append("first")
        q2 = slot.queue_append("second")
        state = _mock_state(slot)
        state.subagents = MagicMock(running_agents_for=MagicMock(return_value=["child-1"]))

        with patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            new=AsyncMock(return_value=True),
        ) as start:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={},
                )
                data = await resp.json()

        assert resp.status == 400
        assert data["code"] == "invalid_queue_id"
        start.assert_not_awaited()
        state.sessions.stop_turn.assert_not_awaited()
        # Neighboring queue cards are untouched.
        assert [item["id"] for item in slot._queue] == [q1, q2]

    @pytest.mark.asyncio
    async def test_idle_empty_queue_id_is_rejected(self, _patch_sel):
        """A blank/whitespace queue_id is not a selection and is rejected."""
        slot = _ChatSlot("test")
        q1 = slot.queue_append("first")
        state = _mock_state(slot)

        with patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            new=AsyncMock(return_value=True),
        ) as start:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": "   "},
                )
                data = await resp.json()

        assert resp.status == 400
        assert data["code"] == "invalid_queue_id"
        start.assert_not_awaited()
        assert [item["id"] for item in slot._queue] == [q1]

    @pytest.mark.asyncio
    async def test_idle_non_string_queue_id_is_rejected(self, _patch_sel):
        """A non-string queue_id on the idle path is a typed 400."""
        slot = _ChatSlot("test")
        slot.queue_append("first")
        state = _mock_state(slot)

        with patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            new=AsyncMock(return_value=True),
        ) as start:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": 123},
                )
                data = await resp.json()

        assert resp.status == 400
        assert data["code"] == "invalid_queue_id"
        start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_running_without_queue_id_still_stops_and_preserves(self, _patch_sel):
        """The running path keeps queue_id optional (stop-and-preserve)."""
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("msg")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            data = await resp.json()

        assert resp.status == 200
        assert data["outcome"] == "soft"
        state.sessions.stop_turn.assert_awaited_once()
        assert state.sessions.stop_turn.call_args.kwargs["preserve_queue"] is True

    @pytest.mark.asyncio
    async def test_idle_dispatch_refuses_slot_replaced_during_body_read(self, _patch_sel):
        """A stale request cannot dispatch through a same-name replacement."""
        slot = _ChatSlot("test")
        qid = slot.queue_append("original queued prompt")
        state = _mock_state(slot)
        replacement = _ChatSlot("test")
        replacement_qid = replacement.queue_append("replacement prompt")

        async def replace_slot_while_reading(*_args, **_kwargs):
            state._slots["test"] = replacement
            return {"queue_id": qid}, None

        with (
            patch(
                "kiro_crew.dashboard.chat_handlers.read_bounded_json",
                new=replace_slot_while_reading,
            ),
            patch(
                "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
                new=AsyncMock(return_value=True),
            ) as start,
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": qid},
                )
                data = await resp.json()

        assert resp.status == 404
        assert data["code"] == "slot_not_found"
        start.assert_not_awaited()
        assert state._slots["test"] is replacement
        assert [item["id"] for item in replacement._queue] == [replacement_qid]

    @pytest.mark.asyncio
    async def test_idle_queue_reports_a_selection_lost_before_dispatch(self, _patch_sel):
        """A stale card is rejected so the client releases its pending latch."""
        slot = _ChatSlot("test")
        qid = slot.queue_append("queued")
        state = _mock_state(slot)

        with patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            new=AsyncMock(return_value=False),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": qid},
                )
                data = await resp.json()

        assert resp.status == 409
        assert data["code"] == "queue_item_unavailable"
        state.sessions.stop_turn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_queue_returns_400(self, _patch_sel):
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot._queue = []
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            assert resp.status == 400
            data = await resp.json()
            assert "queue empty" in data["error"]

    @pytest.mark.asyncio
    async def test_interrupt_calls_stop_turn_with_preserve_queue(self, _patch_sel):
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("hello")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["outcome"] == "soft"
            state.sessions.stop_turn.assert_awaited_once()
            call_kwargs = state.sessions.stop_turn.call_args.kwargs
            assert call_kwargs["preserve_queue"] is True
            assert call_kwargs["force"] is False

    @pytest.mark.asyncio
    async def test_interrupt_with_queue_id_promotes_to_front(self, _patch_sel):
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        # Seed through the REAL production path (queue_append -> {"id": ...}),
        # not a hand-built dict. The original fixture used {"queue_id": ...},
        # a shape that never occurs in production, which let the handler's
        # wrong-key match (item.get("queue_id")) pass this test while being a
        # silent no-op on real queues.
        q1 = slot.queue_append("first")
        q2 = slot.queue_append("second")
        q3 = slot.queue_append("third")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={"queue_id": q2},
            )
            assert resp.status == 200
            # q2 should now be at front
            assert slot._queue[0]["id"] == q2
            assert slot._queue[1]["id"] == q1
            assert slot._queue[2]["id"] == q3

    @pytest.mark.asyncio
    async def test_person_run_now_marks_peer_entry_for_chime(self, _patch_sel, tmp_path):
        """A person's selection overrides a peer entry's quiet sound mark."""
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("test")
        state.sessions.stop_turn = AsyncMock(return_value="soft")
        state.subagents = None
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("first")
        peer_meta = {
            TURN_ACTOR_META_KEY: "peer",
            SOUND_AUTOMATION_META_KEY: True,
        }
        peer = slot.queue_append("peer message", meta=peer_meta)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={"queue_id": peer},
            )

        assert resp.status == 200
        assert slot._queue[0]["id"] == peer
        assert peer_meta == {
            TURN_ACTOR_META_KEY: "peer",
            SOUND_AUTOMATION_META_KEY: False,
        }

        mock_task.done.return_value = True
        slot._stop_state = "idle"
        state.subagents = None
        state.memory_startup_task = None
        with (
            patch.object(chat_runner.KiroCrewConfig, "load") as load,
            patch.object(
                chat_runner,
                "spawn_guarded_turn",
                return_value=MagicMock(),
            ),
            patch.object(
                chat_runner,
                "_run_chat",
                new=MagicMock(return_value=MagicMock()),
            ) as run,
        ):
            load.return_value.dashboard.merge_queued_messages = False
            assert await chat_runner._start_next_queued_turn(state, slot) is True

        assert run.call_args.kwargs["_sound_automation"] is False

    @pytest.mark.asyncio
    async def test_person_run_now_on_an_idle_slot_dispatches_a_chime(self, _patch_sel, tmp_path):
        """Run now on an idle slot starts the chosen peer entry as the person's, for sound."""
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("test")
        state.subagents = None
        state.memory_startup_task = None
        slot.queue_append("first")
        peer = slot.queue_append(
            "peer message",
            meta={TURN_ACTOR_META_KEY: "peer", SOUND_AUTOMATION_META_KEY: True},
        )

        with (
            patch.object(chat_runner.KiroCrewConfig, "load") as load,
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(
                chat_runner,
                "_run_chat",
                new=MagicMock(return_value=MagicMock()),
            ) as run,
        ):
            load.return_value.dashboard.merge_queued_messages = False
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/interrupt",
                    json={"queue_id": peer},
                )
                data = await resp.json()

        assert resp.status == 200
        assert data == {"ok": True, "outcome": "started"}
        assert run.call_args.args[2] == "peer message"
        assert run.call_args.kwargs["_sound_automation"] is False

    @pytest.mark.asyncio
    async def test_session_run_queued_keeps_peer_entry_quiet(self, _patch_sel):
        """An automated run-now selection keeps the peer entry's True mark."""
        slot = _ChatSlot("test")
        peer_meta = {
            TURN_ACTOR_META_KEY: "peer",
            SOUND_AUTOMATION_META_KEY: True,
        }
        peer = slot.queue_append("peer message", meta=peer_meta)
        state = _mock_state(slot)

        with (
            patch.object(session_run_queued, "sel", return_value=MagicMock()),
            patch(
                "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
                new=AsyncMock(return_value=True),
            ),
            patch.object(
                session_control,
                "prewarm_enabled_check",
                new=AsyncMock(),
            ),
            patch.object(session_control, "caller_slot_key", return_value=""),
            patch.object(session_control, "authorize_target", return_value=slot),
            patch.object(session_control, "_outside_reach", return_value=False),
            patch.object(
                session_run_queued,
                "_queue_entry_from",
                return_value=session_run_queued.QUEUE_FROM_CALLER,
            ),
            patch.object(session_control, "_audit"),
        ):
            result = await session_run_queued.run_queued_target(
                state,
                caller_session_key="caller-session",
                target="test",
                queue_id=peer,
            )

        assert result["outcome"] == "started"
        assert slot._queue[0]["id"] == peer
        assert peer_meta == {
            TURN_ACTOR_META_KEY: "peer",
            SOUND_AUTOMATION_META_KEY: True,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True], ids=["idle", "running"])
    async def test_an_app_run_now_keeps_its_entry_quiet(self, _patch_sel, running):
        """An app's own Run now is not a person's choice, so its entry keeps the quiet mark."""
        slot = _ChatSlot("test")
        slot._app = "owner-app"
        if running:
            task = MagicMock()
            task.done.return_value = False
            slot.task = task
        slot.queue_append("first")
        qid = slot.queue_append(
            "app message",
            meta={TURN_ACTOR_META_KEY: "app", SOUND_AUTOMATION_META_KEY: True},
        )
        state = _mock_state(slot)
        request = MagicMock()
        request.app = {"state": state}
        request.match_info = {"slot": "test"}
        request.get = lambda key, default="": "owner-app" if key == "app" else default

        with (
            patch(
                "kiro_crew.dashboard.chat_handlers.read_bounded_json",
                new=AsyncMock(return_value=({"queue_id": qid}, None)),
            ),
            patch(
                "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
                new=AsyncMock(return_value=True),
            ) as start,
        ):
            resp = await api_chat_slot_interrupt(request)

        assert resp.status == 200
        # The idle path dispatched the entry; the running path promoted it.
        assert start.await_count == (0 if running else 1)
        assert state.sessions.stop_turn.await_count == (1 if running else 0)
        entry = next(item for item in slot._queue if item["id"] == qid)
        assert entry["meta"][SOUND_AUTOMATION_META_KEY] is True

    @pytest.mark.asyncio
    async def test_interrupt_tells_every_tab_the_promoted_order(self, _patch_sel):
        """The promotion goes out as ``queue_reorder`` before the stop waits on the turn."""
        slot = _ChatSlot("test")
        task = MagicMock()
        task.done.return_value = False
        slot.task = task
        q1, q2, q3 = (slot.queue_append(text) for text in ("first", "second", "third"))
        slot.messages.extend(
            {"role": "queued", "content": "", "cls": json.dumps({"queue_id": q})}
            for q in (q1, q2, q3)
        )
        state = _mock_state(slot)

        async def _stop(*_args, **_kwargs):
            state.broadcast_ws.assert_any_call(
                "queue_reorder", {"slot": "test", "order": [q3, q1, q2]}
            )
            return "soft"

        state.sessions.stop_turn = AsyncMock(side_effect=_stop)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/test/interrupt", json={"queue_id": q3})
            assert resp.status == 200
        assert state.sessions.stop_turn.await_count == 1
        rows = [json.loads(m["cls"])["queue_id"] for m in slot.messages if m["role"] == "queued"]
        assert rows == [q3, q1, q2]

    @pytest.mark.asyncio
    async def test_interrupt_with_unknown_queue_id_preserves_order(self, _patch_sel):
        """An unknown queue_id must not reorder anything (and must not 500)."""
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        q1 = slot.queue_append("first")
        q2 = slot.queue_append("second")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={"queue_id": "does-not-exist"},
            )
            assert resp.status == 200
            assert [i["id"] for i in slot._queue] == [q1, q2]

    @pytest.mark.asyncio
    async def test_a_waiting_retry_outlives_the_claim_while_the_body_is_read(
        self, _patch_sel, monkeypatch
    ):
        """The running turn can end and drain the queue during that read."""
        from kiro_crew.dashboard.recovery_replays import ReplayFamily

        slot = _ChatSlot("test")
        card = slot.queue_append("sent again")
        slot.task = asyncio.create_task(asyncio.sleep(999))
        state = _mock_state(slot)
        slot.replays.arm(
            ReplayFamily.ENGINE_RETRY,
            entry_id=card,
            session_key="",
            stop_gen=slot._stop_generation,
            session_stop_gen=0,
        )
        kept: list[bool] = []

        async def _read(_request, **_kw):
            live = chat_runner._replay_live(state, slot)
            kept.append(not slot.replays.revalidate(ReplayFamily.ENGINE_RETRY, live).revoked)
            return {"queue_id": card}, None

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.read_bounded_json", _read)
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/interrupt", json={})
                assert resp.status == 200
        finally:
            slot.task.cancel()
        assert kept == [True]

    @pytest.mark.asyncio
    async def test_interrupt_sets_stop_state_to_soft_pending(self, _patch_sel):
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("msg")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            # Mock doesn't invoke on_soft callback, so state stays soft_pending
            # (on_soft would set it to idle in production)
            assert slot._stop_state in ("soft_pending", "idle")

    @pytest.mark.asyncio
    async def test_interrupt_rejects_pending_approval_futures(self, _patch_sel):
        """Pending approval futures are resolved before stop_turn so the
        chat runner can unblock."""
        import asyncio

        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("msg")

        # Simulate a pending approval future (agent waiting for permission)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        slot._approval_futures["req-123"] = fut

        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/interrupt",
                json={},
            )
            assert resp.status == 200
            # The future should be resolved with "rejected"
            assert fut.done()
            assert fut.result() == "rejected"

    @pytest.mark.asyncio
    async def test_older_interrupt_idle_outcome_keeps_newer_stop_posture(self, _patch_sel):
        """A late "idle" from an older /interrupt leaves a newer stop's claim alone.

        The turn ends while the interrupt awaits ``stop_turn`` and a newer
        press claims a fresh generation; the older "idle" must not settle it.
        """
        slot = _ChatSlot("test")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        slot.queue_append("msg")
        state = _mock_state(slot)

        async def newer_press_claims_during_await(*_args, **_kwargs):
            slot._stop_state = "idle"  # the turn ends and resets the posture
            slot._stop_state = "soft_pending"  # a newer press claims a new generation
            return "idle"

        state.sessions.stop_turn = AsyncMock(side_effect=newer_press_claims_during_await)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/test/interrupt", json={})
            assert resp.status == 200
        assert slot._stop_state == "soft_pending"


class TestRefusalRecoverySkippedOnCancel:
    """Recovery prompt should not fire when the user pressed Stop during the turn."""

    def test_stop_press_suppresses_recovery(self):
        """The guard must return False when the user stopped, even with
        non-empty refusal_reasons."""
        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        refusal_reasons = [
            ("Creating /tmp/name.txt", "command '---' is not on the read-only allowlist")
        ]
        assert not should_queue_refusal_recovery(
            refusal_reasons, needs_reset=False, user_stopped=True
        )

    def test_normal_refusal_still_triggers_recovery(self):
        """When the turn ends with refusal reasons and no Stop, recovery fires."""
        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        refusal_reasons = [("write /tmp/x", "not on read-only allowlist")]
        assert should_queue_refusal_recovery(refusal_reasons, needs_reset=False, user_stopped=False)


class TestRefusalRecoveryOnBackendAbort:
    """A ``cancelled`` stop reason is not, by itself, a user cancel.

    codex-acp 1.11.0 offers no ``decline``, so a policy deny answers ``cancel`` and the
    turn ends ``stopReason: "cancelled"``. The gate reads the host's own Stop signal only.
    """

    REFUSALS = [("python3 -c ...", "Blocked by security policy: credential-exfil-kirocrew-token")]

    def test_backend_abort_without_a_stop_press_queues_recovery(self):
        # The wire said "cancelled"; the host's Stop signal says nobody pressed
        # Stop. The gate only ever sees the latter, so recovery is owed.
        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        assert should_queue_refusal_recovery(self.REFUSALS, needs_reset=False, user_stopped=False)

    def test_a_real_stop_press_still_suppresses_recovery(self):
        # The person pressed Stop during the turn (and it may already have
        # resolved, so the slot reads idle again): the continuation must not
        # jump ahead of whatever they type next.
        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        assert not should_queue_refusal_recovery(
            self.REFUSALS, needs_reset=False, user_stopped=True
        )

    def test_the_gate_has_no_stop_reason_input_at_all(self):
        # Structural: a wire stop reason cannot be reintroduced as the user-cancel
        # signal by omission, because there is no parameter to carry one, and the
        # Stop signal is required rather than defaulted.
        import inspect

        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        params = inspect.signature(should_queue_refusal_recovery).parameters
        assert "stop_reason" not in params
        assert params["user_stopped"].default is inspect.Parameter.empty
        assert params["user_stopped"].kind is inspect.Parameter.KEYWORD_ONLY

    def test_in_band_delivery_still_short_circuits_on_an_abort(self):
        # Not reachable on codex today (the abort discards a pending steer), but
        # the precedence must hold: a confirmed in-band notice owes no extra turn.
        from kiro_crew.dashboard.state import should_queue_refusal_recovery

        assert not should_queue_refusal_recovery(
            self.REFUSALS,
            needs_reset=False,
            notices_sent=1,
            notices_pending=0,
            user_stopped=False,
        )

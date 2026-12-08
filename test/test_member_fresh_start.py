"""Fresh start on a crewmate's pinned DM: one press, a clean context, same slot.

``POST /api/members/{slug}/fresh-start`` stops the turn (``stop_slot_turn``; a second
press hard-kills) and clears through the typed ``/clear`` path. The slot key never
changes, because monitor loops, the work ledger and the crew log are bound to it.
"""

from __future__ import annotations

import logging
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from crew_pause_store import isolate_pause_store

import kiro_crew.dashboard.chat_handlers as ch
from kiro_crew import crew_pause, members
from kiro_crew.dashboard import deferred_steer
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import members as m
from kiro_crew.dashboard.responsive_chat import QUEUED_ROW_META_KEY
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RESTORED_SEND_CHOSEN_KEY
from kiro_crew.eventlog import types as eventlog_types
from kiro_crew.eventlog.service import get_service, set_service
from kiro_crew.members import DM_SLOT_MODE, member_slot_key, write_dm_binding

SLUG = "code-reviewer"
MEMBER = "code-reviewer"


@pytest.fixture(autouse=True)
def _fresh_eventlog(tmp_path, _floor_monkeypatch):
    """Re-root the member event log at tmp_path; ``get_service()`` is a singleton.

    Uses ``_floor_monkeypatch`` so a test calling ``monkeypatch.undo()`` cannot lift
    this autouse re-root early.
    """
    _floor_monkeypatch.setattr(members, "data_home", lambda: tmp_path)
    set_service(None)
    yield
    set_service(None)


def _app(state) -> web.Application:
    @web.middleware
    async def _auth(request: web.Request, handler):
        request["app"] = request.headers.get("X-Test-App", "")
        request["user"] = request.headers.get("X-Test-User", "local-app")
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = state
    app.router.add_post("/api/members/{slug}/fresh-start", m.api_member_fresh_start)
    return app


def _bound_slot(state, *, running: bool = False):
    key = member_slot_key(SLUG)
    write_dm_binding(SLUG, member=MEMBER, slot_key=key)
    slot = state.get_or_create_slot(key, agent=MEMBER, mode=DM_SLOT_MODE)
    if running:
        slot.task = MagicMock(done=MagicMock(return_value=False))
    return slot


class _Stops:
    """Stand-in for ``stop_slot_turn`` that records each call.

    ``settle_after`` is the call number that ends the turn: 1 for a turn the
    cooperative cancel stops, 2 for one only the escalation stops, 0 for one
    nothing stops.
    """

    def __init__(self, order: list[str], settle_after: int) -> None:
        self.order = order
        self.settle_after = settle_after
        self.calls = 0

    async def __call__(self, state, slot, **kwargs):
        self.calls += 1
        self.order.append(f"stop{self.calls}")
        if self.settle_after and self.calls >= self.settle_after:
            slot.task = None
        return {"ok": True}


@pytest.fixture
def fast_waits():
    with patch.object(m, "_FRESH_START_STOP_WAIT_SECS", 0.05):
        yield


async def _press(state, **headers):
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(f"/api/members/{SLUG}/fresh-start", headers=headers)
        return resp.status, await resp.json()


def _record_discard(state, order: list[str]) -> None:
    async def _discard(*_a, **_kw):
        order.append("discard")
        return True

    state.sessions.discard_conversation = AsyncMock(side_effect=_discard)


class TestOrder:
    @pytest.mark.asyncio
    async def test_idle_thread_resets_without_a_stop(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        order: list[str] = []
        _record_discard(state, order)
        stops = _Stops(order, settle_after=1)
        with patch.object(ch, "stop_slot_turn", stops):
            status, body = await _press(state)
        assert status == 200
        assert order == ["discard"]
        state.sessions.discard_conversation.assert_awaited_once_with(
            effective_session_key(slot), replay=False, skip_if_busy=True, refuse_if=ANY
        )
        assert body["slot"] == slot.key
        assert body["reset_at"]
        assert body["outcome"] == "cleared"
        # The typed /clear path's own line, so the transcript records the reset.
        assert "Conversation cleared" in slot.messages[-1]["content"]

    @pytest.mark.asyncio
    async def test_a_discard_the_session_refuses_stays_queued(self, tmp_path, fast_waits):
        """As with /clear: the discard lands at the next turn boundary."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        state.sessions.discard_conversation = AsyncMock(return_value=False)
        status, body = await _press(state)
        assert status == 200
        assert body["outcome"] == "queued"
        assert slot._pending_discard_conversation_key

    @pytest.mark.asyncio
    async def test_running_turn_is_stopped_before_the_reset(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, _ = await _press(state)
        assert status == 200
        assert order == ["stop1", "discard"]

    @pytest.mark.asyncio
    async def test_stuck_turn_takes_the_escalation_then_resets(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=2)):
            status, _ = await _press(state)
        assert status == 200
        assert order == ["stop1", "stop2", "discard"]

    @pytest.mark.asyncio
    async def test_a_turn_nothing_stops_is_refused_and_nothing_is_discarded(
        self, tmp_path, fast_waits
    ):
        state = _make_state(tmp_path)
        _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=0)):
            status, body = await _press(state)
        assert status == 409
        assert body["code"] == "turn_in_flight"
        assert order == ["stop1", "stop2"]

    @pytest.mark.asyncio
    async def test_queued_messages_refuse_before_anything_is_stopped(self, tmp_path, fast_waits):
        """A soft stop keeps the queue, which would then run on the old context."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state, running=True)
        slot._queue.append({"content": "next question"})
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, body = await _press(state)
        assert status == 409
        assert body["code"] == "slot_queue_pending"
        assert order == []

    @pytest.mark.asyncio
    async def test_pending_steers_refuse_before_anything_is_stopped(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        slot = _bound_slot(state, running=True)
        slot._pending_steers.append("steer this")
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, body = await _press(state)
        assert status == 409
        assert body["code"] == "slot_queue_pending"
        assert order == []

    @pytest.mark.asyncio
    async def test_a_message_queued_during_the_stop_refuses_before_the_reset(
        self, tmp_path, fast_waits
    ):
        state = _make_state(tmp_path)
        _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        stops = _Stops(order, settle_after=1)

        async def _stop_then_queue(st, sl, **kwargs):
            result = await stops(st, sl, **kwargs)
            sl._queue.append({"content": "typed while stopping"})
            return result

        with patch.object(ch, "stop_slot_turn", _stop_then_queue):
            status, body = await _press(state)
        assert status == 409
        assert body["code"] == "slot_queue_pending"
        assert order == ["stop1"]

    @pytest.mark.asyncio
    async def test_the_slot_key_survives(self, tmp_path, fast_waits):
        """No new session: the same slot object stays bound under the same key."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        before = dict(state._slots)
        status, _ = await _press(state)
        assert status == 200
        assert state._slots == before
        assert state._slots[member_slot_key(SLUG)] is slot

    @pytest.mark.asyncio
    async def test_a_paused_bots_own_stopped_turn_goes_with_the_clear(
        self, tmp_path, monkeypatch, fast_waits
    ):
        """Resume continues what ``stopped`` names: the Bot's own turn belonged to
        the dropped conversation, so it leaves; the Bot stays paused for its worker."""
        isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        crew_pause.pause(slot.key, ["worker-1"], [slot.key, "worker-1"])
        _record_discard(state, [])
        status, body = await _press(state)
        assert (status, body["outcome"]) == (200, "cleared")
        assert crew_pause.record(slot.key)["stopped"] == ["worker-1"]
        assert crew_pause.root_paused(slot.key)

    @pytest.mark.asyncio
    async def test_a_paused_bots_stopped_turn_stays_owed_while_nothing_is_cleared(
        self, tmp_path, monkeypatch, fast_waits
    ):
        """The drop is saved before the clear: a pause file that refuses it clears
        nothing, and a clear that stays queued puts the Bot's own turn back."""
        isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        crew_pause.pause(slot.key, ["worker-1"], [slot.key, "worker-1"])
        owed = sorted([slot.key, "worker-1"])
        order: list[str] = []
        _record_discard(state, order)

        def _fail(*_a, **_k):
            raise OSError("disk full")

        with monkeypatch.context() as mp:
            mp.setattr(crew_pause, "atomic_write", _fail)
            status, body = await _press(state)
        assert (status, body.get("code")) == (500, "pause_file_unsaved")
        assert order == []
        assert crew_pause.record(slot.key)["stopped"] == owed

        state.sessions.discard_conversation = AsyncMock(return_value=False)
        status, body = await _press(state)
        assert (status, body["outcome"]) == (200, "queued")
        assert crew_pause.record(slot.key)["stopped"] == owed


def _held_entry(slot, queue_id: str, content: str, *, written: bool) -> None:
    """A queue entry restored after a restart that nobody chose (held).

    ``written`` adds the user row its send wrote before the restart, which is
    what makes its cancel refused (``queue_item_already_sent``).
    """
    slot._queue.append({"id": queue_id, "content": content, RESTORED_QUEUE_KEY: True})
    if written:
        slot.messages.append(
            {"role": "user", "content": content, "meta": {QUEUED_ROW_META_KEY: queue_id}}
        )


class _PendingWindow:
    """A restored row's deferred window: ``read`` is the disk read, the call applies it."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def read(self, slot) -> tuple[list[dict], list]:
        return list(self._rows), []

    def __call__(self, slot, messages=None, claims=None) -> None:
        slot._messages = list(messages if messages is not None else self._rows)


class TestHeldQueue:
    """A held restored message never sends on its own, so it does not refuse a reset."""

    @pytest.mark.asyncio
    async def test_a_held_message_does_not_refuse_the_reset(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-held", "am I prepped?", written=True)
        order: list[str] = []
        _record_discard(state, order)
        status, body = await _press(state)
        assert status == 200, body
        assert body["outcome"] == "cleared"
        assert order == ["discard"]

    @pytest.mark.asyncio
    async def test_the_reset_drops_a_held_message_already_in_the_transcript(
        self, tmp_path, fast_waits
    ):
        """Its cancel is refused, so only the reset can remove it; its row stays."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-written", "am I prepped?", written=True)
        _held_entry(slot, "q-unwritten", "run diagnostics", written=False)
        state.broadcast_ws = MagicMock()
        _record_discard(state, [])
        status, _ = await _press(state)
        assert status == 200
        assert [item["id"] for item in slot._queue] == ["q-unwritten"]
        state.broadcast_ws.assert_any_call(
            "queue_cancel", {"slot": slot.key, "queue_id": "q-written"}
        )
        assert any(row.get("content") == "am I prepped?" for row in slot.messages)

    @pytest.mark.asyncio
    async def test_a_restored_row_loads_its_window_off_the_loop(self, tmp_path, fast_waits, caplog):
        """The held-entry check reads the window's rows; a pending row loads them
        on a worker thread, not inline on the event loop."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-written", "am I prepped?", written=True)
        rows = list(slot._messages)
        slot._messages = []
        slot._lazy_window = _PendingWindow(rows)
        _record_discard(state, [])
        with caplog.at_level(logging.WARNING):
            status, body = await _press(state)
        assert status == 200, body
        assert not slot.window_pending
        assert slot._queue == [], "the written entry was seen in the loaded rows"
        assert not [r for r in caplog.records if "on the event loop" in r.getMessage()]

    @pytest.mark.asyncio
    async def test_a_restored_row_with_no_queue_loads_its_window_off_the_loop(
        self, tmp_path, fast_waits, caplog
    ):
        """An idle restored thread has no queue, and the /clear reply still appends a row."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        slot._lazy_window = _PendingWindow(list(slot._messages))
        _record_discard(state, [])
        with caplog.at_level(logging.WARNING):
            status, body = await _press(state)
        assert status == 200, body
        assert body["outcome"] == "cleared"
        assert not slot.window_pending
        assert not [r for r in caplog.records if "on the event loop" in r.getMessage()]

    @pytest.mark.asyncio
    async def test_a_slot_replaced_during_the_load_is_not_reset(self, tmp_path, fast_waits):
        """The load awaits, so the binding is read again before anything acts on it."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-held", "am I prepped?", written=False)
        replacement = MagicMock()

        class _ReplacedDuringRead(_PendingWindow):
            def read(self, slot):
                state._slots[slot.key] = replacement
                return super().read(slot)

        slot._lazy_window = _ReplacedDuringRead(list(slot._messages))
        state.sessions.discard_conversation = AsyncMock(return_value=True)
        status, _ = await _press(state)
        assert status == 404
        state.sessions.discard_conversation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_queued_reset_keeps_the_held_message(self, tmp_path, fast_waits):
        """A clear that has not happened yet drops nothing."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-written", "am I prepped?", written=True)
        state.sessions.discard_conversation = AsyncMock(return_value=False)
        status, body = await _press(state)
        assert status == 200
        assert body["outcome"] == "queued"
        assert [item["id"] for item in slot._queue] == ["q-written"]

    @pytest.mark.asyncio
    async def test_a_restored_message_the_person_chose_still_refuses(self, tmp_path, fast_waits):
        """Chosen with "run this next", it will run, so it holds the reset back."""
        state = _make_state(tmp_path)
        slot = _bound_slot(state)
        _held_entry(slot, "q-chosen", "am I prepped?", written=True)
        slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
        order: list[str] = []
        _record_discard(state, order)
        status, body = await _press(state)
        assert status == 409
        assert body["code"] == "slot_queue_pending"
        assert order == []


STEER = "[sent by session worker-1] the build is green, merge it"


def _hold_a_steer(slot) -> None:
    """Hold a steer for the running turn's next tool boundary (``deferred_steer``).

    It sits in ``slot._deferred_steers`` only: not in the queue, not a pending steer.
    """

    async def _attempt(_held):
        return deferred_steer.RETRY

    async def _to_queue(_still_held, *, at_head=False):
        entry = {"id": "q-steer", "content": STEER}
        if at_head:
            slot._queue.insert(0, entry)
        else:
            slot._queue.append(entry)
        return True

    outcome = deferred_steer.hold(
        slot,
        steer_id="steer-1",
        sender="worker-1",
        attempt=_attempt,
        to_queue=_to_queue,
        text=STEER,
    )
    assert outcome == deferred_steer.HELD
    assert not slot._queue and not slot._pending_steers


class _HandOffStops(_Stops):
    """A stop whose turn then ends through the real held-steer hand-off.

    ``start_next``: the hand-off starts the next turn on the queue head, as
    ``_hand_off_queue`` does, on the conversation the press is about to drop.
    """

    def __init__(self, order: list[str], *, start_next: bool) -> None:
        super().__init__(order, settle_after=1)
        self.start_next = start_next
        self.started: list[str] = []

    async def __call__(self, state, slot, **kwargs):
        result = await super().__call__(state, slot, **kwargs)
        await deferred_steer.requeue_all(state, slot)
        if self.start_next and slot._queue:
            self.started.append(slot._queue.pop(0)["content"])
            slot.task = MagicMock(done=MagicMock(return_value=False))
            self.start_next = False
        return result


class TestHeldSteer:
    """A steer held for the next tool boundary is an unconsumed steer: the turn's
    end hands it to the queue head and the next turn starts on it."""

    @pytest.mark.asyncio
    async def test_a_held_steer_refuses_before_the_turn_is_stopped(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        _hold_a_steer(_bound_slot(state, running=True))
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _HandOffStops(order, start_next=False)):
            status, body = await _press(state)
        assert (status, body.get("code"), order) == (409, "slot_queue_pending", [])

    @pytest.mark.asyncio
    async def test_a_held_steer_never_starts_on_the_conversation_being_dropped(
        self, tmp_path, fast_waits
    ):
        state = _make_state(tmp_path)
        _hold_a_steer(_bound_slot(state, running=True))
        order: list[str] = []
        _record_discard(state, order)
        stops = _HandOffStops(order, start_next=True)
        with patch.object(ch, "stop_slot_turn", stops):
            status, body = await _press(state)
        assert stops.started == []
        assert (status, body.get("code"), order) == (409, "slot_queue_pending", [])

    @pytest.mark.asyncio
    async def test_a_steer_held_during_the_stop_refuses_before_the_reset(
        self, tmp_path, fast_waits
    ):
        state = _make_state(tmp_path)
        slot = _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        stops = _Stops(order, settle_after=0)

        async def _stop_while_a_steer_is_held(st, sl, **kwargs):
            result = await stops(st, sl, **kwargs)
            if stops.calls == 1:
                _hold_a_steer(sl)
            return result

        with patch.object(ch, "stop_slot_turn", _stop_while_a_steer_is_held):
            status, body = await _press(state)
        assert (status, body.get("code"), order) == (409, "slot_queue_pending", ["stop1"])
        assert slot._deferred_steers


class TestResetPersists:
    """A cleared Fresh start folds ``reset_at`` into the member's event log, so
    the Earlier-conversation boundary survives a reload instead of living only
    in the page's React state."""

    @pytest.mark.asyncio
    async def test_a_cleared_reset_is_folded_into_the_roster_projection(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        _bound_slot(state)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, body = await _press(state)
        assert status == 200
        assert body["outcome"] == "cleared"
        assert body["reset_persisted"] is True

        svc = get_service()
        slug = members.slug_for_name(MEMBER)
        roster = svc.snapshot(slug)["values"].get(eventlog_types.PROJ_ROSTER, {})
        assert roster.get("reset_at") == body["reset_at"]

    @pytest.mark.asyncio
    async def test_a_failed_append_is_reported_without_retrying_the_clear(
        self, tmp_path, fast_waits
    ):
        """The clear already happened (the agent process is gone, the
        transcript already carries its line); a fault appending the fold
        boundary must be REPORTED, not silently claimed as durable, and must
        not turn into a second attempt at the clear itself."""
        state = _make_state(tmp_path)
        _bound_slot(state)
        order: list[str] = []
        _record_discard(state, order)
        with patch("kiro_crew.eventlog_hooks.emit", return_value=False):
            with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
                status, body = await _press(state)
        assert status == 200
        assert (
            body["outcome"] == "cleared"
        ), "a logging fault must not undo the clear that already happened"
        assert body["reset_persisted"] is False
        assert order == ["discard"], "the clear ran exactly once"

    @pytest.mark.asyncio
    async def test_a_queued_reset_folds_nothing(self, tmp_path, fast_waits):
        """Only a reset that actually cleared the conversation is folded: a
        queued one has not happened yet, and folding it would fold the
        thread before the clear it describes actually lands."""
        state = _make_state(tmp_path)
        _bound_slot(state)
        state_sessions_discard = state.sessions.discard_conversation
        state_sessions_discard.return_value = False
        status, body = await _press(state)
        assert status == 200
        assert body["outcome"] == "queued"

        svc = get_service()
        slug = members.slug_for_name(MEMBER)
        roster = svc.snapshot(slug)["values"].get(eventlog_types.PROJ_ROSTER, {})
        assert "reset_at" not in roster

    @pytest.mark.asyncio
    async def test_get_api_members_serves_the_folded_reset_at(
        self, tmp_path, monkeypatch, fast_waits
    ):
        """The read side of the round trip: GET /api/members exposes the same
        reset_at the fresh-start route folded, which is what MembersPage reads
        back into ChatPane's foldBefore on a reload."""
        from types import SimpleNamespace

        from kiro_crew.config.loader import KiroCrewAgentConfig

        state = _make_state(tmp_path)
        _bound_slot(state)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, body = await _press(state)
        assert status == 200
        assert body["outcome"] == "cleared"

        @web.middleware
        async def _auth(request: web.Request, handler):
            request["app"] = ""
            request["user"] = "local-app"
            return await handler(request)

        app = web.Application(middlewares=[_auth])
        app["state"] = state
        app.router.add_get("/api/members", m.api_members)
        cfg = SimpleNamespace(
            agents={MEMBER: KiroCrewAgentConfig(kiro_agent=MEMBER)},
            default_agent=MEMBER,
            memory_stores={},
            degraded_sections=frozenset(),
        )
        cfg._content_digest = "fresh-start-test-digest"
        monkeypatch.setattr(m.KiroCrewConfig, "load", staticmethod(lambda: cfg))
        async with TestClient(TestServer(app)) as client:
            data = await (await client.get("/api/members")).json()
        row = next(r for r in data["members"] if r["slug"] == SLUG)
        # No second, top-level copy of the field: the client reads it off the
        # roster projection block the row already carries.
        assert "reset_at" not in row
        roster = row["projections"]["values"][eventlog_types.PROJ_ROSTER]
        assert roster["reset_at"] == body["reset_at"]


class TestWho:
    @pytest.mark.asyncio
    async def test_non_owner_dashboard_session_is_refused(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        state.owner_id = "U_OWNER"
        _bound_slot(state, running=True)
        order: list[str] = []
        _record_discard(state, order)
        with patch.object(ch, "stop_slot_turn", _Stops(order, settle_after=1)):
            status, body = await _press(state, **{"X-Test-User": "U_SOMEONE_ELSE"})
        assert status == 403
        assert body["code"] == "owner_only"
        assert order == []

    @pytest.mark.asyncio
    async def test_app_token_is_refused_as_not_found(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        _bound_slot(state)
        order: list[str] = []
        _record_discard(state, order)
        status, _ = await _press(state, **{"X-Test-App": "some-app"})
        assert status == 404
        assert order == []

    @pytest.mark.asyncio
    async def test_unbound_slug_is_not_found(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        order: list[str] = []
        _record_discard(state, order)
        status, _ = await _press(state)
        assert status == 404
        assert order == []

    @pytest.mark.asyncio
    async def test_a_slot_that_is_not_the_members_dm_is_not_found(self, tmp_path, fast_waits):
        state = _make_state(tmp_path)
        key = member_slot_key(SLUG)
        write_dm_binding(SLUG, member=MEMBER, slot_key=key)
        state.get_or_create_slot(key, agent="someone-else", mode=DM_SLOT_MODE)
        order: list[str] = []
        _record_discard(state, order)
        status, _ = await _press(state)
        assert status == 404
        assert order == []

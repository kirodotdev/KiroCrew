"""Tests for queue edit feature.

Covers:
- _ChatSlot.queue_edit_by_id helper
- _edit_queued_by_id messages helper
- PATCH /api/chat/slots/{slot}/queue/{queue_id} endpoint
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.chat import api_chat_slot_queue_edit
from kiro_crew.dashboard.chat_delivery import SOUND_AUTOMATION_META_KEY
from kiro_crew.dashboard.chat_utils import _edit_queued_by_id
from kiro_crew.dashboard.state import DashboardState, _ChatSlot

# ── Unit tests: _ChatSlot.queue_edit_by_id ──


class TestQueueEditHelper:
    def test_edit_by_id_found(self):
        slot = _ChatSlot("s1")
        slot.queue_append("keep")
        qid = slot.queue_append("old text")
        slot.queue_append("also keep")
        assert slot.queue_edit_by_id(qid, "new text") is True
        assert [q["content"] for q in slot._queue] == ["keep", "new text", "also keep"]

    def test_edit_by_id_preserves_order_and_id(self):
        slot = _ChatSlot("s1")
        qid = slot.queue_append("old")
        slot.queue_edit_by_id(qid, "new")
        assert slot._queue[0]["id"] == qid
        assert slot._queue[0]["content"] == "new"

    def test_edit_by_id_replaces_directive_provenance(self):
        slot = _ChatSlot("s1")
        qid = slot.queue_append("human text", directive_user_origin=True)

        slot.queue_edit_by_id(qid, "app replacement")

        assert "_directive_user_origin" not in slot._queue[0]

    def test_edit_by_id_not_found(self):
        slot = _ChatSlot("s1")
        slot.queue_append("msg")
        assert slot.queue_edit_by_id("nonexistent", "x") is False
        assert slot._queue[0]["content"] == "msg"

    def test_edit_by_id_empty_queue(self):
        slot = _ChatSlot("s1")
        assert slot.queue_edit_by_id("anything", "x") is False

    def test_edit_by_id_duplicate_content(self):
        """Two items with same content — only the matching ID is edited."""
        slot = _ChatSlot("s1")
        id1 = slot.queue_append("same")
        id2 = slot.queue_append("same")
        slot.queue_edit_by_id(id2, "changed")
        assert slot._queue[0] == {"id": id1, "content": "same", "kind": ""}
        assert slot._queue[1] == {
            "id": id2,
            "content": "changed",
            "kind": "",
            "edit_rev": 1,
        }

    @pytest.mark.parametrize(
        "callback_name",
        ["on_consumed", "on_irreversibly_consumed"],
    )
    def test_edit_rejects_an_item_with_a_consumption_callback(self, callback_name):
        slot = _ChatSlot("s1")
        callback = MagicMock()
        qid = slot.queue_insert(0, "decision answer", **{callback_name: callback})

        assert slot.queue_edit_by_id(qid, "replacement text") is False
        assert slot._queue[0]["content"] == "decision answer"
        assert callback in slot._queue[0].values()

    def test_an_edit_that_changes_a_re_sends_words_drops_its_prompt_hooks_stamp(self):
        """No prompt hook saw the editor's words, so the edited re-send is a new prompt;
        an edit that keeps the words keeps the stamp."""
        from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, RecoveryPayload
        from kiro_crew.dashboard.slot_queue_repository import PROMPT_HOOKS_RAN_META

        slot = _ChatSlot("s1")
        stamp = {PROMPT_HOOKS_RAN_META: True}
        kept, edited = (
            slot.queue_insert(
                i,
                "re-sent words",
                kind=SYNTHETIC_RECOVERY_KIND,
                payload=RecoveryPayload.ORIGINAL,
                meta=dict(stamp),
            )
            for i in (0, 1)
        )
        assert slot.queue_edit_by_id(kept, "re-sent words") is True
        assert slot.queue_edit_by_id(edited, "better words") is True
        assert [q["meta"].get(PROMPT_HOOKS_RAN_META) for q in slot._queue] == [True, None]
        assert [q["payload"] for q in slot._queue] == [RecoveryPayload.ORIGINAL] * 2

    def test_an_edit_drops_the_composers_word_that_the_old_text_was_typing(self):
        slot = _ChatSlot("s1")
        kept, edited = (slot.queue_append("typed", meta={"typedOnly": True}) for _ in range(2))
        assert slot.queue_edit_by_id(kept, "typed") is True
        assert slot.queue_edit_by_id(edited, "other") is True
        assert [q["meta"].get("typedOnly") for q in slot._queue] == [True, None]


class TestEditQueuedMessagesHelper:
    def test_edit_placeholder_content(self):
        messages = [
            {"role": "user", "content": "hi", "cls": "msg msg-u"},
            {"role": "queued", "content": "old", "cls": json.dumps({"queue_id": "q1"})},
        ]
        assert _edit_queued_by_id(messages, "q1", "new") is True
        assert messages[1]["content"] == "new"

    @pytest.mark.parametrize(
        ("role", "queue_id"),
        [
            pytest.param("queued", "q2", id="placeholder_not_found"),
            pytest.param("user", "q1", id="ignores_non_queued"),
        ],
    )
    def test_edit_leaves_the_message(self, role, queue_id):
        messages = [{"role": role, "content": "old", "cls": json.dumps({"queue_id": "q1"})}]
        assert _edit_queued_by_id(messages, queue_id, "new") is False
        assert messages[0]["content"] == "old"


# ── API tests: PATCH /api/chat/slots/{slot}/queue/{queue_id} ──


def _make_state():
    state = DashboardState.__new__(DashboardState)
    state._slots = {}
    state._ws_clients = []
    state._sse_queues = []
    state._notify_event = MagicMock()
    state._background_tasks = set()
    state._yolo = False
    state._yolo_expires_at = 0.0
    state._restricted_keys = set()
    state.sessions = None
    state.conversation_log = None
    state.channel_manager = None
    return state


def _make_app(state):
    app = web.Application()
    app["state"] = state
    app.router.add_patch(
        "/api/chat/slots/{slot}/queue/{queue_id}",
        api_chat_slot_queue_edit,
    )
    return app


class TestQueueEditEndpoint:
    @pytest.mark.asyncio
    async def test_edit_updates_queue_and_messages(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append("old text", directive_user_origin=True)
        slot.append("queued", "old text", json.dumps({"queue_id": qid}))

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}",
                    json={"content": "new text"},
                )
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True
                assert "new text" in data["content"]

        assert slot._queue[0]["content"] == "new text"
        assert slot._queue[0]["_directive_user_origin"] is True
        queued = [m for m in slot.messages if m.get("role") == "queued"]
        assert len(queued) == 1
        assert queued[0]["content"] == "new text"

    @pytest.mark.asyncio
    async def test_person_edit_drops_a_peers_sound_mark(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append(
            "peer words",
            meta={
                SOUND_AUTOMATION_META_KEY: True,
                "relay": {"session": "dashboard:peer"},
            },
        )

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}",
                    json={"content": "the person's rewrite"},
                )
                assert resp.status == 200

        [edited] = slot._queue
        assert edited["content"] == "the person's rewrite"
        assert edited["_directive_user_origin"] is True
        assert edited.get("meta", {}).get(SOUND_AUTOMATION_META_KEY) is False
        assert "relay" not in edited.get("meta", {})

    @pytest.mark.asyncio
    async def test_app_edit_downgrades_human_directive_provenance(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1", app="app-A")
        qid = slot.queue_append("human text", directive_user_origin=True)

        @web.middleware
        async def inject_app(request, handler):
            request["app"] = "app-A"
            return await handler(request)

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            app.middlewares.insert(0, inject_app)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}",
                    json={"content": "app replacement"},
                )
                assert resp.status == 200

        assert slot._queue[0]["content"] == "app replacement"
        assert "_directive_user_origin" not in slot._queue[0]

    @pytest.mark.asyncio
    async def test_edit_slot_not_found(self):
        state = _make_state()
        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch("/api/chat/slots/nope/queue/abc", json={"content": "x"})
                assert resp.status == 404

    @pytest.mark.asyncio
    async def test_edit_queue_id_not_found(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        slot.queue_append("keep")
        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    "/api/chat/slots/chat-1/queue/wrong", json={"content": "x"}
                )
                assert resp.status == 404
        assert slot._queue[0]["content"] == "keep"

    @pytest.mark.asyncio
    async def test_edit_empty_content_rejected(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append("old")
        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}", json={"content": "   "}
                )
                assert resp.status == 400
        assert slot._queue[0]["content"] == "old"

    @pytest.mark.asyncio
    async def test_edit_invalid_json(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append("old")
        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}",
                    data="not json",
                    headers={"Content-Type": "application/json"},
                )
                assert resp.status == 400

    @pytest.mark.asyncio
    async def test_edit_broadcasts_ws_event(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append("old")
        state.broadcast_ws = MagicMock()

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                await client.patch(f"/api/chat/slots/chat-1/queue/{qid}", json={"content": "new"})

        state.broadcast_ws.assert_any_call(
            "queue_edit",
            {"slot": "chat-1", "queue_id": qid, "content": "new", "editRev": 1},
        )

    @pytest.mark.asyncio
    async def test_edit_frames_count_the_revision(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        qid = slot.queue_append("old")
        state.broadcast_ws = MagicMock()

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                first = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}", json={"content": "a"}
                )
                second = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{qid}", json={"content": "b"}
                )
                assert "editRev" not in await first.json()
                assert "editRev" not in await second.json()

        state.broadcast_ws.assert_any_call(
            "queue_edit",
            {"slot": "chat-1", "queue_id": qid, "content": "a", "editRev": 1},
        )

        state.broadcast_ws.assert_any_call(
            "queue_edit",
            {"slot": "chat-1", "queue_id": qid, "content": "b", "editRev": 2},
        )

    @pytest.mark.asyncio
    async def test_edit_duplicate_content_targets_correct_item(self):
        state = _make_state()
        slot = state.get_or_create_slot("chat-1")
        id1 = slot.queue_append("same")
        id2 = slot.queue_append("same")
        slot.append("queued", "same", json.dumps({"queue_id": id1}))
        slot.append("queued", "same", json.dumps({"queue_id": id2}))

        with patch("kiro_crew.sel.sel") as mock_sel:
            mock_sel.return_value = MagicMock()
            app = _make_app(state)
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    f"/api/chat/slots/chat-1/queue/{id2}", json={"content": "edited"}
                )
                assert resp.status == 200

        assert slot._queue[0] == {"id": id1, "content": "same", "kind": ""}
        assert slot._queue[1] == {
            "id": id2,
            "content": "edited",
            "kind": "",
            "meta": {SOUND_AUTOMATION_META_KEY: False},
            "_directive_user_origin": True,
            "edit_rev": 1,
        }

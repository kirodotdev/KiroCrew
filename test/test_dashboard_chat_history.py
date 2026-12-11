"""Dashboard chat: history persistence, history keys, resume dedupe and ``_prepare_messages``."""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state, close_before_resume

from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import await_until

# ── History persistence and disk fallback ──


class TestHistoryPersistence:
    def test_tool_messages_saved(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("dashboard:s1", "user", "hello")
        log.append("dashboard:s1", "tool", "✅ bash")
        log.append("dashboard:s1", "assistant", "hi there")
        msgs = log.read_messages("dashboard:s1")
        assert len(msgs) == 3
        assert msgs[1]["role"] == "tool"

    @pytest.mark.asyncio
    async def test_disk_fallback_for_trimmed_slot(self, tmp_path, monkeypatch):
        """Default view uses in-memory; pagination of older messages uses disk."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("big")
        log = state.conversation_log

        # Use a count that fits in memory — test disk pagination without trim
        for i in range(300):
            log.append("dashboard:big", "user", f"msg {i}")
            slot.append("user", f"msg {i}")
        slot.drain()

        async with TestClient(TestServer(_make_app(state))) as client:
            # Default: in-memory
            resp = await client.get("/api/chat/slots/big?limit=200")
            data = await resp.json()
            assert data["total"] == 300
            assert data["has_more"] is True
            assert data["messages"][-1]["content"] == "msg 299"

            # Pagination with before: falls back to disk
            resp = await client.get("/api/chat/slots/big?limit=200&before=100")
            data = await resp.json()
            assert len(data["messages"]) == 100
            assert data["messages"][0]["content"] == "msg 0"
            assert data["has_more"] is False


# ── _prepare_messages filtering ──


class TestPrepareMessages:
    def test_queued_preserved_done_stripped(self):
        """queued messages must survive _prepare_messages so the frontend shows the banner after tab switch."""
        from kiro_crew.dashboard.chat import _prepare_messages

        msgs = [
            {"role": "user", "content": "hello"},
            {"role": "queued", "content": "next msg"},
            {"role": "done", "content": ""},
            {"role": "assistant", "content": "hi"},
        ]
        out = _prepare_messages(msgs, running=False, live_child="")
        roles = [m["role"] for m in out]
        assert "queued" in roles, "queued must be preserved for tab-switch indicator"
        assert "done" not in roles, "done must be stripped"

    def test_chunks_collapsed_to_streaming(self):
        """Trailing chunks should be collapsed into a single streaming message."""
        from kiro_crew.dashboard.chat import _prepare_messages

        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "chunk", "content": "Hel"},
            {"role": "chunk", "content": "lo"},
        ]
        out = _prepare_messages(msgs, running=True, live_child="")
        assert out[-1]["role"] == "streaming"
        assert "Hel" in out[-1]["content"]

    def test_queued_placeholder_removed_on_processing(self):
        """When a queued message starts processing, its placeholder is replaced by a user entry."""
        import json

        from kiro_crew.dashboard.chat import _remove_queued_by_id

        slot = _ChatSlot("s1")
        slot.append("user", "first")
        qid = slot.queue_append("second")
        slot.append("queued", "second", json.dumps({"queue_id": qid}))

        item = slot.queue_pop(0)
        _remove_queued_by_id(slot.messages, item["id"])
        slot.append("user", item["content"], "msg msg-u")

        roles = [m["role"] for m in slot.messages]
        assert "queued" not in roles, "queued placeholder must be removed once processing starts"
        assert roles.count("user") == 2

    def test_duplicate_queued_removes_only_targeted(self):
        """When the same text is queued twice, only the targeted placeholder is removed by ID."""
        import json

        from kiro_crew.dashboard.chat import _remove_queued_by_id

        slot = _ChatSlot("s1")
        qid1 = slot.queue_append("hello")
        qid2 = slot.queue_append("hello")
        slot.append("queued", "hello", json.dumps({"queue_id": qid1}))
        slot.append("queued", "hello", json.dumps({"queue_id": qid2}))

        item = slot.queue_pop(0)
        _remove_queued_by_id(slot.messages, item["id"])
        slot.append("user", item["content"], "msg msg-u")

        queued = [m for m in slot.messages if m.get("role") == "queued"]
        assert len(queued) == 1, "second queued placeholder must survive"
        surviving_cls = json.loads(queued[0].get("cls", "{}"))
        assert surviving_cls.get("queue_id") == qid2


class TestPrepareMessagesInterleaved:
    """Tests for _prepare_messages with interleaved assistant/tool/chunk messages."""

    def test_interleaved_assistant_tool_chunk_structure(self):
        """_prepare_messages with interleaved assistant/tool/chunk returns
        correct structure.

        Validates: Requirements 6.1
        """
        from kiro_crew.dashboard.chat import _prepare_messages

        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "Before tool", "cls": "msg msg-a"},
            {"role": "tool", "content": "✅ read_file", "cls": "msg msg-tool"},
            {"role": "assistant", "content": "After tool", "cls": "msg msg-a"},
            {"role": "chunk", "content": "still "},
            {"role": "chunk", "content": "streaming"},
        ]

        result = _prepare_messages(messages, running=True, live_child="")

        # user, assistant, tool, assistant, streaming (collapsed chunks)
        assert len(result) == 5
        assert result[0]["role"] == "user"
        assert result[1]["role"] == "assistant"
        assert result[1]["content"] == "Before tool"
        assert result[2]["role"] == "tool"
        assert result[3]["role"] == "assistant"
        assert result[3]["content"] == "After tool"
        assert result[4]["role"] == "streaming"
        assert result[4]["content"] == "still streaming"

    def test_no_trailing_chunks_no_streaming(self):
        """Without trailing chunks, no streaming message is produced."""
        from kiro_crew.dashboard.chat import _prepare_messages

        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "Segment 1", "cls": "msg msg-a"},
            {"role": "tool", "content": "✅ bash", "cls": "msg msg-tool"},
            {"role": "assistant", "content": "Segment 2", "cls": "msg msg-a"},
        ]

        result = _prepare_messages(messages, running=False, live_child="")

        assert len(result) == 4
        roles = [m["role"] for m in result]
        assert "streaming" not in roles
        assert "chunk" not in roles


class TestKiroReadinessQueueHandoff:
    @pytest.mark.asyncio
    async def test_turn_identity_precedes_memory_preparation_wait_and_is_retired_on_stop(
        self, tmp_path
    ):
        """A transient startup fence delays a turn without becoming its failure.

        The turn's identity is published BEFORE the fence (a cancel or a
        sibling switch's busy scan must see which session the parked turn is
        starting on) and retired by the refused turn itself afterwards.
        """
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        release = asyncio.Event()

        async def prepare_memory():
            await release.wait()

        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.push_refresh = MagicMock()
        state.refresh_slot_source_status = MagicMock()
        state.context_builder = None
        state.consolidator = None
        state._hook_store = None
        state._yolo = False

        async def stream(_message):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ready")
            yield LLMEvent(kind=EVENT_COMPLETE)

        client = MagicMock()
        client.stream = stream
        client.stream_command = stream
        client.context_usage_pct = MagicMock(return_value=1.0)
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        state.sessions.record_failure = AsyncMock()
        state.conversation_log = MagicMock()
        state.conversation_log.read_messages.return_value = []
        # The turn-start read-back folds the on-disk line into the live carrier;
        # a mocked log must answer that read like an absent file (readable, no line).
        state.conversation_log.get_metadata_status.return_value = ({}, True)
        # The turn now reaches the transcript save; a MagicMock ``_path`` would
        # otherwise materialise a ``MagicMock/`` tree in the current directory.
        state.conversation_log._path.return_value = tmp_path / "transcript.jsonl"
        state.memory_startup_task = asyncio.create_task(prepare_memory())
        slot = state.get_or_create_slot("memory-startup-admission")
        slot.queue_append("keep queued during startup")
        turn = asyncio.create_task(_run_chat(state, slot, "first message"))
        slot.task = turn
        try:
            await asyncio.sleep(0)
            assert slot._active_turn_session_key == "dashboard:memory-startup-admission"
            state.sessions.get_or_create.assert_not_awaited()

            turn.cancel()
            await await_until(turn, what="the stopped turn")
            assert not state.memory_startup_task.cancelled()
            assert not state.memory_startup_task.done()
            assert slot.task is None
            assert slot.messages[-1]["role"] == "done"
            assert [item["content"] for item in slot._queue] == ["keep queued during startup"]
            assert any(call.args[0] == "chat_done" for call in state.broadcast_ws.call_args_list)
            assert slot._active_turn_session_key == ""
            state.sessions.get_or_create.assert_not_awaited()
            state.sessions.record_failure.assert_not_awaited()
            state.conversation_log.update_metadata.assert_not_called()
            slot._queue.clear()
            release.set()
            await state.memory_startup_task
            await _run_chat(state, slot, "retry after preparation")
            state.sessions.get_or_create.assert_awaited_once()
            state.sessions.record_failure.assert_not_awaited()
            assert any(
                message.get("role") == "assistant" and message.get("content") == "ready"
                for message in slot.messages
            )
        finally:
            release.set()
            await state.memory_startup_task

    @pytest.mark.asyncio
    async def test_dequeued_turn_runs_without_a_readiness_probe(
        self,
        tmp_path,
    ):
        """A queued item is never lost to a readiness check.

        Readiness is latched at boot and the ACP attempt reports auth failures, so a
        probe before dequeueing could only drop an item already popped.
        """
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        delivered: list[str] = []

        async def stream(stream_message: str):
            delivered.append(stream_message)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"response to {stream_message}")
            yield LLMEvent(kind=EVENT_COMPLETE)

        client = MagicMock()
        client.stream = stream
        client.stream_command = stream
        client.context_usage_pct = MagicMock(return_value=1.0)
        state = _make_state(tmp_path)
        # A service whose latch would answer "not ready" if anything asked it.
        state.kiro_prerequisite_service = object()
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.context_builder = None
        state.consolidator = None
        state._hook_store = None
        state._yolo = False
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        slot = state.get_or_create_slot("queued-readiness")
        slot._titled = True
        queue_id = slot.queue_append("keep this queued")

        await _run_chat(state, slot, "first message")
        assert slot.task is not None
        await slot.task

        assert delivered[0] == "first message"
        assert delivered[1].endswith("keep this queued")
        assert slot._queue == []
        assert any(
            call.args[0] == "queue_pop" and call.args[1]["queue_id"] == queue_id
            for call in state.broadcast_ws.call_args_list
        )


# ── History save on close (not per-turn) ──


class TestHistorySaveOnClose:
    @pytest.mark.asyncio
    async def test_close_saves_to_history(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hello")
        slot.append("assistant", "hi")
        slot.drain()

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.delete("/api/chat/slots/s1")
            data = await resp.json()
            assert data["ok"] is True

        msgs = state.conversation_log.read_messages("dashboard:s1")
        assert len(msgs) == 2
        assert msgs[0]["role"] == "user"
        assert msgs[1]["role"] == "assistant"

    @pytest.mark.asyncio
    async def test_transient_roles_excluded_from_history(self, tmp_path, monkeypatch):
        """chunk, done, queued, permission should not be saved to history."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "run ls")
        slot.append("permission", "ls")
        slot.append("tool", "✅ ls")
        slot.append("queued", "next msg")
        slot.append("chunk", "partial")
        slot.append("done", "")
        slot.append("assistant", "done")
        slot.drain()

        async with TestClient(TestServer(_make_app(state))) as client:
            await client.delete("/api/chat/slots/s1")

        msgs = state.conversation_log.read_messages("dashboard:s1")
        roles = [m["role"] for m in msgs]
        assert "chunk" not in roles
        assert "done" not in roles
        assert "queued" not in roles
        assert "permission" not in roles
        assert roles == ["user", "tool", "assistant"]

    @pytest.mark.asyncio
    async def test_resume_restores_the_channel_filing_marker(self, tmp_path, monkeypatch):
        """Resuming from History must carry the channel-filing marker into memory.

        The History resume endpoint reaches channel conversations opened by hand; without
        the marker the slot reads as never-filed to every in-memory reader.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:filed1", "user", "hello")
        await asyncio.to_thread(
            log.update_metadata, "dashboard:filed1", {"channel_folder_filed": True}
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/filed1/resume", json={"key": "dashboard:filed1"}
            )
            assert resp.status == 200

        assert state._slots["filed1"]._channel_folder_filed is True, (
            "resume dropped the filing marker; the slot now claims it was never "
            "filed and a later save would re-file the conversation"
        )

    @pytest.mark.asyncio
    async def test_resume_restores_model_and_reasoning_effort(self, tmp_path, monkeypatch):
        """Resuming from History must bring back the model and effort the user picked.

        The restart loaders restore both; resume did not, so a reopened session
        ran on the default model, and its next save wrote ``model: ""`` over the
        pick on disk.
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:modeled1", "user", "hello")
        await asyncio.to_thread(
            log.update_metadata,
            "dashboard:modeled1",
            {"model": "test-model-x", "reasoning_effort": "high"},
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/modeled1/resume", json={"key": "dashboard:modeled1"}
            )
            assert resp.status == 200

        slot = state._slots["modeled1"]
        assert slot.model == "test-model-x"
        assert slot.reasoning_effort == "high"

        slot.append("user", "next turn")
        slot.drain()
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        meta = log._read_metadata("dashboard:modeled1")
        assert meta.get("model") == "test-model-x", "save after resume erased the model"
        assert meta.get("reasoning_effort") == "high"

    @pytest.mark.asyncio
    async def test_resume_ignores_a_non_string_model(self, tmp_path, monkeypatch):
        """A non-string ``model`` in transcript metadata must not crash resume."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:badmodel1", "user", "hello")
        await asyncio.to_thread(log.update_metadata, "dashboard:badmodel1", {"model": {"x": 1}})

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/badmodel1/resume", json={"key": "dashboard:badmodel1"}
            )
            assert resp.status == 200

        assert state._slots["badmodel1"].model != {"x": 1}

    @pytest.mark.asyncio
    async def test_no_save_for_unchanged_resumed_session(self, tmp_path, monkeypatch):
        """Resumed session closed without new messages should not re-save."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:hist1", "user", "old msg")
        log.append("dashboard:hist1", "assistant", "old reply")

        async with TestClient(TestServer(_make_app(state))) as client:
            # Resume
            await client.post(
                "/api/chat/slots/hist1/resume",
                json={"key": "dashboard:hist1", "title": "Old Chat"},
            )
            # Close without chatting
            await client.delete("/api/chat/slots/hist1")

        # Original history should be unchanged
        msgs = log.read_messages("dashboard:hist1")
        assert len(msgs) == 2
        assert msgs[0]["content"] == "old msg"

    def test_close_saves_mode_to_history(self, tmp_path, monkeypatch):
        """Slot mode is persisted in session metadata on close."""
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("orch1", mode="design-critique")
        slot.append("user", "plan")
        slot.drain()

        _save_slot_to_history(state, slot, closed=True)

        meta = state.conversation_log._read_metadata("dashboard:orch1")
        assert meta.get("mode") == "design-critique"

    def test_close_does_not_persist_trust(self, tmp_path, monkeypatch):
        """Trust flags are not written to session metadata, which the agent can write.

        A kept mode lives only in the signed record under the masked ``kept-grants``
        directory (``chat_trust_restart``).
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("t1")
        slot._trust = True
        slot._trust_reads = True
        slot.append("user", "hi")
        slot.drain()
        _save_slot_to_history(state, slot, closed=True)
        meta = state.conversation_log._read_metadata("dashboard:t1")
        assert meta.get("trust") is None
        assert meta.get("trust_reads") is None


class TestResumeExpectedIdentity:
    @pytest.mark.asyncio
    async def test_metadata_status_read_runs_off_the_event_loop(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:guarded", "user", "hello")
        created_at = log.get_metadata("dashboard:guarded")["created_at"]
        loop_thread = threading.get_ident()
        read_threads = []
        get_metadata_status = log.get_metadata_status

        def record_metadata_status_thread(key):
            read_threads.append(threading.get_ident())
            return get_metadata_status(key)

        monkeypatch.setattr(log, "get_metadata_status", record_metadata_status_thread)

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={"key": "dashboard:guarded", "expected_created_at": created_at},
            )
            body = await response.json()

        assert response.status == 200, body
        assert read_threads[0] != loop_thread

    @pytest.mark.asyncio
    async def test_metadata_read_runs_off_the_event_loop(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:legacy", "user", "hello")
        loop_thread = threading.get_ident()
        read_threads = []
        get_metadata = log.get_metadata

        def record_metadata_thread(key):
            read_threads.append(threading.get_ident())
            return get_metadata(key)

        monkeypatch.setattr(log, "get_metadata", record_metadata_thread)

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/legacy/resume", json={"key": "dashboard:legacy"}
            )
            body = await response.json()

        assert response.status == 200, body
        assert read_threads[0] != loop_thread

    @pytest.mark.asyncio
    async def test_a_mismatched_identity_is_refused_before_a_slot_is_created(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={
                    "key": "dashboard:guarded",
                    "expected_created_at": "2026-10-02T19:00:00+00:00",
                },
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "resume_identity_mismatch")
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_an_already_live_replacement_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:guarded", "user", "original")
        expected_created_at = log.get_metadata("dashboard:guarded")["created_at"]
        replacement = state.get_or_create_slot("guarded")
        replacement._disk_meta_created_at = "2026-10-02T19:00:00+00:00"

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={
                    "key": "dashboard:guarded",
                    "expected_created_at": expected_created_at,
                },
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "resume_identity_mismatch")
        assert state._slots == {"guarded": replacement}

    @pytest.mark.asyncio
    async def test_a_replacement_that_appears_during_resume_is_refused(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:guarded", "user", "original")
        expected_created_at = log.get_metadata("dashboard:guarded")["created_at"]
        replacement = state.get_or_create_slot("guarded")
        replacement._disk_meta_created_at = "2026-10-02T19:00:00+00:00"
        monkeypatch.setattr(
            chat_handlers,
            "_live_slot_for_resume",
            AsyncMock(
                side_effect=[
                    None,
                    chat_handlers.ResumeOutcome(slot=replacement, already_live=True, total=0),
                ]
            ),
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={
                    "key": "dashboard:guarded",
                    "expected_created_at": expected_created_at,
                },
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "resume_identity_mismatch")

    @pytest.mark.asyncio
    async def test_a_matching_identity_resumes_the_transcript(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:guarded", "user", "hello")
        created_at = log.get_metadata("dashboard:guarded")["created_at"]

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={"key": "dashboard:guarded", "expected_created_at": created_at},
            )
            body = await response.json()

        assert response.status == 200, body
        assert state._slots["guarded"].created_at == created_at

    @pytest.mark.asyncio
    async def test_a_resume_without_an_expected_identity_is_unchanged(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:legacy", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/legacy/resume", json={"key": "dashboard:legacy"}
            )
            body = await response.json()

        assert response.status == 200, body
        assert state._slots["legacy"].messages[-1]["content"] == "hello"

    @pytest.mark.asyncio
    async def test_an_unreadable_transcript_identity_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "hello")
        monkeypatch.setattr(
            state.conversation_log,
            "get_metadata_status",
            lambda _key: ({}, False),
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={
                    "key": "dashboard:guarded",
                    "expected_created_at": "2026-10-02T19:00:00+00:00",
                },
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "resume_identity_mismatch")
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_a_missing_transcript_cannot_satisfy_an_expected_identity(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/missing/resume",
                json={
                    "key": "dashboard:missing",
                    "expected_created_at": "2026-10-02T19:00:00+00:00",
                },
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "resume_identity_mismatch")
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_an_empty_expected_identity_is_refused_before_a_slot_is_created(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={"key": "dashboard:guarded", "expected_created_at": ""},
            )
            body = await response.json()

        assert (response.status, body["code"]) == (400, "invalid_expected_created_at")
        assert state._slots == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", [123, ["x"], {"a": 1}])
    async def test_a_non_string_key_is_refused_before_a_slot_is_created(
        self, tmp_path, monkeypatch, key
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post("/api/chat/slots/guarded/resume", json={"key": key})
            body = await response.json()

        assert (response.status, body["code"]) == (400, "invalid_field_type")
        assert state._slots == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("title", [5, ["t"], {"a": 1}])
    async def test_a_non_string_title_is_not_stored_as_the_slot_title(
        self, tmp_path, monkeypatch, title
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume", json={"key": "dashboard:guarded", "title": title}
            )

        assert response.status == 200
        assert isinstance(state._slots["guarded"].title, str)

    @pytest.mark.asyncio
    async def test_an_app_gets_the_same_answer_for_a_foreign_open_session_with_or_without_a_pin(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.get_or_create_slot("guarded", app="app-B")

        @web.middleware
        async def as_app_a(request, handler):
            request["app"] = "app-A"
            return await handler(request)

        app = _make_app(state)
        app.middlewares.insert(0, as_app_a)
        answers = []
        async with TestClient(TestServer(app)) as client:
            for body in (
                {"key": "dashboard:guarded"},
                {"key": "dashboard:guarded", "expected_created_at": "2026-10-02T19:00:00+00:00"},
            ):
                response = await client.post("/api/chat/slots/guarded/resume", json=body)
                answers.append((response.status, await response.json()))

        assert answers[0] == answers[1] == (404, {"error": "not found", "code": "slot_not_found"})

    @staticmethod
    def _app_client(state, app_name):
        @web.middleware
        async def as_app(request, handler):
            request["app"] = app_name
            return await handler(request)

        app = _make_app(state)
        app.middlewares.insert(0, as_app)
        return TestClient(TestServer(app))

    @pytest.mark.asyncio
    async def test_an_app_pin_answers_a_missing_key_and_a_foreign_transcript_identically(
        self, tmp_path, monkeypatch
    ):
        """The pin is judged only on a transcript the app owns.

        A missing key reads as ``{}`` and can never match a pin; answering its
        mismatch 409 while a foreign transcript gets the isolation 404 would tell
        an app which keys exist across the isolation boundary.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:theirs", "user", "hello")
        await asyncio.to_thread(log.update_metadata, "dashboard:theirs", {"app": "app-B"})
        theirs_created_at = log.get_metadata("dashboard:theirs")["created_at"]
        answers = []
        async with self._app_client(state, "app-A") as client:
            for slot_name, pin in (
                ("missing", "2026-10-02T19:00:00+00:00"),
                ("theirs", "2026-10-02T19:00:00+00:00"),
                ("theirs", theirs_created_at),
            ):
                response = await client.post(
                    f"/api/chat/slots/{slot_name}/resume",
                    json={"key": f"dashboard:{slot_name}", "expected_created_at": pin},
                )
                answers.append((response.status, await response.json()))

        assert answers == [(404, {"error": "not found", "code": "slot_not_found"})] * 3
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_an_app_resuming_its_own_transcript_is_judged_by_the_pin(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:mine", "user", "hello")
        await asyncio.to_thread(log.update_metadata, "dashboard:mine", {"app": "app-A"})
        created_at = log.get_metadata("dashboard:mine")["created_at"]

        async with self._app_client(state, "app-A") as client:
            wrong = await client.post(
                "/api/chat/slots/mine/resume",
                json={"key": "dashboard:mine", "expected_created_at": "2026-10-02T19:00:00+00:00"},
            )
            wrong_body = await wrong.json()
            assert (wrong.status, wrong_body["code"]) == (409, "resume_identity_mismatch")
            assert state._slots == {}
            right = await client.post(
                "/api/chat/slots/mine/resume",
                json={"key": "dashboard:mine", "expected_created_at": created_at},
            )
            right_body = await right.json()

        assert right.status == 200, right_body
        assert state._slots["mine"].created_at == created_at

    @pytest.mark.asyncio
    async def test_a_refusal_found_after_the_transcript_read_is_answered_as_it_is(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:guarded", "user", "original")
        expected_created_at = log.get_metadata("dashboard:guarded")["created_at"]
        refusal = chat_handlers.ResumeRefusal(
            "this thread's crew name cannot be dispatched", "member_pin_mismatch", 409
        )
        monkeypatch.setattr(
            chat_handlers,
            "_live_slot_for_resume",
            AsyncMock(side_effect=[None, chat_handlers.ResumeOutcome(refusal=refusal)]),
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={"key": "dashboard:guarded", "expected_created_at": expected_created_at},
            )
            body = await response.json()

        assert (response.status, body["code"]) == (409, "member_pin_mismatch")
        assert state._slots == {}

    def test_no_live_slot_answer_in_resume_skips_the_pin(self):
        """Every live-slot probe's answer is returned through the pin, wherever it sits."""
        import ast
        import inspect

        from kiro_crew.dashboard.chat_api import resume

        function = next(
            node
            for node in ast.walk(ast.parse(inspect.getsource(resume)))
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_resume_slot_from_history_noted"
        )
        probe_answers = {
            target.id
            for node in ast.walk(function)
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Await)
            and isinstance(node.value.value, ast.Call)
            and isinstance(node.value.value.func, ast.Name)
            and node.value.value.func.id == "_live_slot_for_resume"
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        unpinned_returns = [
            node.lineno
            for node in ast.walk(function)
            if isinstance(node, ast.Return)
            and isinstance(node.value, ast.Name)
            and node.value.id in probe_answers
        ]

        assert probe_answers, "_resume_slot_from_history_noted no longer probes for a live slot"
        assert unpinned_returns == []


class TestResumeLastMetadataRead:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("line", ["transient", "corrupt"])
    async def test_an_unreadable_last_read_refuses_unless_the_line_is_damaged(
        self, tmp_path, monkeypatch, line
    ):
        """The read after the transcript runs on the loop, where its retries cannot pause.

        A transient failure there (a Windows sharing violation, modelled as every
        attempt failing) must not read as an empty line: the tab would come back
        without the line's fields. A damaged first line no retry will read still
        resumes, so its next save can rewrite it.
        """
        from kiro_crew.history import METADATA_LINE_TRANSIENT

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:held", "user", "hello")
        await asyncio.to_thread(log.update_metadata, "dashboard:held", {"channel_origin": True})
        if line == "corrupt":
            path = log._path("dashboard:held")
            path.write_bytes(b"{damaged\n" + path.read_bytes().split(b"\n", 1)[1])
        else:
            real_read = log.read_messages_chained

            def read_then_hold(key):
                messages = real_read(key)
                monkeypatch.setattr(
                    log, "_read_metadata_state", lambda _key: ({}, METADATA_LINE_TRANSIENT)
                )
                return messages

            monkeypatch.setattr(log, "read_messages_chained", read_then_hold)

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/held/resume", json={"key": "dashboard:held"}
            )
            body = await response.json()

        if line == "corrupt":
            assert response.status == 200, body
        else:
            slot = state.get_slot("held")
            assert slot is None, f"built from an empty line: channel_origin={slot.channel_origin}"
            assert (response.status, body["code"]) == (409, "resume_conflict")
            assert "held" not in state._slots_under_construction


class TestPinnedResumeOfALiveSlotBoundToAnOlderTranscript:
    """A live slot's identity is the transcript it holds, not its construction stamp.

    ``slot.created_at`` is the constructor's clock reading; a save carries the
    disk line's own ``created_at`` forward and records it as
    ``_disk_meta_created_at``. A ``workflow-<run_id>`` slot bound to a closed
    chat's session, or a chat minted by name over an existing transcript, holds
    that transcript under a construction stamp that never matches it.
    """

    CONSTRUCTION_STAMP = "2026-10-02T19:00:00+00:00"
    REPLACEMENT_IDENTITY = "1999-01-01T00:00:00+00:00"

    @staticmethod
    def _state_with_transcript(tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:guarded", "user", "original")
        transcript_created_at = state.conversation_log.get_metadata("dashboard:guarded")[
            "created_at"
        ]
        return state, transcript_created_at

    @staticmethod
    async def _pinned_resume(state, pin):
        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/guarded/resume",
                json={"key": "dashboard:guarded", "expected_created_at": pin},
            )
            return response.status, await response.json()

    @pytest.mark.asyncio
    async def test_a_saved_workflow_slot_bound_to_the_transcript_answers_the_pin(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.chat import _save_slot_to_history

        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        workflow_slot = state.get_or_create_slot(
            "workflow-run1", linked_session_key="dashboard:guarded"
        )
        workflow_slot.created_at = self.CONSTRUCTION_STAMP
        workflow_slot.append("assistant", "workflow result")
        workflow_slot.drain()
        assert await asyncio.to_thread(_save_slot_to_history, state, workflow_slot)
        assert workflow_slot._disk_meta_created_at == transcript_created_at
        assert workflow_slot.created_at == self.CONSTRUCTION_STAMP

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("key")) == (200, "workflow-run1"), body
        assert state._slots == {"workflow-run1": workflow_slot}

    @pytest.mark.asyncio
    async def test_an_unsaved_slot_over_the_transcript_is_judged_by_the_disk_identity(
        self, tmp_path, monkeypatch
    ):
        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        minted = state.get_or_create_slot("guarded")
        minted.created_at = self.CONSTRUCTION_STAMP
        assert minted._disk_meta_created_at == ""
        loop_thread = threading.get_ident()
        read_threads = []
        get_metadata_status = state.conversation_log.get_metadata_status

        def record_metadata_status_thread(key):
            read_threads.append((threading.get_ident(), key))
            return get_metadata_status(key)

        monkeypatch.setattr(
            state.conversation_log, "get_metadata_status", record_metadata_status_thread
        )

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("key")) == (200, "guarded"), body
        assert state._slots == {"guarded": minted}
        assert read_threads == [(read_threads[0][0], "dashboard:guarded")]
        assert read_threads[0][0] != loop_thread

    @pytest.mark.asyncio
    async def test_a_slot_that_observed_another_incarnation_is_refused(self, tmp_path, monkeypatch):
        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        replacement = state.get_or_create_slot("guarded")
        replacement.created_at = transcript_created_at
        replacement._disk_meta_created_at = self.REPLACEMENT_IDENTITY

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("code")) == (409, "resume_identity_mismatch"), body
        assert state._slots == {"guarded": replacement}

    @pytest.mark.asyncio
    async def test_an_unsaved_slot_whose_transcript_was_replaced_is_refused(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            "kiro_crew.history.metadata_now_iso", lambda: "2026-10-01T12:00:00+00:00"
        )
        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        minted = state.get_or_create_slot("guarded")
        minted.created_at = transcript_created_at
        state.conversation_log.delete_session("dashboard:guarded")
        monkeypatch.setattr(
            "kiro_crew.history.metadata_now_iso", lambda: "2026-10-01T12:00:01+00:00"
        )
        state.conversation_log.append("dashboard:guarded", "user", "a later conversation")
        assert state.conversation_log.get_metadata("dashboard:guarded")["created_at"] != (
            transcript_created_at
        )

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("code")) == (409, "resume_identity_mismatch"), body
        assert state._slots == {"guarded": minted}

    @pytest.mark.asyncio
    async def test_an_unsaved_slot_with_no_transcript_on_disk_is_refused(
        self, tmp_path, monkeypatch
    ):
        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        minted = state.get_or_create_slot("guarded")
        minted.created_at = transcript_created_at
        state.conversation_log.delete_session("dashboard:guarded")

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("code")) == (409, "resume_identity_mismatch"), body
        assert state._slots == {"guarded": minted}

    @pytest.mark.asyncio
    async def test_a_slot_that_never_writes_a_transcript_is_refused(self, tmp_path, monkeypatch):
        state, transcript_created_at = self._state_with_transcript(tmp_path, monkeypatch)
        incognito = state.get_or_create_slot("guarded", memory_mode="incognito")
        incognito.created_at = transcript_created_at

        status, body = await self._pinned_resume(state, transcript_created_at)

        assert (status, body.get("code")) == (409, "resume_identity_mismatch"), body
        assert state._slots == {"guarded": incognito}


# ── Resume deduplication ──


class TestResumeDedupe:
    @pytest.mark.asyncio
    async def test_resume_of_retired_orchestrator_session_is_plain_chat(
        self, tmp_path, monkeypatch
    ):
        """Autopilot retired: a session persisted under mode='orchestrator'
        resumes as plain chat, with its transcript intact."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:orchhist", "user", "plan this")
        await asyncio.to_thread(log.update_metadata, "dashboard:orchhist", {"mode": "orchestrator"})

        async with TestClient(TestServer(_make_app(state))) as client:
            r = await (
                await client.post(
                    "/api/chat/slots/orchhist/resume",
                    json={"key": "dashboard:orchhist", "title": "Auto"},
                )
            ).json()

        assert r["ok"] is True
        assert r["mode"] == ""
        assert state._slots["orchhist"].mode == ""

    @pytest.mark.asyncio
    async def test_resume_from_disk_sends_the_older_history_cursor(self, tmp_path, monkeypatch):
        """A fresh resume must send next_before. The client pages by that field
        and treats its absence as 'no older history', so omitting it strands
        every row outside the returned window."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        for i in range(250):
            log.append("dashboard:deep", "user", f"m{i}")

        async with TestClient(TestServer(_make_app(state))) as client:
            r = await (
                await client.post("/api/chat/slots/deep/resume", json={"key": "dashboard:deep"})
            ).json()

        assert r["ok"] is True
        assert r["has_more"] is True, "250 rows past a 200-row page must report more"
        assert "next_before" in r, "resume omitted the cursor the client pages by"
        assert r["next_before"] == 250 - 200

    @pytest.mark.asyncio
    async def test_resume_existing_slot_cursor_counts_the_frozen_prefix(
        self, tmp_path, monkeypatch
    ):
        """`total` on this branch counts only the in-memory window, so the cursor
        has to add the frozen on-disk prefix back. Without that it points inside
        the range it is meant to skip past, and paging silently loses rows."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.conversation_log.append("dashboard:s1", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            # A restored slot keeps its older on-disk rows outside slot.messages.
            state._slots["s1"]._disk_older_count = 300
            r = await (
                await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            ).json()

        assert r["ok"] is True
        # window is 1 row and is entirely returned, so the cursor is the prefix.
        assert (
            r["next_before"] == 300
        ), "cursor ignored _disk_older_count; it would page from inside the prefix"
        # A cursor the client is told not to use is dead: every reducer does
        # `hasMore ? nextBefore : 0`, so asserting the value alone would pass
        # while the fix stayed inert for exactly the slot shape it targets.
        assert (
            r["has_more"] is True
        ), "has_more counted only the in-memory window, so the client discards the cursor"

    @pytest.mark.asyncio
    async def test_resume_existing_slot_returns_it(self, tmp_path, monkeypatch):
        """Resuming a session that's already active should return existing slot."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:s1", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            # First resume
            r1 = await (
                await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            ).json()
            assert r1["ok"] is True

            # Add a message to the active slot
            state._slots["s1"].append("user", "new msg")
            state._slots["s1"].drain()

            # Second resume — should return existing with new msg
            r2 = await (
                await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            ).json()
            assert r2["ok"] is True
            assert r2["total"] == 2  # original + new

            # Should still be one slot, not two
            resp = await client.get("/api/chat/slots")
            slots = await resp.json()
            assert sum(1 for s in slots if s["key"] == "s1") == 1

    @pytest.mark.asyncio
    async def test_resume_close_resume_no_duplicate_history(self, tmp_path, monkeypatch):
        """Resume → close → resume → close should not create duplicate history."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:s1", "user", "hello")
        log.append("dashboard:s1", "assistant", "hi")

        async with TestClient(TestServer(_make_app(state))) as client:
            # Resume and add a message
            resp = await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            assert resp.status == 200, await resp.text()
            state._slots["s1"].append("user", "new question")
            state._slots["s1"].append("assistant", "new answer")
            state._slots["s1"].drain()
            await client.delete("/api/chat/slots/s1")
            # Closed BEFORE the second resume begins, whatever the clock's resolution;
            # a refused resume would leave this second cycle with nothing to test.
            await asyncio.to_thread(close_before_resume, log, "dashboard:s1")

            # Resume again and close without changes
            resp = await client.post("/api/chat/slots/s1/resume", json={"key": "dashboard:s1"})
            assert resp.status == 200, await resp.text()
            await client.delete("/api/chat/slots/s1")

        # Should have 4 messages (original 2 + new 2), not duplicated
        msgs = log.read_messages("dashboard:s1")
        assert len(msgs) == 4


class TestCronTranscriptResume:
    @pytest.mark.asyncio
    async def test_a_resumed_cron_transcript_reopens_as_the_jobs_tab(self, tmp_path, monkeypatch):
        """A cron chat reopened from History is its job's tab, on its own transcript.

        Unbound, the tab reads ``cron_<id>.jsonl`` but saves every new turn to a
        second ``dashboard:cron_<id>`` file under the first file's identity, so the
        delete witness refuses each save and the turns are never kept.
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("cron:job1", "user", "cron prompt")
        log.append("cron:job1", "assistant", "cron result")
        cron_line = {"origin": "cron", "linked_session_key": "cron:job1"}
        await asyncio.to_thread(log.update_metadata, "cron:job1", cron_line)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/cron_job1/resume", json={"key": "cron_job1"})
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["key"] == "cron-job1"

        # The name the cron binders look the job's tab up by, so a run reuses it.
        slot = state.get_slot("cron-job1")
        assert list(state._slots) == ["cron-job1"]
        assert slot.linked_session_key == "cron:job1"
        slot.append("user", "follow-up after resume")
        slot.drain()
        assert (
            await asyncio.to_thread(_save_slot_to_history, state, slot) is True
        ), "the resumed tab's save was refused"
        assert log.read_messages("cron:job1")[-1]["content"] == "follow-up after resume"
        assert log.read_messages("dashboard:cron_job1") == []

    @pytest.mark.asyncio
    async def test_reopening_a_cron_transcript_returns_the_open_job_tab(
        self, tmp_path, monkeypatch
    ):
        """With the job's tab open, its History row opens that tab, not a second one."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("cron:job1", "assistant", "cron result")
        cron_line = {"origin": "cron", "linked_session_key": "cron:job1"}
        await asyncio.to_thread(log.update_metadata, "cron:job1", cron_line)
        tab = state.get_or_create_slot(name="cron-job1", linked_session_key="cron:job1")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/cron_job1/resume", json={"key": "cron_job1"})
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["key"] == "cron-job1"

        assert list(state._slots) == ["cron-job1"]
        assert state.get_slot("cron-job1") is tab

    @pytest.mark.asyncio
    async def test_a_cron_transcript_no_tab_saved_reopens_on_its_own_transcript(
        self, tmp_path, monkeypatch
    ):
        """A job's transcript whose line carries no link is bound by its file name.

        A job tab that flushed its run's rows but never saved its own line leaves no
        ``linked_session_key``; unbound, the reopened tab's saves are refused.
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("cron:0a1b2c3d", "user", "cron prompt")
        log.append("cron:0a1b2c3d", "assistant", "cron result")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/cron_0a1b2c3d/resume", json={"key": "cron_0a1b2c3d"}
            )
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["key"] == "cron-0a1b2c3d"

        slot = state.get_slot("cron-0a1b2c3d")
        assert slot.linked_session_key == "cron:0a1b2c3d"
        slot.append("user", "follow-up after resume")
        slot.drain()
        assert (
            await asyncio.to_thread(_save_slot_to_history, state, slot) is True
        ), "the resumed tab's save was refused"
        assert log.read_messages("cron:0a1b2c3d")[-1]["content"] == "follow-up after resume"
        assert log.read_messages("dashboard:cron_0a1b2c3d") == []


class TestTaskReviewTranscriptResume:
    @pytest.mark.asyncio
    async def test_a_resumed_review_transcript_saves_to_its_own_transcript(
        self, tmp_path, monkeypatch
    ):
        """A task-runner review chat reopened from History keeps saving to its own transcript.

        Unbound, the tab reads ``taskrunner_t1_chat_abc.jsonl`` but saves every new
        turn to a second ``dashboard:taskrunner_t1_chat_abc`` file, which the delete
        witness refuses, so the turns are never kept.
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("taskrunner:t1:chat:abc", "user", "review prompt")
        log.append("taskrunner:t1:chat:abc", "assistant", "review answer")
        line = {"linked_session_key": "taskrunner:t1:chat:abc"}
        await asyncio.to_thread(log.update_metadata, "taskrunner:t1:chat:abc", line)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/taskrunner_t1_chat_abc/resume",
                json={"key": "taskrunner_t1_chat_abc"},
            )
            assert resp.status == 200, await resp.text()

        slot = state.get_slot("taskrunner_t1_chat_abc")
        assert slot.linked_session_key == "taskrunner:t1:chat:abc"
        slot.append("user", "follow-up after resume")
        slot.drain()
        assert (
            await asyncio.to_thread(_save_slot_to_history, state, slot) is True
        ), "the resumed tab's save was refused"
        assert (
            log.read_messages("taskrunner:t1:chat:abc")[-1]["content"] == "follow-up after resume"
        )
        assert log.read_messages("dashboard:taskrunner_t1_chat_abc") == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["incognito", "temporary"])
    async def test_a_resumed_private_review_transcript_keeps_its_mode_on_its_session(
        self, tmp_path, monkeypatch, mode
    ):
        """The reopened tab runs on ``taskrunner:t1:chat:abc``, which no ``dashboard:`` mark names.

        Unless the transcript's mode is admitted for that key, the restricted-session
        gates let the tab's agent write what its mode refuses, and read memory when
        temporary.
        """
        from types import SimpleNamespace

        from kiro_crew.dashboard.handlers._shared_session_memory import (
            _blocks_reads_session,
            is_restricted_session_key,
        )

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path, context_builder=SimpleNamespace(_session_memory_modes={}))
        log = state.conversation_log
        log.append("taskrunner:t1:chat:abc", "user", "review prompt")
        line = {"linked_session_key": "taskrunner:t1:chat:abc", "memory_mode": mode}
        await asyncio.to_thread(log.update_metadata, "taskrunner:t1:chat:abc", line)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/taskrunner_t1_chat_abc/resume",
                json={"key": "taskrunner_t1_chat_abc"},
            )
            assert resp.status == 200, await resp.text()

        key = state.get_slot("taskrunner_t1_chat_abc").linked_session_key
        assert key == "taskrunner:t1:chat:abc"
        assert is_restricted_session_key(state, key)
        request = SimpleNamespace(headers={"X-Session-Key": key})
        assert _blocks_reads_session(state, request) is (mode == "temporary")


class TestCronRunTranscriptResume:
    """A sequence agent's or a stateless run's transcript reopens read-only.

    Its metadata line names no session, so the tab would save every reply to a
    second ``dashboard:`` file the delete witness refuses: the turn would run and
    vanish. The reopened tab shows the transcript and refuses a reply with a
    reason instead.
    """

    RUNS = [
        pytest.param("cron:0a1b2c3d:writer", id="sequence-agent"),
        pytest.param("cron:0a1b2c3d:1a2b3c4d", id="stateless-run"),
    ]

    @staticmethod
    async def _seed(state, key: str, line: dict | None = None) -> str:
        log = state.conversation_log
        log.append(key, "user", "cron prompt")
        log.append(key, "assistant", "cron result")
        await asyncio.to_thread(log.update_metadata, key, line or {"origin": "cron"})
        return log._path(key).stem

    @staticmethod
    def _rows(state, key: str) -> list[str]:
        return [m["content"] for m in state.conversation_log.read_messages(key)]

    @pytest.fixture
    def ready(self, monkeypatch):
        async def _ok(_request, **_kwargs):
            return None

        monkeypatch.setattr("kiro_crew.dashboard.chat_rewind.reject_if_kiro_unverified", _ok)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", RUNS)
    async def test_a_reopened_run_transcript_refuses_a_reply_and_writes_nothing(
        self, tmp_path, monkeypatch, ready, key
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        stem = await self._seed(state, key)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["key"] == stem
            slot = state.get_slot(stem)
            assert state.serialize_slot(slot).get("cron_run_read_only") is True
            assert slot.cron_run_read_only is True
            before = list(slot.messages)

            resp = await client.post("/api/chat", json={"slot": stem, "message": "follow-up"})
            assert resp.status == 409, await resp.text()
            assert (await resp.json())["code"] == "cron_run_read_only"

            resp = await client.post(
                f"/api/chat/slots/{stem}/rewind",
                json={"at_message_index": 0, "content": "edited"},
            )
            assert resp.status == 409, await resp.text()
            assert (await resp.json())["code"] == "cron_run_read_only"

        assert slot.messages == before
        assert slot.task is None
        assert self._rows(state, key) == ["cron prompt", "cron result"]
        assert self._rows(state, f"dashboard:{stem}") == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", RUNS)
    async def test_a_turn_on_the_reopened_tab_runs_nothing(self, tmp_path, monkeypatch, key):
        from kiro_crew.dashboard.chat_runner import _run_chat

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        stem = await self._seed(state, key)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
            assert resp.status == 200, await resp.text()
        slot = state.get_slot(stem)
        assert state.serialize_slot(slot).get("cron_run_read_only") is True
        state.broadcast_ws = MagicMock()

        await _run_chat(state, slot, "run this here")

        assert slot.messages[-1]["role"] == "error"
        assert slot.messages[-1]["meta"]["notice"] == "cron_run_read_only"
        assert any(c.args[0] == "chat_done" for c in state.broadcast_ws.call_args_list)
        assert [m["role"] for m in slot.messages] == ["user", "assistant", "error"]
        assert self._rows(state, key) == ["cron prompt", "cron result"]

    @pytest.mark.asyncio
    async def test_the_users_own_tab_named_like_a_run_stays_writable(self, tmp_path, monkeypatch):
        from unittest.mock import patch

        from kiro_crew.dashboard.chat import _save_slot_to_history

        async def _turn(_state, s, _message, **_kwargs):
            s.append("assistant", "the answer")
            s.append("done", "", "done")

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        own = "dashboard:cron_0a1b2c3d_writer"
        await self._seed(state, own, {"title": "mine"})

        with (
            patch("kiro_crew.dashboard.chat_handlers._run_chat", new=_turn),
            patch("kiro_crew.dashboard.chat_handlers._maybe_auto_title", new=AsyncMock()),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/cron_0a1b2c3d_writer/resume", json={"key": own}
                )
                assert resp.status == 200, await resp.text()
                slot = state.get_slot("cron_0a1b2c3d_writer")
                assert getattr(slot, "cron_run_read_only", False) is False
                assert state.serialize_slot(slot).get("cron_run_read_only", False) is False
                resp = await client.post(
                    "/api/chat", json={"slot": "cron_0a1b2c3d_writer", "message": "follow-up"}
                )
                assert resp.status == 200, await resp.text()
                await resp.text()

        assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True) is True
        assert self._rows(state, own)[-2:] == ["follow-up", "the answer"]

    @pytest.mark.asyncio
    async def test_a_linked_job_transcript_is_not_marked(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        line = {"origin": "cron", "linked_session_key": "cron:0b1c2d3e"}
        stem = await self._seed(state, "cron:0b1c2d3e", line)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["key"] == "cron-0b1c2d3e"

        slot = state.get_slot("cron-0b1c2d3e")
        assert getattr(slot, "cron_run_read_only", False) is False
        slot.append("user", "follow-up after resume")
        slot.drain()
        assert await asyncio.to_thread(_save_slot_to_history, state, slot) is True


# ── History key prefix handling ──


class TestHistoryKeyPrefix:
    @pytest.mark.asyncio
    async def test_no_double_dashboard_prefix(self, tmp_path, monkeypatch):
        """Slot key starting with 'dashboard:' should not get double-prefixed.

        get_or_create_slot canonicalizes slot names (strips the transport
        prefix, folds to the filename charset), so resuming a full session key
        registers the slot under the bare canonical key — the API response's
        ``key`` field is authoritative for follow-up calls.
        """
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        log.append("dashboard:chat-1", "user", "hello")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/dashboard:chat-1/resume",
                json={"key": "dashboard:chat-1"},
            )
            slot_key = (await resp.json())["key"]
            assert slot_key == "chat-1"  # canonical: prefix stripped, no fold needed
            state._slots[slot_key].append("user", "new msg")
            state._slots[slot_key].drain()
            await client.delete(f"/api/chat/slots/{slot_key}")

        # Should be saved under dashboard:chat-1, not dashboard:dashboard:chat-1
        msgs = log.read_messages("dashboard:chat-1")
        assert len(msgs) == 2
        assert log.read_messages("dashboard:dashboard:chat-1") == []


class TestHistoryKeyFor:
    """Tests for _history_key_for — canonical history key from slot key."""

    @pytest.mark.parametrize(
        "slot_key, expected",
        [
            pytest.param("dashboard:chat-1-100", "dashboard:chat-1-100", id="already_canonical"),
            pytest.param("dashboard_chat-1-100", "dashboard:chat-1-100", id="strips_single_prefix"),
            pytest.param(
                "dashboard_dashboard_chat-1-100", "dashboard:chat-1-100", id="strips_double_prefix"
            ),
            pytest.param(
                "dashboard_dashboard_dashboard_x", "dashboard:x", id="strips_triple_prefix"
            ),
            pytest.param("chat-1-100", "dashboard:chat-1-100", id="raw_key_gets_prefix"),
        ],
    )
    def test_history_key(self, slot_key: str, expected: str):
        from kiro_crew.dashboard.chat import _history_key_for

        assert _history_key_for(slot_key) == expected


class TestHistoryResumeInterruptedTurnMarker:
    """The History resume endpoint shares the startup restore's marker handling."""

    @staticmethod
    def _saved_state(tmp_path, monkeypatch, name: str, rows: list[tuple], generation: int):
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot(name)
        for row in rows:
            slot.append(*row[:3], meta=row[3] if len(row) > 3 else None)
        slot._turn_in_flight_generation = generation
        assert _save_slot_to_history(state, slot, force=True)
        del state._slots[slot.key]
        return state

    @pytest.mark.asyncio
    async def test_resume_reconciles_partial_assistant_and_tool_tail(self, tmp_path, monkeypatch):
        state = await asyncio.to_thread(
            self._saved_state,
            tmp_path,
            monkeypatch,
            "resume-interrupted",
            [
                ("user", "inspect it", "msg msg-u"),
                ("assistant", "partial result", "msg msg-a"),
                ("tool", "read complete", "tool", {"done": True}),
            ],
            generation=18,
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/resume-interrupted/resume",
                json={"key": "dashboard:resume-interrupted"},
            )
            payload = await response.json()

        assert response.status == 200
        restored = state.get_slot("resume-interrupted")
        assert restored is not None
        assert restored.to_dict()["interrupted"] is True
        assert restored.messages[-1]["meta"]["kind"] == "gateway_restart_interruption"
        # The paging cursor counts the recovered row, so the next older page
        # starts where this response's rows end.
        assert payload["total"] == 4
        assert payload["messages"][-1]["role"] == "error"
        assert payload["next_before"] == 0
        assert payload["has_more"] is False

    @pytest.mark.asyncio
    async def test_resume_preserves_a_deliberate_stop(self, tmp_path, monkeypatch):
        state = await asyncio.to_thread(
            self._saved_state,
            tmp_path,
            monkeypatch,
            "resume-stopped",
            [
                ("user", "inspect it", "msg msg-u"),
                ("system", "Stopped", json.dumps({"kind": "stop_event"})),
            ],
            generation=19,
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/resume-stopped/resume",
                json={"key": "dashboard:resume-stopped"},
            )
            payload = await response.json()

        assert response.status == 200
        restored = state.get_slot("resume-stopped")
        assert restored is not None
        assert restored.to_dict()["interrupted"] is False
        assert all(
            (m.get("meta") or {}).get("kind") != "gateway_restart_interruption"
            for m in restored.messages
        )
        assert payload["total"] == 2

    @pytest.mark.asyncio
    async def test_resume_ignores_a_malformed_boolean_marker(self, tmp_path, monkeypatch):
        state = await asyncio.to_thread(
            self._saved_state,
            tmp_path,
            monkeypatch,
            "resume-malformed",
            [("user", "hi", "msg msg-u"), ("assistant", "complete", "msg msg-a")],
            generation=0,
        )
        assert state.conversation_log is not None
        await asyncio.to_thread(
            state.conversation_log.update_metadata,
            "dashboard:resume-malformed",
            {"turn_in_flight_generation": True},
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post(
                "/api/chat/slots/resume-malformed/resume",
                json={"key": "dashboard:resume-malformed"},
            )

        assert response.status == 200
        restored = state.get_slot("resume-malformed")
        assert restored is not None
        assert restored.to_dict()["interrupted"] is False
        assert all(
            (m.get("meta") or {}).get("kind") != "gateway_restart_interruption"
            for m in restored.messages
        )

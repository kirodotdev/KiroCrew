"""Dashboard chat: the ``/api/chat`` handler — request forwarding, receipts, disconnects, stalled readers."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.state import live_choice
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

#: An app-worker slot mode, as a built-in would register it (``apps/seams.py``).
_WORKER_MODE = "some-app"


@pytest.mark.asyncio
class TestApiChatDrainOnDisconnect:
    """Cover the slot.drain() call in chat_handlers' SSE finally block."""

    async def test_sse_reader_drains_pending_on_cancel(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)

        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")

        parked = asyncio.Event()

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "partial answer", "chunk")
            # Parks until the disconnect cancels this turn. The 30 s ceiling only
            # bounds a lost run; nothing sets the event, so no test waits on it.
            await asyncio.wait_for(parked.wait(), timeout=30)

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={"message": "hello", "slot": "s1"},
                timeout=None,
            )
            line = b""
            async for chunk in resp.content.iter_any():
                line += chunk
                if b"partial answer" in line:
                    break

            resp.close()
            # The SSE handler's finally block drains after the close and sets no
            # signal to await, so poll the drained state the asserts below check.
            await async_wait_until(
                lambda: slot._pending == [] and slot._has_reader is False,
                describe=lambda: f"_pending={slot._pending!r} _has_reader={slot._has_reader!r}",
            )

        assert slot._pending == []
        assert slot._has_reader is False


@pytest.mark.asyncio
class TestApiChatMemoryModeForwarding:
    """api_chat propagates body.memory_mode to auto-created slot.

    AgentRock skill dispatch sends `memory_mode: "temporary"` so one-shot
    skill invocations don't bleed into the user's persistent memory. The
    chat endpoint must honor this on the auto-create path because
    AgentRock does not pre-create the slot via /api/chat/slots.
    """

    async def test_temporary_memory_mode_propagates_to_new_slot(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "ack", "chunk")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={
                    "message": "hello",
                    "slot": "agentrock-skill-1",
                    "memory_mode": "temporary",
                },
                timeout=None,
            )
            async for _chunk in resp.content.iter_any():
                break  # only need to drive slot creation
            resp.close()
            # The closed request's handler sets no signal before it creates the
            # slot, so poll until the auto-created slot appears.
            await async_wait_until(
                lambda: state._slots.get("agentrock-skill-1") is not None,
                describe=lambda: f"slots={list(state._slots)}",
            )

        slot = state._slots.get("agentrock-skill-1")
        assert slot is not None
        assert slot.memory_mode == "temporary"

    async def test_missing_memory_mode_defaults_to_persistent(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "ack", "chunk")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={"message": "hello", "slot": "default-slot"},
                timeout=None,
            )
            async for _chunk in resp.content.iter_any():
                break
            resp.close()
            # The closed request's handler sets no signal before it creates the
            # slot, so poll until the auto-created slot appears.
            await async_wait_until(
                lambda: state._slots.get("default-slot") is not None,
                describe=lambda: f"slots={list(state._slots)}",
            )

        slot = state._slots.get("default-slot")
        assert slot is not None
        assert slot.memory_mode == "persistent"

    async def test_invalid_memory_mode_is_dropped(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "ack", "chunk")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={
                    "message": "hello",
                    "slot": "garbage-mode-slot",
                    "memory_mode": "garbage",
                },
                timeout=None,
            )
            async for _chunk in resp.content.iter_any():
                break
            resp.close()
            # The closed request's handler sets no signal before it creates the
            # slot, so poll until the auto-created slot appears.
            await async_wait_until(
                lambda: state._slots.get("garbage-mode-slot") is not None,
                describe=lambda: f"slots={list(state._slots)}",
            )

        slot = state._slots.get("garbage-mode-slot")
        assert slot is not None
        assert slot.memory_mode == "persistent"

    async def test_mismatched_memory_mode_on_existing_slot_returns_409(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock

        mock_sel = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: mock_sel)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        # Pre-create a persistent slot
        state.get_or_create_slot("locked", memory_mode="persistent")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={
                    "message": "hello",
                    "slot": "locked",
                    "memory_mode": "temporary",
                },
                timeout=None,
            )
            assert resp.status == 409
            data = await resp.json()
            assert "memory_mode" in data["error"]

        # SEL audit event for the denial
        denied_calls = [
            c for c in mock_sel.log_api_access.call_args_list if c[1].get("outcome") == "denied"
        ]
        assert len(denied_calls) == 1
        kw = denied_calls[0][1]
        assert kw["operation"] == "chat_send"
        assert kw["source"] == "memory_mode_mismatch"
        assert "slot=locked" in kw["resources"]


@pytest.mark.asyncio
class TestApiChatModeForwarding:
    """api_chat propagates a validated body.mode to the auto-created slot.

    After a restart an app's next send() recreates its worker slot here; with mode=""
    the worker session would leak into the user's chat list.
    """

    async def _post_chat(self, state, body):
        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "ack", "chunk")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
            mp.setattr("kiro_crew.dashboard.chat_handlers._CREATABLE_MODES", ("", _WORKER_MODE))
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat", json=body, timeout=None)
                assert resp.status == 200
                async for _chunk in resp.content.iter_any():
                    break  # only need to drive slot creation
                resp.close()
                await asyncio.sleep(0.05)

    async def test_app_worker_mode_propagates_to_new_slot(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        await self._post_chat(
            state,
            {
                "message": "work on this",
                "slot": "worker-12345",
                "memory_mode": "temporary",
                "mode": _WORKER_MODE,
            },
        )

        slot = state._slots.get("worker-12345")
        assert slot is not None
        assert slot.mode == _WORKER_MODE
        # The leak this guards against: the sidebar allowlist admits the plain
        # "" surface — the recreated worker must not serialize it.
        assert slot.mode != ""

    @pytest.mark.parametrize(
        ("slot_key", "mode"),
        [
            pytest.param("bogus-mode-slot", "not-a-mode", id="bogus_mode"),
            pytest.param("nonstring-mode-slot", 42, id="non_string_mode"),
        ],
    )
    async def test_invalid_mode_is_dropped(self, tmp_path, monkeypatch, slot_key, mode):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        await self._post_chat(
            state,
            {"message": "hello", "slot": slot_key, "mode": mode},
        )

        slot = state._slots.get(slot_key)
        assert slot is not None
        assert slot.mode == ""

    async def test_retired_crew_mode_is_dropped(self, tmp_path, monkeypatch):
        """Crew Mode retired: a caller still sending ``mode: "crew"`` (an old
        client, a saved script) gets an ordinary slot, not an error — the mode
        is absent from ``_CREATABLE_MODES``, so it is dropped like any other
        unknown value."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        await self._post_chat(
            state,
            {"message": "hello", "slot": "old-crew-client", "mode": "crew"},
        )

        slot = state._slots.get("old-crew-client")
        assert slot is not None, "slot should still be created, just as plain chat"
        assert slot.mode == ""

    async def test_mode_ignored_for_existing_slot(self, tmp_path, monkeypatch):
        """Repeating mode on send() must be safe when the slot survived: an
        existing slot keeps its stored mode and no error is raised."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.get_or_create_slot("worker-alive", mode=_WORKER_MODE, memory_mode="temporary")

        await self._post_chat(
            state,
            {
                "message": "hello again",
                "slot": "worker-alive",
                "memory_mode": "temporary",
                "mode": _WORKER_MODE,
            },
        )

        slot = state._slots.get("worker-alive")
        assert slot is not None
        assert slot.mode == _WORKER_MODE


@pytest.mark.asyncio
class TestApiChatNoBrowseMarker:
    """Browse is gated by tool AVAILABILITY, not a per-message marker: the chat
    handler injects nothing into the user message, and the agent itself decides
    whether to operate a browser or read with web_fetch. This pins that the
    persisted message is verbatim (no `[BROWSE]` prefix), regardless of any legacy
    `browse` field a client might still send."""

    async def _send(self, tmp_path, monkeypatch, *, body_extra: dict):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            assert _directive_user_origin is True
            sl.append("chunk", "ack", "chunk")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        slot_key = body_extra.get("slot", "browse-slot")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat",
                json={"message": "look at example.com", **body_extra},
                timeout=None,
            )
            async for _chunk in resp.content.iter_any():
                break
            resp.close()
            await asyncio.sleep(0.05)
        return state._slots.get(slot_key)

    async def test_message_is_never_marked(self, tmp_path, monkeypatch):
        slot = await self._send(tmp_path, monkeypatch, body_extra={"slot": "plain-slot"})
        assert slot is not None
        user_msgs = [m for m in slot.messages if m.get("role") == "user"]
        assert user_msgs and user_msgs[-1]["content"] == "look at example.com"

    async def test_legacy_browse_field_is_ignored(self, tmp_path, monkeypatch):
        # A client that still sends the old `browse` field must not change the
        # stored message: the marker mechanism is gone entirely.
        slot = await self._send(
            tmp_path, monkeypatch, body_extra={"slot": "legacy-slot", "browse": True}
        )
        assert slot is not None
        user_msgs = [m for m in slot.messages if m.get("role") == "user"]
        assert user_msgs and not user_msgs[-1]["content"].startswith("[BROWSE]")


# ── Agent passing via /api/chat (AgentRock integration) ──


class TestApiChatAgentPassing:
    @pytest.mark.asyncio
    async def test_agent_set_on_new_slot(self, tmp_path, monkeypatch):
        from kiro_crew.config import loader

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "agentrock--my-aim-agent.json").write_text(
            json.dumps({"name": "my-aim-agent"}), encoding="utf-8"
        )
        monkeypatch.setattr(loader, "kiro_agents_dir", lambda: agents_dir)
        monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset())
        monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", False)
        await asyncio.to_thread(loader.refresh_materialized_agents)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={"message": "hello", "slot": "agentrock-my-skill", "agent": "my-aim-agent"},
            )
            data = await resp.json()
            assert resp.status == 200, data
            assert data["ok"] is True
            assert state._slots["agentrock-my-skill"].agent == "my-aim-agent"

    @pytest.mark.asyncio
    async def test_agent_mismatch_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("slot-x")
        slot.agent = "agent-a"
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={"message": "hello", "slot": "slot-x", "agent": "agent-b"},
            )
            assert resp.status == 409

    @pytest.mark.asyncio
    async def test_empty_agent_on_agent_slot_allowed(self, tmp_path, monkeypatch):
        """Follow-up message with no agent on an agent-bound slot must not 409."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("slot-y")
        slot.agent = "agent-a"
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={"message": "follow-up", "slot": "slot-y", "agent": ""},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True

    @pytest.mark.asyncio
    async def test_invalid_agent_name_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        from unittest.mock import patch

        state = _make_state(tmp_path)
        with patch("kiro_crew.dashboard.chat_handlers._emit_agent_assignment") as mock_emit:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat?ws=1",
                    json={"message": "hello", "slot": "s1", "agent": "../evil"},
                )
            assert resp.status == 400
            mock_emit.assert_called_once_with("s1", "../evil", outcome="denied_invalid")

    @pytest.mark.asyncio
    async def test_credential_shaped_invalid_agent_is_redacted_in_sel(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        from unittest.mock import MagicMock, patch

        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("member-dr-eggbot", agent="dr. eggbot", mode="member")
        unsafe = "crew password=shortvalue"
        audit = MagicMock()
        with patch("kiro_crew.dashboard.chat_utils.sel", return_value=audit):
            async with TestClient(TestServer(_make_app(state))) as client:
                response = await client.post(
                    "/api/chat?ws=1",
                    json={"message": "hello", "slot": slot.key, "agent": unsafe},
                )

        assert response.status == 400
        event = audit.log.call_args.args[0]
        assert event.agent == "crew password=[REDACTED]"
        assert unsafe not in event.agent

    @pytest.mark.asyncio
    async def test_non_string_agent_logs_actual_value(self, tmp_path, monkeypatch):
        """Fix for Post 22: str(agent) preserves malicious input in audit trail."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        from unittest.mock import patch

        state = _make_state(tmp_path)
        with patch("kiro_crew.dashboard.chat_handlers._emit_agent_assignment") as mock_emit:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat?ws=1",
                    json={"message": "hello", "slot": "s1", "agent": 123},
                )
            assert resp.status == 400
            mock_emit.assert_called_once_with("s1", "123", outcome="denied_invalid")

    @pytest.mark.asyncio
    async def test_no_agent_no_emit(self, tmp_path, monkeypatch):
        """Fix for Post 23: no SEL event when no agent involved (reduces audit noise)."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        from unittest.mock import patch

        state = _make_state(tmp_path)
        with patch("kiro_crew.dashboard.chat_handlers._emit_agent_assignment") as mock_emit:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat?ws=1",
                    json={"message": "hi", "slot": "no-agent-slot"},
                )
            assert resp.status == 200
            mock_emit.assert_not_called()

    @pytest.mark.asyncio
    async def test_sel_event_on_running_slot_rejection(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        from unittest.mock import MagicMock, patch

        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("slot-r")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task
        with patch("kiro_crew.dashboard.chat_handlers._emit_agent_assignment") as mock_emit:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat?ws=1",
                    json={"message": "hi", "slot": "slot-r", "agent": "new-agent"},
                )
                assert resp.status == 409
            mock_emit.assert_called_once_with("slot-r", "new-agent", outcome="denied_running")


class TestApiChatSendReceiptMid:
    """The immediate-dispatch receipt carries the user row's server-minted `mid`.

    Correlated dashboard sends also echo the row before their reply starts.
    The receipt and echo must agree on identity regardless of arrival order.
    """

    @pytest.mark.asyncio
    async def test_idle_steer_echoes_user_before_the_reply(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("echo-slot")
        echoed: list[dict] = []
        broadcast_ws = state.broadcast_ws

        def record_echo(kind, data):
            if kind == "chat_message":
                echoed.append(data)
            broadcast_ws(kind, data)

        monkeypatch.setattr(state, "broadcast_ws", record_echo)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            # The frontend can see this turn's first chunk before the HTTP
            # receipt. Its user row must already be on the ordered event stream.
            assert [(row["slot"], row["role"]) for row in echoed] == [("echo-slot", "user")]
            sl.append("assistant", "reply")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={
                    "message": "pasted\ttable\r\n1\t42",
                    "slot": "echo-slot",
                    "steer": True,
                    "meta": {"sendId": "s-echo", "pastes": [{"seq": 1, "content": "table"}]},
                },
            )
            assert resp.status == 200
            receipt = await resp.json()
            await slot.task

        assert len(echoed) == 1
        assert [row["role"] for row in slot.messages] == ["user", "assistant"]
        user = echoed[0]
        assert user["content"] == "pasted\ttable\r\n1\t42"
        assert user["meta"]["sendId"] == "s-echo"
        assert user["meta"]["mid"] == receipt["mid"]
        assert user["meta"]["pastes"][0]["content"] == "table"

    @pytest.mark.asyncio
    async def test_immediate_dispatch_receipt_carries_the_user_row_mid(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)

        async def fake_run_chat(
            st,
            sl,
            msg,
            *,
            _directive_user_origin,
            _directive_owner_origin=False,
            _directive_direct_owner=False,
            _from_composer=False,
            _directive_teammate_origin=False,
            _current_message=None,
        ):
            sl.append("chunk", "ack", "chunk")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={"message": "hello", "slot": "mid-slot"},
            )
            assert resp.status == 200
            data = await resp.json()

        assert data["ok"] is True
        # The receipt id must be the SAME id stamped on the appended user row —
        # that is the identity the client stamps on the optimistic bubble and
        # the pin endpoint keys on.
        slot = state._slots["mid-slot"]
        user_rows = [m for m in slot.messages if m["role"] == "user"]
        assert user_rows, "the send must have appended a user row"
        row_mid = user_rows[-1]["meta"]["mid"]
        assert row_mid
        assert data["mid"] == row_mid

    @pytest.mark.asyncio
    async def test_queued_send_receipt_carries_no_mid(self, tmp_path, monkeypatch):
        """A busy slot queues the message and broadcasts its own queue card; the
        optimistic bubble is not this row's receipt, so no `mid` is returned
        (mirrors `confirmedDelivered`, which excludes a queued acceptance)."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("busy-slot")
        mock_task = MagicMock()
        mock_task.done.return_value = False
        slot.task = mock_task  # slot.running is True → the busy/queue branch

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={"message": "queue me", "slot": "busy-slot"},
            )
            assert resp.status == 200
            data = await resp.json()

        assert data["queued"] is True
        assert "mid" not in data


@pytest.mark.asyncio
class TestApiChatAnswersAWait:
    """``answers`` names the wait a card outside the chat (the bell) shows. Once another window answered it, the send is refused with ``wait_over``
    instead of reaching what the chat asks next."""

    @staticmethod
    def _asking(tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)

        async def fake_run_chat(st, sl, msg, **_kw):
            sl.append("assistant", "On it.\n\n[OPTIONS: Ship it | Wait]", "msg msg-a")

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("asks")
        slot.append("user", "Fix the build", "msg msg-u")
        slot.append("assistant", "Two ways.\n\n[OPTIONS: Rerun | Leave it]", "msg msg-a")
        return state, slot

    @staticmethod
    def _said(slot):
        return [m["content"] for m in slot.messages if m["role"] == "user"]

    async def test_a_choice_answered_in_another_window_is_not_given_to_the_next_question(
        self, tmp_path, monkeypatch
    ):
        state, slot = self._asking(tmp_path, monkeypatch)
        first = live_choice(slot)
        assert first
        async with TestClient(TestServer(_make_app(state))) as client:

            async def _answer(message: str, **extra):
                body = {"message": message, "slot": "asks", **extra}
                return await client.post("/api/chat?ws=1", json=body)

            resp = await _answer("Rerun", answers=first)
            assert resp.status == 200, await resp.text()
            await async_wait_until(lambda: not slot.running and live_choice(slot) != first)
            assert live_choice(slot), "the chat asks its next question"

            # The other window still shows the first card.
            resp = await _answer("Leave it", answers=first)
            assert resp.status == 409
            assert (await resp.json())["code"] == "wait_over"
            assert self._said(slot) == ["Fix the build", "Rerun"]
            assert not slot._queue

            # A send that names no wait is the person typing in the chat: not compared.
            resp = await _answer("Leave it")
            assert resp.status == 200, await resp.text()
            await async_wait_until(lambda: not slot.running)
        assert self._said(slot) == ["Fix the build", "Rerun", "Leave it"]

    @pytest.mark.parametrize("max_age, status", [(3600, 200), (-1, 409)])
    async def test_a_choice_the_slot_list_no_longer_counts_as_waiting_is_refused(
        self, tmp_path, monkeypatch, max_age, status
    ):
        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        monkeypatch.setattr(
            "kiro_crew.dashboard.slot_projection.OPTIONS_WAITING_MAX_AGE_SECS", max_age
        )
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "Rerun", "slot": "asks", "answers": choice}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert resp.status == status, await resp.text()
            await async_wait_until(lambda: not slot.running)

    async def test_a_choice_whose_regeneration_failed_takes_no_answer(self, tmp_path, monkeypatch):
        """The slot list offers no choice in a chat whose last turn was interrupted, though
        the reply it was to replace is still the last one."""
        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        slot.append("error", "The model did not answer.", "msg msg-err")
        assert live_choice(slot) == choice
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "Rerun", "slot": "asks", "answers": choice}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        assert self._said(slot) == ["Fix the build"]

    @pytest.mark.parametrize("answers", ["", 7, ["x"], {"ts": "1"}, "card-gone"], ids=repr)
    async def test_an_answer_that_names_no_open_wait_is_refused(
        self, tmp_path, monkeypatch, answers
    ):
        state, slot = self._asking(tmp_path, monkeypatch)
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "Rerun", "slot": "asks", "answers": answers}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        assert self._said(slot) == ["Fix the build"]

    @pytest.mark.parametrize(("blocking", "status"), [(False, 200), (True, 409)])
    async def test_a_question_card_answered_by_a_message_is_named_by_its_id(
        self, tmp_path, monkeypatch, blocking, status
    ):
        """A blocking card is answered on its own route, never by a message."""
        state, slot = self._asking(tmp_path, monkeypatch)
        slot._question_pending = {
            "card-1": {"blocking": blocking, "questions": [{"question": "?"}]}
        }
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "?: yes", "slot": "asks", "answers": "card-1"}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert resp.status == status, await resp.text()
            assert ("card-1" in slot._question_pending) is blocking
            await async_wait_until(lambda: not slot.running)

    async def test_a_card_whose_answer_is_steered_takes_no_second_answer(
        self, tmp_path, monkeypatch
    ):
        """An answer steered into the running turn is no row until the turn reads it."""
        from kiro_crew.dashboard.chat_delivery import STEER_STEERED

        state, slot = self._asking(tmp_path, monkeypatch)
        slot._question_pending = {"card-1": {"blocking": False, "questions": [{"question": "?"}]}}
        steered: list[str] = []

        async def _steer(_state, _slot, message, **_kw):
            steered.append(message)
            return STEER_STEERED

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.steer_into_running_turn", _steer)
        turn = asyncio.create_task(asyncio.Event().wait())
        slot.task = turn
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                answers = []
                for message in ("?: yes", "?: no"):
                    body = {"message": message, "slot": "asks", "answers": "card-1", "steer": True}
                    resp = await client.post("/api/chat?ws=1", json=body)
                    answers.append((resp.status, (await resp.json()).get("code")))
        finally:
            slot.task = None
            turn.cancel()
        assert answers == [(200, None), (409, "wait_over")]
        assert steered == ["?: yes"]

    @pytest.mark.parametrize("taken", ["steering", "retired"])
    async def test_a_card_answered_while_the_steer_is_decided_takes_no_second_answer(
        self, tmp_path, monkeypatch, taken
    ):
        """Whether to steer is asked of a model, and an embedded chat can answer meanwhile."""
        state, slot = self._asking(tmp_path, monkeypatch)
        slot._question_pending = {"card-1": {"blocking": False, "questions": [{"question": "?"}]}}
        steered: list[str] = []

        async def _decide(_slot, _message):
            if taken == "steering":
                slot._native_steer_in_flight = {"card-1"}
            else:
                slot._question_pending = {}
            return False, None

        async def _steer(_state, _slot, message, **_kw):
            steered.append(message)
            return "steered"

        handlers = "kiro_crew.dashboard.chat_handlers"
        monkeypatch.setattr(f"{handlers}.decided_message_handling", _decide)
        monkeypatch.setattr(f"{handlers}.steer_into_running_turn", _steer)
        turn = asyncio.create_task(asyncio.Event().wait())
        slot.task = turn
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                body = {"message": "?: no", "slot": "asks", "answers": "card-1", "steer": "auto"}
                resp = await client.post("/api/chat?ws=1", json=body)
                assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        finally:
            slot.task = None
            turn.cancel()
        assert steered == [] and not slot._queue

    @pytest.mark.parametrize("first", ["bell", "embed"])
    async def test_a_card_takes_no_second_answer_while_the_first_is_steered(
        self, tmp_path, monkeypatch, first
    ):
        """The card is retired once the steer landed; until then the answer holds it."""
        from kiro_crew.dashboard.chat_delivery import STEER_STEERED
        from kiro_crew.dashboard.handlers.slot_question import _reserve_native_steer
        from kiro_crew.shared_crew import send_race

        state, slot = self._asking(tmp_path, monkeypatch)
        # The second answer gives up at once: the first is held until it has.
        send_race.send_race_for(state)._settle_wait = 0
        slot._question_pending = {"card-1": {"blocking": False, "questions": [{"question": "?"}]}}
        landed = asyncio.Event()
        steered: list[str] = []

        async def _steer(_state, _slot, message, **_kw):
            steered.append(message)
            await await_until(landed, what="the first answer lands")
            return STEER_STEERED

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.steer_into_running_turn", _steer)
        turn = asyncio.create_task(asyncio.Event().wait())
        slot.task = turn
        try:
            async with TestClient(TestServer(_make_app(state))) as client:

                async def _answer(message: str):
                    body = {"message": message, "slot": "asks", "answers": "card-1", "steer": True}
                    resp = await client.post("/api/chat?ws=1", json=body)
                    return resp.status, (await resp.json()).get("code")

                if first == "embed":
                    landed.set()
                    assert _reserve_native_steer(slot, "card-1")
                    assert await _answer("?: no") == (409, "wait_over")
                    assert steered == []
                    return
                one = asyncio.create_task(_answer("?: yes"))
                await async_wait_until(lambda: steered == ["?: yes"])
                # The bell of a second window, then the embed's own route.
                assert (await _answer("?: no"))[0] == 409
                assert not _reserve_native_steer(slot, "card-1")
                landed.set()
                assert await one == (200, None)
        finally:
            slot.task = None
            turn.cancel()
        assert steered == ["?: yes"]
        assert not slot._native_steer_in_flight and not slot._question_pending

    async def test_an_answer_to_a_chat_that_closes_meanwhile_adds_no_row(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.shared_crew import admission_entry

        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        real = admission_entry.admit_chat_turn

        async def _closes_meanwhile(*args, **kwargs):
            slot._closing += 1
            return await real(*args, **kwargs)

        monkeypatch.setattr(admission_entry, "admit_chat_turn", _closes_meanwhile)
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "Rerun", "slot": "asks", "answers": choice}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        assert self._said(slot) == ["Fix the build"]

    async def test_a_choice_whose_answer_is_queued_takes_no_second_answer(
        self, tmp_path, monkeypatch
    ):
        """A paused chat queues the answer, so it adds no row the choice would end with."""
        from kiro_crew.dashboard.chat_runner import _drain_parked_queues

        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        paused = True
        monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: paused)
        async with TestClient(TestServer(_make_app(state))) as client:

            async def _answer(message: str, **extra):
                body = {"message": message, "slot": "asks", **extra}
                resp = await client.post("/api/chat?ws=1", json=body)
                return resp.status, await resp.json()

            status, first = await _answer("Rerun", answers=choice)
            assert (status, first.get("queued")) == (200, True)
            status, second = await _answer("Leave it", answers=choice)
            assert (status, second["code"]) == (409, "wait_over")
            assert [entry["content"] for entry in slot._queue] == ["Rerun"]

            # Typed in the chat, a message names no wait and queues behind the answer.
            status, typed = await _answer("And tell me why")
            assert status == 200

            # While any message is queued the chat offers no choice; with none it does again.
            assert slot.queue_remove_by_id(first["queue_id"]) is not None
            status, second = await _answer("Leave it", answers=choice)
            assert (status, second["code"]) == (409, "wait_over")
            assert slot.queue_remove_by_id(typed["queue_id"]) is not None
            assert (await _answer("Leave it", answers=choice))[0] == 200
            assert [entry["content"] for entry in slot._queue] == ["Leave it"]

            paused = False
            await _drain_parked_queues(state, ["asks"])
            await async_wait_until(lambda: not slot._queue and not slot.running)
        assert "Leave it" in self._said(slot)[-1]

    @pytest.mark.parametrize("busy", ["turn", "linked"])
    async def test_a_choice_takes_no_answer_while_a_turn_runs(self, tmp_path, monkeypatch, busy):
        """A regeneration keeps the reply it replaces, and its choice, until it is done."""
        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        turn = asyncio.create_task(asyncio.Event().wait())
        if busy == "turn":
            slot.task = turn
        else:
            slot.linked_session_key = "slack:1.2"
            slot._linked_session_busy = lambda _key: True
        try:
            assert live_choice(slot) == choice
            async with TestClient(TestServer(_make_app(state))) as client:
                body = {"message": "Rerun", "slot": "asks", "answers": choice}
                resp = await client.post("/api/chat?ws=1", json=body)
                assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        finally:
            slot.task = None
            turn.cancel()
        assert self._said(slot) == ["Fix the build"]
        assert not slot._queue

    @pytest.mark.parametrize("responsive", [False, True], ids=["queue", "responsive"])
    async def test_a_card_is_retired_when_its_answer_is_queued(
        self, tmp_path, monkeypatch, responsive
    ):
        """The window that answered may be gone before it dismisses the card. Taking the
        answer back returns its text and does not ask the question again."""
        from kiro_crew.dashboard import responsive_chat
        from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_cancel

        state, slot = self._asking(tmp_path, monkeypatch)
        questions = [{"question": "Which scope?", "options": [{"label": "All"}, {"label": "One"}]}]
        await state.post_question_card("asks", questions)
        (card_id,) = slot._question_pending
        app = _make_app(state)
        app.router.add_delete("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_cancel)
        if responsive:
            monkeypatch.setattr(responsive_chat, "eligible", lambda *_a, **_kw: True)
            slot._stopping = True
        else:
            monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: True)
        async with TestClient(TestServer(app)) as client:
            body = {"message": "Which scope?: All", "slot": "asks", "answers": card_id}
            body["responsive"] = responsive
            sent = await (await client.post("/api/chat?ws=1", json=body)).json()
            assert sent["queued"] is True
            assert ("responsive" in sent) is responsive
            assert not slot._question_pending
            second = await client.post("/api/chat?ws=1", json={**body, "message": "?: One"})
            assert (second.status, (await second.json())["code"]) == (409, "wait_over")
            resp = await client.delete(f"/api/chat/slots/asks/queue/{sent['queue_id']}")
            assert (await resp.json())["content"] == "Which scope?: All"
        assert not slot._queue and not slot._question_pending

    async def test_an_answer_to_a_closed_chat_opens_none(self, tmp_path, monkeypatch):
        state, _slot = self._asking(tmp_path, monkeypatch)
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "Rerun", "slot": "closed-chat", "answers": "1.0"}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        assert "closed-chat" not in state._slots

    @pytest.mark.parametrize("queued", [True, False], ids=["queued", "turn"])
    async def test_a_card_dismissed_while_its_answer_is_admitted_takes_no_answer(
        self, tmp_path, monkeypatch, queued
    ):
        from kiro_crew.shared_crew import admission_entry

        state, slot = self._asking(tmp_path, monkeypatch)
        slot._question_pending = {"card-1": {"blocking": False, "questions": [{"question": "?"}]}}
        monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: queued)
        name = "admit_queued_send" if queued else "admit_chat_turn"
        real = getattr(admission_entry, name)

        async def _dismissed_meanwhile(*args, **kwargs):
            slot._question_pending.clear()
            return await real(*args, **kwargs)

        monkeypatch.setattr(admission_entry, name, _dismissed_meanwhile)
        async with TestClient(TestServer(_make_app(state))) as client:
            body = {"message": "?: yes", "slot": "asks", "answers": "card-1"}
            resp = await client.post("/api/chat?ws=1", json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "wait_over")
        assert self._said(slot) == ["Fix the build"]
        assert not slot._queue and not slot.running and not slot._turn_admission_reserved

    async def test_a_choice_is_not_answered_over_a_message_the_chat_has_queued(
        self, tmp_path, monkeypatch
    ):
        """A chip in the chat sends its label alone, and any other text may answer too. A
        question card stays open beside them: no queued message names it."""
        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        slot._question_pending = {"card-1": {"blocking": False, "questions": [{"question": "?"}]}}
        monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: True)
        async with TestClient(TestServer(_make_app(state))) as client:

            async def _status(message: str, **extra):
                body = {"message": message, "slot": "asks", **extra}
                return (await client.post("/api/chat?ws=1", json=body)).status

            assert await _status("Rerun") == 200
            assert await _status("Leave it", answers=choice) == 409
            assert await _status("?: yes", answers="card-1") == 200
            assert await _status("?: no", answers="card-1") == 409
        assert [entry["content"] for entry in slot._queue] == ["Rerun", "?: yes"]

    @pytest.mark.parametrize("lands", [True, False])
    async def test_a_choice_takes_one_answer_while_another_is_being_accepted(
        self, tmp_path, monkeypatch, lands
    ):
        """Two windows answer together: the second waits for the first, and is taken only
        when that one was not."""
        from kiro_crew.shared_crew import admission_entry, send_race

        state, slot = self._asking(tmp_path, monkeypatch)
        choice = live_choice(slot)
        reached, release = asyncio.Event(), asyncio.Event()
        real_replay = admission_entry.chat_replay

        async def _held_replay(request, **kwargs):
            if not reached.is_set():
                reached.set()
                await await_until(release, what="the first answer is let through")
                if not lands:
                    raise RuntimeError("the first answer fails")
            return await real_replay(request, **kwargs)

        monkeypatch.setattr(admission_entry, "chat_replay", _held_replay)
        async with TestClient(TestServer(_make_app(state))) as client:

            async def _answer(message: str):
                body = {"message": message, "slot": "asks", "answers": choice}
                resp = await client.post("/api/chat?ws=1", json=body)
                return resp.status

            first = asyncio.create_task(_answer("Rerun"))
            await await_until(reached, what="the first answer is being accepted")
            second = asyncio.create_task(_answer("Leave it"))
            pending = send_race.send_race_for(state)._session("asks").pending
            await until_parked(pending.settled)
            release.set()
            assert await await_until(first, what="the first answer") == (200 if lands else 500)
            assert await await_until(second, what="the second answer") == (409 if lands else 200)
            await async_wait_until(lambda: not slot.running)
        assert self._said(slot) == ["Fix the build", "Rerun" if lands else "Leave it"]


def _long_turn(n_chunks: int, finished: asyncio.Event):
    """A turn that streams *n_chunks* rows of about 1 KB through the real ``append``."""

    async def fake_run_chat(
        st,
        sl,
        msg,
        *,
        _directive_user_origin,
        _directive_owner_origin=False,
        _directive_direct_owner=False,
        _from_composer=False,
        _directive_teammate_origin=False,
        _current_message=None,
    ):
        for i in range(n_chunks):
            sl.append("chunk", f"{i:06d}" + "x" * 1024, "chunk")
            if i % 16 == 0:
                await asyncio.sleep(0)
        sl.append("assistant", "final answer", "msg")
        sl.purge_chunks()  # the runner's turn end
        sl.append("done", "", "done")
        finished.set()

    return fake_run_chat


async def _post_and_never_read(client, slot_key: str):
    """A client that sends a whole ``POST /api/chat`` and then never reads its socket."""
    import socket

    host, port = client.server.host, client.server.port
    loop = asyncio.get_running_loop()
    raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    raw.setblocking(False)
    await loop.sock_connect(raw, (host, port))
    body = json.dumps({"message": "hello", "slot": slot_key}).encode()
    head = (
        f"POST /api/chat HTTP/1.1\r\nHost: {host}:{port}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    ).encode()
    await loop.sock_sendall(raw, head + body)
    return raw


@pytest.mark.asyncio
class TestApiChatStalledReader:
    """An SSE reader that stops reading is cut off, so it stops holding its slot."""

    async def test_a_stalled_reader_is_cut_off_and_releases_the_slot(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._SSE_WRITE_DEADLINE_SECS", 0.5, raising=False
        )
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        broadcast: list[str] = []
        slot._on_message = lambda _key, msg: broadcast.append(str(msg.get("content", "")))
        finished = asyncio.Event()
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._run_chat", _long_turn(8000, finished)
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            raw = await _post_and_never_read(client, "s1")
            try:
                await asyncio.wait_for(finished.wait(), 60)
                await async_wait_until(  # the write deadline cuts the stalled reader off
                    lambda: slot._pending_consumers == 0,
                    describe=lambda: f"pending_consumers={slot._pending_consumers}",
                )
                consumers, reader = slot._pending_consumers, slot._has_reader
                held = [m for m in slot._pending if m.get("role") == "chunk"]
                # A row from outside the turn, as a cron or sub-agent notice adds one.
                slot.append("assistant", "a later notice", "msg")
                # The next turn on the slot, sent from a dashboard tab.
                finished.clear()
                sent = await client.post("/api/chat?ws=1", json={"message": "again", "slot": "s1"})
                assert (await sent.json())["ok"] is True
                await asyncio.wait_for(finished.wait(), 60)
                held_next = [m for m in slot._pending if m.get("role") == "chunk"]
            finally:
                raw.close()

        noticed = "a later notice" in broadcast
        assert (consumers, reader, len(held), noticed, len(held_next)) == (0, False, 0, True, 0), (
            f"a stalled SSE reader still holds its slot after the turn: "
            f"pending_consumers={consumers}, _has_reader={reader}, {len(held)} chunk rows "
            f"({sum(len(m['content']) for m in held)} bytes) held, a later row broadcast to other "
            f"tabs={noticed}; after the next turn {len(held_next)} chunk rows "
            f"({sum(len(m['content']) for m in held_next)} bytes) stay held"
        )

    async def test_a_reading_client_gets_the_whole_turn(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        finished = asyncio.Event()
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._run_chat", _long_turn(8000, finished)
        )

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat", json={"message": "hello", "slot": "s1"}, timeout=None
            )
            body = await resp.read()
            await asyncio.wait_for(finished.wait(), 60)

        assert body.endswith(b"data: [DONE]\n\n")
        assert all(f"{i:06d}x".encode() in body for i in (0, 3999, 7999))
        assert slot._pending_consumers == 0 and slot._has_reader is False
        assert not [m for m in slot._pending if m.get("role") == "chunk"]

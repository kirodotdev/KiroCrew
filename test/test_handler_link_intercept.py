"""Tests for handler.py: !link-to-dashboard command and linked thread intercept."""

from __future__ import annotations

from unittest.mock import ANY, AsyncMock, MagicMock, PropertyMock, patch

import pytest

from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.sel import sel


def _intercept_audit() -> list[tuple[str, str, str]]:
    """(outcome, user, slot or reason) of each linked-thread row in the real SEL, oldest first."""
    rows = [e for e in sel().recent() if e["operation"] == "linked_thread_intercept"]
    out = []
    for e in reversed(rows):
        meta = e["metadata"]
        out.append((e["outcome"], meta["user_id"], meta.get("slot") or meta.get("reason", "")))
    return out


def _make_slack():
    """Create a fully async-mocked Slack client."""
    slack = MagicMock()
    slack.post_message = AsyncMock()
    slack.post_blocks = AsyncMock()
    return slack


# ── !link-to-dashboard command tests ──


class TestLinkToDashboardCommand:
    """Cover handler.py lines 994-1011."""

    @pytest.mark.asyncio
    async def test_no_dashboard_state(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        with (
            patch.object(handler, "_dashboard_state", None),
            patch.object(handler, "is_allowed_user", return_value=True),
        ):
            result = await handler._handle_slash_command(
                "!link-to-dashboard",
                slack,
                MagicMock(),
                "C1",
                "t1",
                "msg1",
                "t1",
                "U1",
            )
        assert result == ""
        assert any("not available" in str(c).lower() for c in slack.post_message.call_args_list)

    @pytest.mark.asyncio
    async def test_not_in_thread(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds = MagicMock()
        ds.get_or_create_slot = MagicMock()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
        ):
            result = await handler._handle_slash_command(
                "!link-to-dashboard",
                slack,
                MagicMock(),
                "C1",
                "msg1",
                "msg1",
                "msg1",
                "U1",
            )
        assert result == ""
        assert any("thread" in str(c).lower() for c in slack.post_message.call_args_list)

    @pytest.mark.asyncio
    async def test_empty_thread_returns_error(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds = MagicMock()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch(
                "kiro_crew.slack.interactions._import_thread_to_slot",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            result = await handler._handle_slash_command(
                "!link-to-dashboard",
                slack,
                MagicMock(),
                "C1",
                "t1",
                "msg1",
                "t1",
                "U1",
            )
        assert result == ""
        assert any("could not" in str(c).lower() for c in slack.post_message.call_args_list)

    @pytest.mark.asyncio
    async def test_unauthorized_user_blocked(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        with patch.object(handler, "is_allowed_user", return_value=False):
            result = await handler._handle_slash_command(
                "!link-to-dashboard",
                slack,
                MagicMock(),
                "C1",
                "t1",
                "msg1",
                "t1",
                "UBAD",
            )
        assert result == ""
        assert any("not authorized" in str(c).lower() for c in slack.post_message.call_args_list)

    @pytest.mark.asyncio
    async def test_success_emits_sel_audit(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds = MagicMock()
        slot = MagicMock()
        slot.key = "s1"
        slot.messages = [{"role": "user", "content": "hi"}]
        mock_sel_inst = MagicMock()
        orig_sel = handler.sel
        handler.sel = lambda: mock_sel_inst
        try:
            with (
                patch.object(handler, "_dashboard_state", ds),
                patch.object(handler, "is_allowed_user", return_value=True),
                patch(
                    "kiro_crew.slack.interactions._import_thread_to_slot",
                    new_callable=AsyncMock,
                    return_value=slot,
                ),
            ):
                result = await handler._handle_slash_command(
                    "!link-to-dashboard",
                    slack,
                    MagicMock(),
                    "C1",
                    "t1",
                    "msg1",
                    "t1",
                    "U1",
                )
        finally:
            handler.sel = orig_sel
        assert result == ""
        mock_sel_inst.log_tool_invocation.assert_called_once()
        kw = mock_sel_inst.log_tool_invocation.call_args[1]
        assert kw["tool_name"] == "link_to_dashboard"
        assert kw["outcome"] == "success"


# ── Linked thread intercept tests ──


class TestLinkedThreadIntercept:
    """Cover handler.py lines 1323-1345."""

    @pytest.mark.asyncio
    async def test_unauthorized_user_denied_with_sel(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds = MagicMock()
        _slot = MagicMock(key="slot1")
        type(_slot).running = PropertyMock(return_value=False)
        ds.get_linked_slot = MagicMock(return_value=_slot)
        mock_sel_inst = MagicMock()
        orig_sel = handler.sel
        handler.sel = lambda: mock_sel_inst
        try:
            with (
                patch.object(handler, "_dashboard_state", ds),
                patch.object(handler, "is_allowed_user", return_value=False),
            ):
                await handler.handle_message(
                    slack,
                    MagicMock(),
                    "C1",
                    "hello",
                    "t1",
                    "msg1",
                    "UBAD",
                )
                mock_sel_inst.log_tool_invocation.assert_called_once()
                kw = mock_sel_inst.log_tool_invocation.call_args[1]
                assert kw["outcome"] == "denied"
                assert kw["metadata"]["user_id"] == "UBAD"
        finally:
            handler.sel = orig_sel

    @pytest.mark.asyncio
    async def test_authorized_routes_to_slot_not_running(self, sel_private_root):
        from kiro_crew.slack import handler

        slack = _make_slack()
        slot = MagicMock()
        type(slot).running = PropertyMock(return_value=False)
        slot.key = "slot1"
        slot.linked_session_key = ""
        slot._queue = []
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()

        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
        ):
            await handler.handle_message(
                slack,
                MagicMock(),
                "C1",
                "hello",
                "t1",
                "msg1",
                "U1",
            )
            slot.append.assert_called_once()
            mock_run_chat.assert_called_once()
            ds.broadcast_ws.assert_called_once()
            ds.push_slots_update.assert_called_once()
        assert _intercept_audit() == [("allowed", "U1", "slot1")]

    @pytest.mark.asyncio
    async def test_redact_for_ui_original_for_llm(self):
        """Verify redacted text goes to UI (slot.append) but original goes to LLM (_run_chat)."""
        from kiro_crew.slack import handler

        slack = _make_slack()
        slot = _ChatSlot("slot1")
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()

        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
            patch.object(_ChatSlot, "append", autospec=True, side_effect=_ChatSlot.append) as spy,
            patch.object(
                handler, "redact_exfiltration_urls", return_value=("[REDACTED-URL]", True)
            ),
            patch.object(handler, "redact_credentials", return_value=("[REDACTED]", True)),
        ):
            await handler.handle_message(
                slack,
                MagicMock(),
                "C1",
                "hello http://evil.com",
                "t1",
                "msg1",
                "U1",
            )
            # UI gets redacted text — via append_and_surface, which passes
            # broadcast_user=True so the channel-typed row (never rendered
            # optimistically here) still reaches open dashboard windows through
            # append's own mid-carrying delivery. Its meta names the Slack sender.
            spy.assert_called_once_with(
                slot, "user", "[REDACTED]", "msg msg-u", broadcast_user=True, meta=ANY
            )
            assert "Slack id U1" in spy.call_args.kwargs["meta"]["slack_user"]
            # LLM gets original text
            assert mock_run_chat.call_args[0][2] == "hello http://evil.com"
        assert [(m["role"], m["content"]) for m in slot.messages] == [("user", "[REDACTED]")]

    @pytest.mark.asyncio
    async def test_authorized_queues_when_running(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        slot = MagicMock()
        type(slot).running = PropertyMock(return_value=True)
        slot.key = "slot1"
        slot._queue = []

        def queue_append(
            content,
            *,
            meta=None,
            directive_user_origin,
            directive_channel_origin,
            source_channels=(),
        ):
            assert directive_user_origin is True
            assert directive_channel_origin is True
            # The linked-thread enqueue stamps the admission-time containment
            # snapshot so the drain can re-assert it at delivery.
            from kiro_crew.dashboard.session_control import QUEUED_CONTAINMENT_META_KEY

            assert isinstance(meta, dict) and QUEUED_CONTAINMENT_META_KEY in meta
            slot._queue.append({"id": "test", "content": content})
            return "test"

        slot.queue_append = queue_append
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()

        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
        ):
            await handler.handle_message(
                slack,
                MagicMock(),
                "C1",
                "hello",
                "t1",
                "msg1",
                "U1",
            )
            assert len(slot._queue) == 1
            mock_run_chat.assert_not_called()

    @pytest.mark.asyncio
    async def test_authorized_queues_on_an_idle_slot_its_crew_paused(self, monkeypatch):
        """Conductor mode "Pause all" holds the session: the reply waits in its queue
        for Resume all instead of starting a turn the dispatch gate would drop."""
        from kiro_crew import crew_pause
        from kiro_crew.slack import handler

        monkeypatch.setattr(crew_pause, "holds_slot", lambda sl: True)
        slack = _make_slack()
        slot = MagicMock()
        type(slot).running = PropertyMock(return_value=False)
        slot.key = "slot1"
        slot._queue = []

        def queue_append(
            content,
            *,
            meta=None,
            directive_user_origin,
            directive_channel_origin,
            source_channels=(),
        ):
            slot._queue.append({"id": "test", "content": content})
            return "test"

        slot.queue_append = queue_append
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()

        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
        ):
            await handler.handle_message(
                slack,
                MagicMock(),
                "C1",
                "hello",
                "t1",
                "msg1",
                "U1",
            )
            assert [e["content"] for e in slot._queue] == ["hello"]
            mock_run_chat.assert_not_called()

    @pytest.mark.asyncio
    async def test_mid_turn_link_then_next_turn_delivered_via_existing_path(self):
        """A mid-turn "Link to Dashboard" click links the thread through the
        existing import path; the NEXT turn is then delivered into that slot.

        This is the shrunk design: the turn-start button only makes the link
        available earlier. There is no in-flight marker, no import-time
        filtering, and no turn-end re-resolve — a click links the thread (via
        ``_import_thread_to_slot``) and the subsequent turn rides the ordinary
        linked-thread path.
        """
        from kiro_crew.slack import handler, interactions

        # 1. The click imports the thread and links it (existing command path).
        slot = MagicMock()
        slot.key = "chat-7"
        slot.linked_session_key = ""
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=None)
        ds.get_or_create_slot = MagicMock(return_value=slot)
        ds._self_bot_id = "B1"
        import_slack = MagicMock()
        import_slack.fetch_thread_replies = AsyncMock(
            return_value=[{"user": "U1", "ts": "1.0", "text": "hi"}]
        )
        with patch("kiro_crew.dashboard.chat._save_slot_to_history"):
            linked = await interactions._import_thread_to_slot(import_slack, ds, "C1", "t1")
        assert linked is slot
        ds.link_slack.assert_called_once_with("chat-7", "t1", "C1")

        # 2. The next turn on the now-linked thread rides the ordinary
        #    linked-thread intercept into the slot — no marker involved.
        slot.append.reset_mock()
        type(slot).running = PropertyMock(return_value=False)
        slot._queue = []
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()
        next_slack = _make_slack()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
        ):
            await handler.handle_message(next_slack, MagicMock(), "C1", "next", "t1", "msg2", "U1")
            slot.append.assert_called_once()
            mock_run_chat.assert_called_once()


# ── Linked thread intercept on the messaging-transport path ──


class TestTransportLinkedThreadIntercept:
    """The transport path (handle_message_transport) must route linked threads
    to their dashboard slot via the shared maybe_route_linked_thread helper,
    identically to native — otherwise /kirocrew link-to-dashboard silently
    breaks under default-ON."""

    @pytest.mark.asyncio
    async def test_transport_authorized_routes_to_slot(self, sel_private_root):
        from kiro_crew.slack import handler, transport_dispatch

        slack = _make_slack()
        slot = MagicMock()
        type(slot).running = PropertyMock(return_value=False)
        slot.key = "slot1"
        slot.linked_session_key = ""
        slot._queue = []
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()
        # Booby-trap: the transport must NOT acquire a session for a linked thread.
        sessions = MagicMock()
        sessions.get_or_create = AsyncMock(side_effect=AssertionError("session acquired"))
        # The thread belongs to another Slack session, so the turn is rerouted to it.
        sessions.get_session_for_thread = MagicMock(return_value="slack:9.0")

        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as mock_run_chat,
        ):
            await transport_dispatch.handle_message_transport(
                slack,
                sessions,
                "C1",
                "hello",
                "t1",
                "msg1",
                "U1",
            )
            slot.append.assert_called_once()
            mock_run_chat.assert_called_once()
            ds.push_slots_update.assert_called_once()
            sessions.get_or_create.assert_not_called()
        assert _intercept_audit() == [("allowed", "U1", "slot1")]
        callers = [
            e["caller_identity"]
            for e in sel().recent()
            if e["operation"] == "linked_thread_intercept"
        ]
        assert callers == ["slack:9.0"]

    @pytest.mark.asyncio
    async def test_transport_unauthorized_denied(self, sel_private_root):
        from kiro_crew.slack import handler, transport_dispatch

        slack = _make_slack()
        _slot = MagicMock(key="slot1")
        type(_slot).running = PropertyMock(return_value=False)
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=_slot)
        mock_sel_inst = MagicMock(wraps=sel())
        orig_sel = handler.sel
        handler.sel = lambda: mock_sel_inst
        sessions = MagicMock()
        sessions.get_or_create = AsyncMock(side_effect=AssertionError("session acquired"))
        # The thread belongs to another Slack session, so the turn is rerouted to it.
        sessions.get_session_for_thread = MagicMock(return_value="slack:9.0")
        try:
            with (
                patch.object(handler, "_dashboard_state", ds),
                patch.object(handler, "is_allowed_user", return_value=False),
            ):
                await transport_dispatch.handle_message_transport(
                    slack,
                    sessions,
                    "C1",
                    "hello",
                    "t1",
                    "msg1",
                    "UBAD",
                )
                # Denied with SEL audit; no session acquired.
                mock_sel_inst.log_tool_invocation.assert_called_once()
                assert mock_sel_inst.log_tool_invocation.call_args[1]["outcome"] == "denied"
                assert any(
                    "not authorized" in str(c).lower() for c in slack.post_message.call_args_list
                )
                sessions.get_or_create.assert_not_called()
        finally:
            handler.sel = orig_sel
        assert _intercept_audit() == [("denied", "UBAD", "not_allowed_user")]


# ── Bare `sessions` keyword fall-through in a linked thread ──


class TestSessionsKeywordFallThrough:
    """The bare ``sessions`` keyword must win over a linked dashboard DM, the
    same way ``!``-bang commands fall through — otherwise the native session
    picker is unreachable in a linked thread."""

    def _linked_ds(self):
        slot = MagicMock()
        type(slot).running = PropertyMock(return_value=False)
        slot.key = "slot1"
        slot.linked_session_key = ""
        slot._queue = []
        ds = MagicMock()
        ds.get_linked_slot = MagicMock(return_value=slot)
        ds._background_tasks = set()
        ds.broadcast_ws = MagicMock()
        ds.push_slots_update = MagicMock()
        return ds, slot

    @pytest.mark.asyncio
    async def test_bare_sessions_falls_through_not_routed(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds, slot = self._linked_ds()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
        ):
            result = await handler.maybe_route_linked_thread(
                "sessions", "slack:t1", "U1", "C1", slack, "t1"
            )
        # Falls through to normal handling: no user row appended, no queueing,
        # no dashboard broadcast — the caller's keyword branch takes over.
        assert result is False
        slot.append.assert_not_called()
        slot.queue_append.assert_not_called()
        ds.push_slots_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_exact_sessions_text_still_routed(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds, slot = self._linked_ds()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock),
        ):
            result = await handler.maybe_route_linked_thread(
                "sessions please", "slack:t1", "U1", "C1", slack, "t1"
            )
        # The predicate is exact-match only: anything else keeps routing to
        # the linked slot, pinning the narrowing.
        assert result is True
        slot.append.assert_called_once()

    @pytest.mark.asyncio
    async def test_unauthorized_sessions_still_denied(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds, slot = self._linked_ds()
        mock_sel_inst = MagicMock()
        orig_sel = handler.sel
        handler.sel = lambda: mock_sel_inst
        try:
            with (
                patch.object(handler, "_dashboard_state", ds),
                patch.object(handler, "is_allowed_user", return_value=False),
            ):
                result = await handler.maybe_route_linked_thread(
                    "sessions", "slack:t1", "UBAD", "C1", slack, "t1"
                )
            # The auth deny stays ahead of the keyword fall-through: an
            # unauthorized sender gets the denial, not the session picker.
            assert result is True
            kw = mock_sel_inst.log_tool_invocation.call_args[1]
            assert kw["outcome"] == "denied"
            assert any(
                "not authorized" in str(c).lower() for c in slack.post_message.call_args_list
            )
        finally:
            handler.sel = orig_sel

    @pytest.mark.asyncio
    async def test_pinned_options_answer_sessions_still_delivered(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds, slot = self._linked_ds()
        with (
            patch.object(handler, "_dashboard_state", ds),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock),
        ):
            result = await handler.maybe_route_linked_thread(
                "sessions",
                "slack:t1",
                "U1",
                "C1",
                slack,
                "t1",
                target_slot=slot,
                route_pinned=True,
            )
        # A pinned OPTIONS answer whose label text is exactly "sessions" is a
        # DELIVERY to the conversation that asked the question — it must reach
        # the pinned slot, not be swallowed by the keyword fall-through.
        assert result is True
        slot.append.assert_called_once()

    @pytest.mark.asyncio
    async def test_handle_message_reaches_sessions_command_when_linked(self):
        from kiro_crew.slack import handler

        slack = _make_slack()
        ds, slot = self._linked_ds()
        mock_sel_inst = MagicMock()
        orig_sel = handler.sel
        handler.sel = lambda: mock_sel_inst
        try:
            with (
                patch.object(handler, "_dashboard_state", ds),
                patch.object(handler, "is_allowed_user", return_value=True),
                patch.object(handler, "is_owner", return_value=True),
                patch.object(
                    handler, "_handle_sessions_command", new_callable=AsyncMock
                ) as mock_cmd,
            ):
                await handler.handle_message(
                    slack,
                    MagicMock(),
                    "C1",
                    "sessions",
                    "t1",
                    "msg1",
                    "U1",
                )
            # End to end: the keyword wins over the linked DM — the native
            # session picker path runs and the slot gets no user row.
            mock_cmd.assert_awaited_once()
            slot.append.assert_not_called()
        finally:
            handler.sel = orig_sel

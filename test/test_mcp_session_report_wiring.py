"""Wiring for the per-session MCP report: capture, publish, and invalidation.

The report's own accumulation rules are covered in
``test_mcp_session_report.py``; this covers the seams that feed and drain it —
the two transports' init drains, the dashboard publish path, and the resets that
must drop a report describing a torn-down session.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mcp_sign_in_attempts import DURING_EXPLICIT_SIGN_IN
from kiro_crew.acp.types import (
    EVENT_MCP_SERVER_INIT_FAILURE,
    EVENT_MCP_SERVER_INITIALIZED,
    METHOD_KAS_MCP_STATUS,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.mcp_problems import MCP_STATUS_CAP
from kiro_crew.dashboard.chat_runner import (
    _publish_session_mcp_report,
    _record_session_mcp_event,
    _session_mcp_report,
)
from kiro_crew.dashboard.chat_turn.mcp_session import (
    _mark_mcp_oauth_completed,
    _on_mcp_server_initialized,
    _redact_acp_string,
    _watch_session_mcp_report,
)
from kiro_crew.dashboard.mcp_sign_in_cards import sign_in_card_stamp
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.clock import ManualClock


def _ready_frame(name: str) -> JsonRpcMessage:
    return JsonRpcMessage(method=METHOD_MCP_SERVER_INITIALIZED, params={"serverName": name})


_URL_A = "https://auth.example.com/authorize?state=a"
_URL_B = "https://auth.example.com/authorize?state=b"


def _oauth_frame(name: str, url: str = _URL_A) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_MCP_OAUTH_REQUEST, params={"serverName": name, "oauthUrl": url}
    )


def _auth_failed_frame(name: str) -> JsonRpcMessage:
    """A status snapshot entry that says the server needs a sign-in."""
    entry = {"name": name, "status": "failed", "failedAuthorization": True, "tools": []}
    return JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params={"servers": [entry]})


def _status_frame(name: str, status: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"servers": [{"name": name, "status": status, "tools": []}]},
    )


def _failed_frame(name: str, error: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_MCP_SERVER_INIT_FAILURE, params={"serverName": name, "error": error}
    )


@pytest.fixture
def drain_clock(monkeypatch):
    """The clock ``AcpClient._drain_notifications`` reads, moved only by its own readings.

    A stalled host could pass the drain's deadline before its first read. Here each
    reading moves 10 ms, so the first read lands about 20 ms in however slow the host is.
    """
    ManualClock(monotonic_start=0.0, tick=0.01).install(monkeypatch, acp_client)


class TestAcpClientCapture:
    """The dedicated transport records the frames its init drain consumes."""

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("drain_clock")
    async def test_drain_records_buffered_frames(self, tmp_path):
        # Before this, the drain reduced these frames to one log line and
        # cleared them, so a session that started without a server could not say
        # so afterwards.
        client = AcpClient(work_dir=tmp_path)
        client._mcp_notifications = [
            _ready_frame("kirocrew-core"),
            _failed_frame("slack-mcp", "spawn ENOENT"),
        ]
        client._read_message = AsyncMock(return_value=None)

        await client._drain_notifications(duration=0.1)

        payload = client.mcp_session_report().payload()
        assert payload is not None
        assert payload["ready"] == ["kirocrew-core"]
        assert payload["failed"] == ["slack-mcp"]
        assert payload["failures"] == {"slack-mcp": "spawn ENOENT"}

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("drain_clock")
    async def test_drain_records_live_frames(self, tmp_path):
        client = AcpClient(work_dir=tmp_path)
        client._mcp_notifications = []
        frames = [_ready_frame("github-mcp")]
        reads: list[float] = []

        async def fake_read(timeout=2.0):
            reads.append(timeout)
            return frames.pop(0) if frames else None

        client._read_message = fake_read

        await client._drain_notifications(duration=0.2)

        # An empty report after a drain that never read says nothing about frame
        # handling, so the missing read gets its own message.
        assert reads, "the drain ended before its first read"
        payload = client.mcp_session_report().payload()
        assert payload is not None
        assert payload["ready"] == ["github-mcp"]

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("drain_clock")
    async def test_drain_ignores_unrelated_notifications(self, tmp_path):
        client = AcpClient(work_dir=tmp_path)
        client._mcp_notifications = [
            JsonRpcMessage(method="mcp/serverReady", params={"name": "legacy-shape"}),
        ]
        client._read_message = AsyncMock(return_value=None)

        await client._drain_notifications(duration=0.1)

        # Not a registration method, so it contributes nothing — the report says
        # "nothing reported" rather than inventing a server from a log-only frame.
        assert client.mcp_session_report().payload() is None

    def test_accessor_does_not_drain(self, tmp_path):
        client = AcpClient(work_dir=tmp_path)
        client.mcp_session_report().record_frame(_ready_frame("a"), owned=True)
        first = client.mcp_session_report().payload()
        second = client.mcp_session_report().payload()
        assert (
            first
            == second
            == {
                "configured": [],
                "unresolved_refs": [],
                "no_tools": [],
                "no_tools_omitted": 0,
                "pruned_omitted": 0,
                "ready": ["a"],
                "failed": [],
                "awaiting_auth": [],
                "states": {},
                "states_omitted": 0,
                "failures": {},
                "restart_to_load": [],
                "reload_pending": [],
                "withheld": {},
                "withheld_omitted": 0,
                "sign_in_suspected": [],
            }
        )

    def test_reset_state_drops_the_report(self, tmp_path):
        # A replacement process re-initializes its servers and reports again;
        # carrying the old report over would present a dead session's list.
        client = AcpClient(work_dir=tmp_path)
        client.mcp_session_report().record_frame(_ready_frame("a"), owned=True)
        assert client.mcp_session_report().payload() is not None

        client._reset_state()

        assert client.mcp_session_report().payload() is None


class TestSlotState:
    def test_set_and_clear(self):
        slot = _ChatSlot("s1")
        assert slot.mcp_report_payload() is None
        assert slot.set_mcp_report({"ready": ["a"]}) is True
        assert slot.set_mcp_report({"ready": ["a"]}) is False
        assert slot.mcp_report_payload() == {"ready": ["a"]}
        assert slot.clear_mcp_report() is True
        assert slot.clear_mcp_report() is False
        assert slot.mcp_report_payload() is None

    def test_non_dict_is_stored_as_absent(self):
        slot = _ChatSlot("s1")
        assert slot.set_mcp_report("nope") is False  # type: ignore[arg-type]
        assert slot.mcp_report_payload() is None

    def test_projection_carries_the_report(self):
        slot = _ChatSlot("s1")
        assert slot.to_dict()["mcp_report"] is None
        slot.set_mcp_report({"ready": ["a"]})
        assert slot.to_dict()["mcp_report"] == {"ready": ["a"]}


class TestPublish:
    def test_publishes_and_broadcasts(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport()
        report.begin_session([{"name": "kirocrew-core"}])
        report.record_frame(_ready_frame("kirocrew-core"), owned=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report

        _publish_session_mcp_report(state, slot, acp)

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == ["kirocrew-core"]
        state.broadcast_ws.assert_called_once_with(
            "mcp_report_update", {"slot": "s1", "mcp_report": payload}
        )

    def test_unchanged_report_broadcasts_nothing(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport()
        report.record_frame(_ready_frame("a"), owned=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report

        _publish_session_mcp_report(state, slot, acp)
        _publish_session_mcp_report(state, slot, acp)

        assert state.broadcast_ws.call_count == 1
        assert slot.mcp_report_payload() == report.payload()

    def test_object_without_the_accessor_is_a_no_op(self):
        # The dashboard reaches this duck-typed, and a foreign or placeholder
        # provider must not cost a failed publish.
        slot = _ChatSlot("s1")
        state = MagicMock()

        _publish_session_mcp_report(state, slot, object())

        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_not_called()

    def test_none_client_is_a_no_op(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        _publish_session_mcp_report(state, slot, None)
        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_not_called()

    def test_accessor_raising_is_swallowed(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        acp = MagicMock()
        acp.mcp_session_report.side_effect = RuntimeError("boom")

        _publish_session_mcp_report(state, slot, acp)

        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_not_called()

    def test_foreign_return_value_is_refused(self):
        acp = MagicMock()
        acp.mcp_session_report.return_value = {"ready": ["a"]}
        assert _session_mcp_report(acp) is None

    @pytest.mark.parametrize(
        ("starts", "stamped"),
        [(True, True), (False, False), (RuntimeError("boom"), False)],
    )
    def test_says_when_naming_a_waiting_server_starts_its_sign_in(self, starts, stamped):
        # The chat's MCP view offers Sign in on a server waiting for a
        # sign-in only where the message it sends starts one (a KAS session).
        slot = _ChatSlot("s1")
        report = McpSessionReport()
        report.record_frame(_ready_frame("a"), owned=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        if isinstance(starts, Exception):
            acp.starts_mcp_sign_in_when_named.side_effect = starts
        else:
            acp.starts_mcp_sign_in_when_named.return_value = starts

        _publish_session_mcp_report(MagicMock(), slot, acp)

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert ("sign_in_by_name" in payload) is stamped
        if stamped:
            assert payload["sign_in_by_name"] is True

    def test_a_provider_without_the_answer_is_not_stamped(self):
        slot = _ChatSlot("s1")
        report = McpSessionReport()
        report.record_frame(_ready_frame("a"), owned=True)
        provider = SimpleNamespace(mcp_session_report=lambda: report)

        _publish_session_mcp_report(MagicMock(), slot, provider)

        assert slot.mcp_report_payload() == report.payload()


@pytest.mark.parametrize("live", [True, False])
def test_the_shared_runtime_session_starts_a_named_sign_in_only_on_a_live_host(live):
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.providers.base import LLMProvider

    session = SimpleNamespace(_runtime=SimpleNamespace(reattempts_mcp_servers=live))
    assert AcpSessionProvider.starts_mcp_sign_in_when_named(session) is live  # type: ignore[arg-type]
    wrapped = AcpProvider.__new__(AcpProvider)
    wrapped._client = MagicMock(spec=AcpSessionProvider)
    wrapped._client.starts_mcp_sign_in_when_named.return_value = live
    assert wrapped.starts_mcp_sign_in_when_named() is live
    # The dedicated client and every other provider start no named sign-in.
    wrapped._client = MagicMock(spec=AcpClient)
    assert wrapped.starts_mcp_sign_in_when_named() is False
    assert LLMProvider.starts_mcp_sign_in_when_named(MagicMock()) is False


class TestLiveEvents:
    def test_late_initialized_event_moves_a_failed_server(self):
        # The OAuth shape: a server fails at init, the user authorizes, and the
        # server comes up mid-turn. The init drain already consumed its frames,
        # so this event is the only signal that it is now up.
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport()
        report.record_frame(_failed_frame("builder-mcp", "401"), owned=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        slot._acp_client = acp
        _publish_session_mcp_report(state, slot, acp)

        _record_session_mcp_event(state, slot, acp, EVENT_MCP_SERVER_INITIALIZED, "builder-mcp")

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == ["builder-mcp"]
        assert payload["failed"] == []
        assert payload["failures"] == {}

    def test_late_failure_event_records_its_reason(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport()
        report.record_frame(_ready_frame("slack-mcp"), owned=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        slot._acp_client = acp

        _record_session_mcp_event(
            state, slot, acp, EVENT_MCP_SERVER_INIT_FAILURE, "slack-mcp", "died later"
        )

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["failed"] == ["slack-mcp"]
        assert payload["failures"] == {"slack-mcp": "died later"}

    def test_event_with_no_live_session_is_a_no_op(self):
        # No provider to ask — the turn is not running one. Nothing recorded,
        # nothing pushed.
        slot = _ChatSlot("s1")
        state = MagicMock()

        _record_session_mcp_event(state, slot, None, EVENT_MCP_SERVER_INITIALIZED, "a")

        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_not_called()

    def test_repeat_event_broadcasts_nothing(self):
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport()
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        slot._acp_client = acp

        _record_session_mcp_event(state, slot, acp, EVENT_MCP_SERVER_INITIALIZED, "a")
        _record_session_mcp_event(state, slot, acp, EVENT_MCP_SERVER_INITIALIZED, "a")

        assert state.broadcast_ws.call_count == 1
        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == ["a"]

    def test_an_event_whose_frame_was_folded_on_arrival_still_reaches_the_slot(self):
        # The transport folds a frame into the report as it arrives, before the
        # turn yields the event for it. The event then changes nothing in the
        # report, and the slot's copy must move all the same.
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport(folded_on_arrival=True)
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        slot._acp_client = acp
        _publish_session_mcp_report(state, slot, acp)
        state.broadcast_ws.reset_mock()
        report.fold_frame(_ready_frame("slack-mcp"))

        _record_session_mcp_event(state, slot, acp, EVENT_MCP_SERVER_INITIALIZED, "slack-mcp")

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == ["slack-mcp"]
        state.broadcast_ws.assert_called_once_with(
            "mcp_report_update", {"slot": "s1", "mcp_report": payload}
        )

    def test_a_queued_older_event_does_not_overwrite_a_newer_folded_frame(self):
        # The server connected, then failed; both frames were folded as they
        # arrived. The turn then yields the event for the OLDER one.
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport(folded_on_arrival=True)
        report.fold_frame(_ready_frame("slack-mcp"))
        report.fold_frame(_failed_frame("slack-mcp", "died later"))
        acp = MagicMock()
        acp.mcp_session_report.return_value = report
        slot._acp_client = acp

        _record_session_mcp_event(state, slot, acp, EVENT_MCP_SERVER_INITIALIZED, "slack-mcp")

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == []
        assert payload["failed"] == ["slack-mcp"]
        assert payload["failures"] == {"slack-mcp": "died later"}


class TestChangeHookPublishes:
    """The chat's copy follows the report with no turn event to carry the change."""

    @staticmethod
    def _watched(session_id: str = "sess-1"):
        slot = _ChatSlot("s1")
        state = MagicMock()
        report = McpSessionReport(folded_on_arrival=True)
        report.begin_session([])
        acp = MagicMock()
        acp.session_id = session_id
        acp.mcp_session_report.return_value = report
        acp.mcp_signing_in.return_value = False
        acp.set_mcp_report_changed_hook.side_effect = lambda hook: setattr(
            report, "on_change", hook
        )
        slot._acp_client = acp
        _publish_session_mcp_report(state, slot, acp)
        _watch_session_mcp_report(state, slot, acp)
        state.broadcast_ws.reset_mock()
        return slot, state, report, acp

    def test_a_server_that_connects_between_turns_reaches_the_slot(self):
        slot, state, report, _ = self._watched()

        report.fold_frame(_ready_frame("slack-mcp"))

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == ["slack-mcp"]
        state.broadcast_ws.assert_called_once_with(
            "mcp_report_update", {"slot": "s1", "mcp_report": payload}
        )

    @staticmethod
    def _card(slot: _ChatSlot, name: str, acp: object = None, **meta: object) -> None:
        """A card as ``_emit_mcp_oauth_request`` draws it, stamped with its attempt when *acp*."""
        stamp = sign_in_card_stamp(acp, name, _redact_acp_string) if acp else {}
        slot.append(
            "mcp_oauth",
            f"Authorize {name}",
            "msg msg-warn",
            meta={
                "server_name": _redact_acp_string(name),
                "oauth_url": "https://auth.example.com/authorize",
                **stamp,
                **meta,
            },
        )

    @staticmethod
    def _cards(slot: _ChatSlot) -> list[dict]:
        return [m["meta"] for m in slot.messages if m["role"] == "mcp_oauth"]

    @staticmethod
    async def _turn_reads_initialized(slot, state, acp, name: str) -> None:
        turn = SimpleNamespace(client=acp, slot=slot, state=state)
        event = SimpleNamespace(
            kind=EVENT_MCP_SERVER_INITIALIZED, server_name=name, runtime_global=False
        )
        await _on_mcp_server_initialized(turn, event)

    def test_a_sign_in_finished_between_turns_completes_its_card(self):
        """The server goes from awaiting_auth to ready with no turn to read the event."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_a_server_that_connects_without_waiting_leaves_an_open_card_alone(self):
        slot, _, report, acp = self._watched()
        self._card(slot, "notion", acp)

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert not card.get("completed")

    def test_a_connected_snapshot_during_a_mid_session_sign_in_keeps_its_card_open(self):
        """Connected -> consent (awaiting_auth) -> connected snapshot, the sign-in still open."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_signing_in.side_effect = lambda name: name == "notion"
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        assert report.payload()["awaiting_auth"] == ["notion"]

        report.fold_frame(_status_frame("notion", "connected"))

        assert report.payload()["ready"] == ["notion"]
        (card,) = self._cards(slot)
        assert not card.get("completed")
        assert card.get("oauth_url")

    @pytest.mark.parametrize("ended", ["success", "failure"])
    def test_a_mid_session_card_closes_only_on_the_hosts_success_frame(self, ended):
        """A failed end is not folded, so a later connected snapshot must not close the card."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_signing_in.return_value = True
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        report.fold_frame(_status_frame("notion", "connected"))

        acp.mcp_signing_in.return_value = False
        if ended == "success":
            report.fold_frame(_ready_frame("notion"))
        else:
            report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert bool(card.get("completed")) is (ended == "success")

    def test_a_failed_mid_session_sign_in_stays_open_across_a_turns_admission(self):
        """The next turn sets a new hook after the flow ended; the slot still knows it."""
        slot, state, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_signing_in.return_value = True
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        acp.mcp_signing_in.return_value = False  # failed: the flow ends, nothing folded

        _watch_session_mcp_report(state, slot, acp)
        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert not card.get("completed")

    def test_a_consent_after_a_sign_in_snapshot_is_still_a_mid_session_attempt(self):
        """The consent link changes no bucket after a failedAuthorization snapshot."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        report.fold_frame(_auth_failed_frame("notion"))
        acp.mcp_signing_in.return_value = True
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        acp.mcp_signing_in.return_value = False  # failed

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert not card.get("completed")

    def test_an_explicit_retry_after_a_failed_mid_session_attempt_closes_its_card(self):
        slot, _, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_signing_in.return_value = True
        report.fold_frame(_oauth_frame("notion", _URL_A))
        self._card(slot, "notion", acp)
        acp.mcp_signing_in.return_value = False  # the mid-session attempt failed
        report.fold_frame(_oauth_frame("notion", _URL_B))  # an explicit retry
        self._card(slot, "notion", acp)

        report.fold_frame(_status_frame("notion", "connected"))

        first, retry = self._cards(slot)
        assert retry.get("completed") is True
        assert not first.get("completed")

    @pytest.mark.asyncio
    async def test_a_late_event_does_not_close_a_card_drawn_after_the_settle(self):
        """The report closed attempt 1, a new link drew attempt 2, then the turn reads 1's event."""
        slot, state, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion", _URL_A))
        self._card(slot, "notion", acp)
        report.fold_frame(_status_frame("notion", "connected"))
        report.fold_frame(_oauth_frame("notion", _URL_B))
        self._card(slot, "notion", acp)

        await self._turn_reads_initialized(slot, state, acp, "notion")

        first, second = self._cards(slot)
        assert first.get("completed") is True
        assert not second.get("completed")

    def test_a_link_during_an_explicit_sign_in_is_that_sign_ins_attempt(self):
        """The engine's second link during an explicit sign-in, which the handle drops."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion", _URL_A))
        self._card(slot, "notion", acp)
        acp.mcp_signing_in.return_value = True  # the engine opened a flow for link B
        during = _oauth_frame("notion", _URL_B)
        during.params[DURING_EXPLICIT_SIGN_IN] = True
        report.fold_frame(during)

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    @pytest.mark.asyncio
    async def test_a_connect_after_a_timed_out_attempt_turns_its_card_green(self):
        slot, state, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion", _URL_A))
        report.fold_frame(_status_frame("notion", "connected"))  # the first sign-in
        report.fold_frame(_oauth_frame("notion", _URL_B))
        self._card(slot, "notion", acp, expired=True, expired_reason="attempt_ended")
        report.fold_frame(_failed_frame("notion", "connection timed out"))

        report.fold_frame(_status_frame("notion", "connected"))
        await self._turn_reads_initialized(slot, state, acp, "notion")

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_the_first_link_during_an_explicit_sign_in_draws_a_card_it_settles(self):
        """The handle shows the link when it showed none yet; that card has its attempt."""
        slot, _, report, acp = self._watched()
        acp.mcp_signing_in.return_value = True
        during = _oauth_frame("notion", _URL_B)
        during.params[DURING_EXPLICIT_SIGN_IN] = True
        report.fold_frame(during)
        self._card(slot, "notion", acp)

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_a_link_sent_as_url_starts_an_attempt_as_the_handle_reads_it(self):
        slot, _, report, acp = self._watched()
        report.fold_frame(
            JsonRpcMessage(
                method=METHOD_MCP_OAUTH_REQUEST, params={"name": "notion", "url": _URL_A}
            )
        )
        self._card(slot, "notion", acp)
        assert self._cards(slot)[0].get("sign_in_attempt")

        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    @pytest.mark.asyncio
    async def test_a_settle_before_the_card_is_drawn_is_taken_by_the_card(self):
        """The server connected while its link awaited its draw: the turn's event still closes it."""
        slot, state, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion"))
        report.fold_frame(_status_frame("notion", "connected"))
        self._card(slot, "notion", acp)

        await self._turn_reads_initialized(slot, state, acp, "notion")

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_a_watch_set_after_the_settle_closes_the_card(self):
        """An init drain's card whose sign-in settled before the turn set the watch."""
        slot, state, report, acp = self._watched()
        acp.set_mcp_report_changed_hook.side_effect = None
        report.on_change = None
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        report.fold_frame(_status_frame("notion", "connected"))

        _watch_session_mcp_report(state, slot, acp)

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_two_names_that_read_alike_do_not_close_each_others_cards(self):
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("Team  Docs"))
        self._card(slot, "Team  Docs", acp)

        report.fold_frame(_ready_frame("Team Docs"))

        (card,) = self._cards(slot)
        assert not card.get("completed")

    def test_attempts_stay_within_the_names_the_report_tracks(self):
        _, _, report, _ = self._watched()
        for i in range(MCP_STATUS_CAP + 8):
            report.fold_frame(_oauth_frame(f"server-{i}"))
            report.fold_frame(_ready_frame(f"server-{i}"))

        tracked = report._tracked()
        assert set(report.sign_in_attempts.current) <= tracked
        assert set(report.sign_in_attempts.settled) <= tracked

    def test_a_settle_no_card_can_take_leaves_the_rejection_record_alone(self):
        """Retried at each change, it must not re-announce an unchanged rejected link."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp, failed=True, rejected_url=True)
        report.fold_frame(_status_frame("notion", "connected"))
        report.fold_frame(_auth_failed_frame("notion"))  # signed out again
        slot._mcp_banner_shown["notion"] = ("session", 1, "text")

        report.fold_frame(_status_frame("other", "connected"))

        assert "notion" in slot._mcp_banner_shown

    def test_a_name_the_report_normalises_still_closes_its_own_card(self):
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("Team  Docs"))
        self._card(slot, "Team  Docs", acp)
        assert report.payload()["awaiting_auth"] == ["Team Docs"]

        report.fold_frame(_status_frame("Team  Docs", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    def test_a_replacing_report_does_not_close_the_old_reports_card(self):
        """MCP re-injection hands the watch to a new report, where the server needs no sign-in."""
        slot, _, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion"))
        self._card(slot, "notion", acp)
        successor = McpSessionReport(folded_on_arrival=True)
        successor.begin_session([])
        successor.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_session_report.return_value = successor

        report.hand_over(successor)
        successor.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert not card.get("completed")

    def test_another_session_starts_with_no_attempt_record(self):
        slot, state, report, acp = self._watched()
        report.fold_frame(_status_frame("notion", "connected"))
        acp.mcp_signing_in.return_value = True
        report.fold_frame(_oauth_frame("notion"))
        acp.session_id = "sess-2"
        slot._mcp_report_session_id = "sess-2"
        acp.mcp_signing_in.return_value = False
        self._card(slot, "notion", acp)

        _watch_session_mcp_report(state, slot, acp)
        report.fold_frame(_status_frame("notion", "connected"))

        (card,) = self._cards(slot)
        assert card.get("completed") is True

    @pytest.mark.asyncio
    async def test_the_event_after_the_report_leaves_a_timed_out_attempt_timed_out(self):
        """The report completes the retry, then the turn's event arrives."""
        slot, state, report, acp = self._watched()
        report.fold_frame(_oauth_frame("notion", _URL_A))
        self._card(slot, "notion", acp, expired=True, expired_reason="attempt_ended")
        report.fold_frame(_oauth_frame("notion", _URL_B))
        self._card(slot, "notion", acp)
        report.fold_frame(_status_frame("notion", "connected"))

        await self._turn_reads_initialized(slot, state, acp, "notion")

        timed_out, retry = self._cards(slot)
        assert retry.get("completed") is True
        assert timed_out.get("expired_reason") == "attempt_ended"
        assert not timed_out.get("completed")

    @pytest.mark.parametrize("retry_completed", [True, False])
    def test_a_success_skips_a_timed_out_row_older_than_a_completed_one(self, retry_completed):
        """A second arrival of one success finds the retry done and stops there."""
        slot = _ChatSlot("s1")
        self._card(slot, "notion", expired=True, expired_reason="attempt_ended")
        if retry_completed:
            self._card(slot, "notion", completed=True)

        _mark_mcp_oauth_completed(MagicMock(), slot, "notion", success=True)

        timed_out = self._cards(slot)[0]
        # With no newer completed row, a success still lands on the timed-out one.
        assert bool(timed_out.get("completed")) is not retry_completed

    def test_a_frame_after_the_slot_was_reset_brings_nothing_back(self):
        slot, state, report, _ = self._watched()
        slot.clear_mcp_report()

        report.fold_frame(_ready_frame("slack-mcp"))

        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_not_called()

    def test_a_frame_for_a_session_the_slot_no_longer_shows_is_not_published(self):
        slot, state, report, acp = self._watched()
        acp.session_id = "sess-2"

        report.fold_frame(_ready_frame("slack-mcp"))

        payload = slot.mcp_report_payload()
        assert payload is not None
        assert payload["ready"] == []
        state.broadcast_ws.assert_not_called()


class TestResetInvalidation:
    """A report must never outlive the session it describes."""

    @staticmethod
    def _state(reset_result: bool) -> MagicMock:
        state = MagicMock()

        async def _reset(
            _key: str, *, skip_if_busy: bool = False, forget_unused_start: bool = False
        ) -> bool:
            return reset_result

        state.sessions.reset = _reset
        return state

    @pytest.mark.asyncio
    async def test_reset_drops_the_report_and_broadcasts(self):
        from kiro_crew.dashboard.chat_handlers import _reset_slot_session

        slot = _ChatSlot("s1")
        slot.set_mcp_report({"ready": ["a"]})
        state = self._state(True)

        with patch("kiro_crew.dashboard.chat_handlers._unblock_pending_waits"):
            assert await _reset_slot_session(state, slot, "dashboard:s1") is True

        assert slot.mcp_report_payload() is None
        state.broadcast_ws.assert_any_call("mcp_report_update", {"slot": "s1", "mcp_report": None})

    @pytest.mark.asyncio
    async def test_declined_reset_keeps_the_report(self):
        # skip_if_busy declined the reset, so the session described by the report
        # is still the live one. Clearing it here would blank a true answer.
        from kiro_crew.dashboard.chat_handlers import _reset_slot_session

        slot = _ChatSlot("s1")
        slot.set_mcp_report({"ready": ["a"]})
        state = self._state(False)

        with patch("kiro_crew.dashboard.chat_handlers._unblock_pending_waits"):
            assert await _reset_slot_session(state, slot, "dashboard:s1") is False

        assert slot.mcp_report_payload() == {"ready": ["a"]}
        state.broadcast_ws.assert_not_called()


class TestLiveEventOwnershipIsWired:
    """The runner must hand the event's provenance to the report.

    The report refuses an ownerless event and the transport now marks one, but
    the wire between them is its own failure point: drop the keyword here and
    both halves still look correct while every co-tenant records the frame.
    """

    @staticmethod
    def _slot_with_report():
        from kiro_crew.acp.mcp_session_report import McpSessionReport

        report = McpSessionReport()
        slot = _ChatSlot("s1")
        # The PROVIDER carries the accessor, per the LLMProvider contract.
        # Reading `slot._acp_client` (the provider's INNER client) would miss the
        # shared runtime's provider, which has none, and this fixture would still
        # stay green.
        provider = SimpleNamespace(mcp_session_report=lambda: report)
        return slot, provider, report

    def test_an_ownerless_event_does_not_reach_the_report(self):
        from kiro_crew.acp.types import EVENT_MCP_SERVER_INITIALIZED
        from kiro_crew.dashboard.chat_runner import _record_session_mcp_event

        slot, provider, report = self._slot_with_report()
        state = MagicMock()
        _record_session_mcp_event(
            state, slot, provider, EVENT_MCP_SERVER_INITIALIZED, "shared", fanout_no_owner=True
        )
        assert report.payload() is None
        state.broadcast_ws.assert_not_called()

    def test_an_owned_event_does(self):
        from kiro_crew.acp.types import EVENT_MCP_SERVER_INITIALIZED
        from kiro_crew.dashboard.chat_runner import _record_session_mcp_event

        slot, provider, report = self._slot_with_report()
        _record_session_mcp_event(MagicMock(), slot, provider, EVENT_MCP_SERVER_INITIALIZED, "mine")
        payload = report.payload()
        assert payload is not None and payload["ready"] == ["mine"]

    def test_the_roster_keeps_the_stall_clocks_ownership_rule(self):
        # Two ownership rules coexist in the same event loop and must not be
        # unified: the subagent roster feeds the idle-stall clock, whose
        # contract treats a LONE session as the owner of an ownerless frame
        # (fanout_no_owner is set only once a second queue registers), while
        # the MCP report events use the strict frame-must-name-me test.
        # Swapping the roster onto the strict test marks a lone session's
        # roster global, the clock ignores it, and an active subagent reads
        # as stalled — the exact regression a bulk rename introduced once.
        import inspect
        import sys

        from kiro_crew.acp import session_handle as handle_mod

        # The facade and every owner its code moved to, as one text, the event loop's
        # owner first: the roster window pinned here is the loop's, and the KAS sub-agent
        # frames yield the same kind with the lone-session rule written differently.
        loop_owner = handle_mod.AcpSessionHandle._dispatch_events.__module__
        family = (handle_mod.__name__, *handle_mod._SESSION_HANDLE_OWNERS)
        src = "\n".join(
            inspect.getsource(sys.modules[name])
            for name in (loop_owner, *(name for name in family if name != loop_owner))
        )
        roster_at = src.index("kind=EVENT_SUBAGENT_LIST,")
        roster_window = src[roster_at : roster_at + 300]
        assert "runtime_global=msg.fanout_no_owner" in roster_window, (
            "the subagent roster must keep the stall clock's lone-session-owns "
            "semantics, not the report path's strict ownership test"
        )
        assert src.count("runtime_global=not self._owns_mcp_frame(msg)") == 3, (
            "exactly the three MCP report event constructions use the strict "
            "ownership test; the roster is not one of them"
        )


class TestBothTransportsAreReached:
    """The reach must work for BOTH providers.

    ``AcpSessionProvider`` has no inner ``.client``, unlike ``AcpProvider``, so reaching
    through it would drop the report and the panel would show host-configured dots.
    """

    @staticmethod
    def _report():
        return McpSessionReport()

    def test_a_provider_with_no_inner_client_still_reports(self):
        # Shape of AcpSessionProvider: the accessor is on the provider itself and
        # there is deliberately no `.client` to reach through.
        report = self._report()
        report.begin_session([{"name": "kirocrew-core"}])
        report.record_frame(_ready_frame("kirocrew-core"), owned=True)
        provider = SimpleNamespace(mcp_session_report=lambda: report)
        assert not hasattr(provider, "client")

        slot = _ChatSlot("s1")
        state = MagicMock()
        _publish_session_mcp_report(state, slot, provider)

        payload = slot.mcp_report_payload()
        assert payload is not None, "the shared runtime's provider must be reachable"
        assert payload["ready"] == ["kirocrew-core"]

    def test_a_provider_with_an_inner_client_reports_too(self):
        # Shape of AcpProvider: it also answers the call itself, by delegating.
        report = self._report()
        report.begin_session([{"name": "kirocrew-core"}])
        report.record_frame(_ready_frame("kirocrew-core"), owned=True)
        inner = SimpleNamespace(mcp_session_report=lambda: report)
        provider = SimpleNamespace(client=inner, mcp_session_report=lambda: report)

        slot = _ChatSlot("s2")
        _publish_session_mcp_report(MagicMock(), slot, provider)

        payload = slot.mcp_report_payload()
        assert payload is not None and payload["ready"] == ["kirocrew-core"]


class TestReportFrameFloor:
    """The raw notification buffer must not carry frames across attempts either.

    A failed ``session/load`` leaves notifications that the fallback ``session/new``
    drains. The buffer itself is kept, since OAuth and config captures still need it;
    only the report's view is floored.
    """

    @staticmethod
    def _client():
        client = AcpClient.__new__(AcpClient)
        client._mcp_notifications = []
        client._mcp_report = McpSessionReport()
        client._mcp_report_frame_floor = 0
        return client

    def test_the_floor_lands_above_the_failed_attempts_frames(self):
        client = self._client()
        # Two notifications buffered while the session/load attempt was in flight.
        client._mcp_notifications.extend([_ready_frame("from-load"), _ready_frame("also-load")])

        client._begin_session_report([{"name": "fresh"}])

        assert client._mcp_report_frame_floor == 2
        payload = client._mcp_report.payload()
        assert payload is not None and payload["configured"] == ["fresh"]

    def test_the_drain_gates_the_report_write_on_the_floor(self):
        # No cheap behavioural route into _drain_notifications (it needs a live
        # client), so this pins the one line the leak lives on. The OAuth and
        # config captures above it must stay UNgated.
        import inspect
        import sys

        from kiro_crew.acp import client as client_mod

        src = "".join(
            inspect.getsource(sys.modules[name])
            for name in (client_mod.__name__, *client_mod._CLIENT_OWNERS)
        )
        marker = "if idx >= self._mcp_report_frame_floor:"
        assert marker in src, (
            "the buffered drain records into the report without the attempt floor, "
            "so a failed session/load's frames reach the replacement session"
        )
        window = src[max(0, src.index(marker) - 600) : src.index(marker)]
        for ungated in ("_capture_oauth(msg)", "_capture_config_update(msg)"):
            assert ungated in window, f"{ungated} must run for every frame, floored or not"


class TestSerializerDropsOrphanedReport:
    """The single enforcement point: a report must describe the CURRENT session.

    Teardown paths are many and a new one would skip a clear, and a reset reuses the
    key, so liveness is not enough. The serializer shared by REST and WS snapshots
    checks session identity.
    """

    @staticmethod
    def _state_with_slot(live_id: str | None, *, stamped: str = "sid-1"):
        from kiro_crew.dashboard.state import DashboardState

        state = DashboardState.__new__(DashboardState)
        slot = _ChatSlot("s1")
        slot.set_mcp_report({"ready": ["a"]}, stamped)
        state._slots = {"s1": slot}
        provider = None if live_id is None else SimpleNamespace(session_id=live_id)
        state.sessions = SimpleNamespace(get_provider=lambda _k: provider)
        state.serialize_slot = lambda s, **kw: s.to_dict()
        return state, slot

    def test_report_survives_while_its_own_session_is_live(self):
        state, slot = self._state_with_slot("sid-1")
        payloads = state.serialize_slots()
        assert slot.mcp_report_payload() == {"ready": ["a"]}
        assert payloads[0]["mcp_report"] == {"ready": ["a"]}

    def test_report_is_dropped_once_the_session_is_gone(self):
        state, slot = self._state_with_slot(None)
        payloads = state.serialize_slots()
        assert slot.mcp_report_payload() is None
        assert payloads[0]["mcp_report"] is None

    def test_report_is_dropped_when_the_session_was_REPLACED(self):
        # The case a liveness check cannot see, and the one a project change
        # produces: reset recreates a session under the same key, so something
        # IS alive — just not the session this payload was taken under.
        state, slot = self._state_with_slot("sid-2", stamped="sid-1")
        payloads = state.serialize_slots()
        assert slot.mcp_report_payload() is None
        assert payloads[0]["mcp_report"] is None

    def test_a_mid_turn_rebind_does_not_clear_the_live_turns_report(self):
        # A cron injection reassigns ``linked_session_key`` on a live slot with
        # no ``running`` gate. The report describes the session the in-flight
        # turn is RUNNING on; resolving the reassigned routing instead reads a
        # different provider (or none), mismatches, and clears a live session's
        # report mid-turn. The turn's own key must win — the same rule turn
        # cancellation follows.
        from kiro_crew.dashboard.state import DashboardState

        state = DashboardState.__new__(DashboardState)
        slot = _ChatSlot("s1")
        slot.set_mcp_report({"ready": ["a"]}, "sid-1")
        slot._active_turn_session_key = "dashboard:s1"
        slot.linked_session_key = "cron:job-9"  # rebound mid-turn
        state._slots = {"s1": slot}
        providers = {"dashboard:s1": SimpleNamespace(session_id="sid-1")}
        state.sessions = SimpleNamespace(get_provider=lambda k: providers.get(k))
        state.serialize_slot = lambda s, **kw: s.to_dict()
        payloads = state.serialize_slots()
        assert slot.mcp_report_payload() == {"ready": ["a"]}
        assert payloads[0]["mcp_report"] == {"ready": ["a"]}

    def test_a_published_report_survives_its_own_serialize(self):
        # The end-to-end binding, and the one a stamped-by-hand test cannot show:
        # publish must record the identity the serializer will ask for. Stamping
        # nothing there makes the serializer drop the report on EVERY snapshot —
        # the feature silently gone while both halves look correct in isolation.
        from kiro_crew.dashboard.state import DashboardState

        report = McpSessionReport()
        report.begin_session([{"name": "kirocrew-core"}])
        report.record_frame(_ready_frame("kirocrew-core"), owned=True)
        provider = SimpleNamespace(session_id="sid-live", mcp_session_report=lambda: report)

        slot = _ChatSlot("s1")
        _publish_session_mcp_report(MagicMock(), slot, provider)

        state = DashboardState.__new__(DashboardState)
        state._slots = {"s1": slot}
        state.sessions = SimpleNamespace(get_provider=lambda _k: provider)
        state.serialize_slot = lambda s, **kw: s.to_dict()
        payloads = state.serialize_slots()

        assert payloads[0]["mcp_report"] is not None, (
            "publish did not stamp the identity the serializer asks for, so the "
            "report is dropped on every snapshot"
        )
        assert payloads[0]["mcp_report"]["ready"] == ["kirocrew-core"]

    def test_a_channel_slot_is_checked_on_its_linked_key(self):
        # A channel-born slot's turns run on the channel's own session, so
        # checking the dashboard-derived key would find no provider and blank a
        # live report.
        state, slot = self._state_with_slot("sid-1")
        slot.linked_session_key = "slack:1700000000.1"
        asked: list[str] = []

        def _get(key: str):
            asked.append(key)
            return SimpleNamespace(session_id="sid-1")

        state.sessions = SimpleNamespace(get_provider=_get)
        state.serialize_slots()
        assert asked == ["slack:1700000000.1"]
        assert slot.mcp_report_payload() == {"ready": ["a"]}

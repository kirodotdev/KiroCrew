"""Tests for surfacing channel-originated sessions as dashboard chat slots.

Covers the eligibility rules (recency window, closed, ephemeral memory modes,
pin/folder exemption), the slot-creation/binding behaviour, and the async
reconcile pass.

A channel tab is bound to its session key (``linked_session_key``), so fixtures key
metadata on that key, never on the slot name derived from it.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state
from redaction_structured_cases import github_classic

from kiro_crew.dashboard import channel_slots
from kiro_crew.history import _safe_key
from kiro_crew.history_listing_index import SessionListingIndex
from kiro_crew.history_projection import METADATA_LINE_READABLE
from kiro_crew.history_search import SessionCatalogProjection
from kiro_crew.messaging.link import (
    channel_namespace_of,
    is_channel_session_key,
)
from kiro_crew.session_surface import has_dashboard_surface

# Shared time origin for session stamps. Captured at import, so any test whose
# production path reads the LIVE clock must also pin that clock to NOW (see
# ``frozen_clock``) — otherwise eligibility decays with elapsed shard time and
# the module fails deterministically once a shard runs past the recency window.
NOW = time.time()


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin ``time.time`` to the module's NOW for tests of the real reconcile pass.

    ``reconcile_channel_slots`` reads the live clock while fixtures stamp the
    import-time NOW; freezing it keeps ``== 0`` assertions from passing vacuously.
    """
    monkeypatch.setattr(time, "time", lambda: NOW)


@pytest.fixture
def dashboard_state(tmp_path: Any) -> Any:
    """DashboardState with mocked services and a real (empty) ConversationLog.

    ``sessions`` is a MagicMock whose auto-created attributes are truthy, so the
    channel-key resolver is pinned to the empty-session-map answer (``""``) —
    otherwise a slot could silently bind to a Mock. Call :func:`_map_stems` in
    tests that need the resolution to succeed.
    """
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    return state


def _session(key: str, *, modified: float | None = None, **extra: Any) -> dict[str, Any]:
    return {"key": key, "title": "", "modified": modified if modified is not None else NOW, **extra}


def _map_stems(state: Any, *keys: str) -> None:
    """Make *state*'s session manager resolve *keys* from their filename stems.

    Mirrors ``SessionManager.channel_key_for_stem``: the reconciler can only bind
    a tab to a key the session map actually holds, because ``history._safe_key``
    folds every ``:`` to ``_`` and that fold is not reversible.
    """
    mapping = {_safe_key(k): k for k in keys}
    state.sessions.channel_key_for_stem = lambda stem: mapping.get(stem, "")


class TestChannelKeyPredicates:
    def test_recognizes_every_channel_namespace(self) -> None:
        for key in (
            "slack:1785370133.085469",
            "discord:kirocrew:direct:U1",
            "telegram:kirocrew:direct:U1",
            "whatsapp:kirocrew:direct:U1",
            "webex:kirocrew:direct:U1",
            "wecom:kirocrew:direct:U1",
            "teams:kirocrew:direct:U1",
            "weixin:kirocrew:direct:U1",
            "unified:kirocrew",
        ):
            assert is_channel_session_key(key), key

    def test_recognizes_the_persisted_filename_stem_form(self) -> None:
        """list_sessions() reports the stem, where _safe_key folded ':' -> '_'.

        Missing this is why the reconciler saw zero channel sessions in a real
        instance while every synthetic ``slack:`` fixture passed.
        """
        assert is_channel_session_key("slack_1785370133.085469")
        assert is_channel_session_key("discord_kirocrew_direct_U1")
        assert is_channel_session_key("unified_kirocrew")
        assert channel_namespace_of("slack_1.1") == "slack"
        assert channel_slots.channel_label("slack_1.1") == "Slack"

    def test_rejects_non_channel_namespaces(self) -> None:
        for key in (
            "dashboard:chat-1-123",
            "cron:abc123",
            "hook:default:1",
            "subagent:xyz",
            "channel:general",
            "dashboard_chat-1-123",
            "cron_abc123",
            "",
            "slackish:1.2",
            "slackish_1.2",
        ):
            assert not is_channel_session_key(key), key

    def test_namespace_of(self) -> None:
        assert channel_namespace_of("slack:1.2") == "slack"
        assert channel_namespace_of("teams:a:direct:b") == "teams"
        assert channel_namespace_of("cron:x") == ""

    def test_labels(self) -> None:
        assert channel_slots.channel_label("slack:1.2") == "Slack"
        assert channel_slots.channel_label("wecom:a:direct:b") == "WeCom"
        assert channel_slots.channel_label("dashboard:chat-1") == "Channel"


class TestEligibility:
    def test_dashboard_and_cron_sessions_are_never_eligible(self) -> None:
        sessions = [_session("dashboard:chat-1-1"), _session("cron:abc")]
        out = channel_slots.eligible_channel_sessions(sessions, metadata={}, cutoff=None)
        assert out == []

    def test_recent_channel_session_is_eligible(self) -> None:
        sessions = [_session("slack:1785370133.085469")]
        out = channel_slots.eligible_channel_sessions(sessions, metadata={}, cutoff=NOW - 1800)
        assert [s["key"] for s in out] == ["slack:1785370133.085469"]

    def test_stale_channel_session_is_filtered(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 7200)]
        out = channel_slots.eligible_channel_sessions(sessions, metadata={}, cutoff=NOW - 1800)
        assert out == []

    def test_zero_window_disables_recency_filter(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 999999)]
        out = channel_slots.eligible_channel_sessions(sessions, metadata={}, cutoff=None)
        assert len(out) == 1

    def test_pinned_survives_the_window(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 7200)]
        out = channel_slots.eligible_channel_sessions(
            sessions, metadata={"slack:1.1": {"pinned": True}}, cutoff=NOW - 1800
        )
        assert len(out) == 1

    @pytest.mark.parametrize(
        ("snoozed_until", "room", "kept"),
        [
            (NOW + 3600, True, True),
            (NOW - 3600, True, True),
            (NOW + 3600, False, False),
            (True, True, False),
            ("soon", True, False),
        ],
        ids=["due-later", "already-due", "no-room", "bool", "string"],
    )
    def test_snoozed_survives_the_window_while_there_is_room(
        self, snoozed_until: object, room: bool, kept: bool
    ) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 7200)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"snoozed_until": snoozed_until}},
            cutoff=NOW - 1800,
            snooze_room=room,
        )
        assert bool(out) is kept

    def test_foldered_survives_the_window(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 7200)]
        out = channel_slots.eligible_channel_sessions(
            sessions, metadata={"slack:1.1": {"folder_id": "f1"}}, cutoff=NOW - 1800
        )
        assert len(out) == 1

    def test_a_closed_session_with_no_known_close_instant_is_never_resurfaced(self) -> None:
        """A close with no known instant must stick — fail toward the dismissal.

        (With a ``closed_at`` stamp or a file mtime the close can be outrun by
        newer channel activity — see ``TestCloseReactivation``.)
        """
        sessions = [_session("slack:1.1")]
        out = channel_slots.eligible_channel_sessions(
            sessions, metadata={"slack:1.1": {"closed": True}}, cutoff=NOW - 1800
        )
        assert out == []

    def test_metadata_under_the_derived_slot_key_is_ignored(self) -> None:
        """One key per conversation.

        The tab and the channel thread share the conversation's own session key,
        so nothing is written under the slot name derived from it. A stray flag
        there belongs to no conversation and must not hide this one.
        """
        sessions = [_session("slack:1.1")]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"dashboard:slack_1.1": {"closed": True}},
            cutoff=NOW - 1800,
        )
        assert [s["key"] for s in out] == ["slack:1.1"]

    def test_slot_name_is_the_channel_key_folded_to_the_filename_charset(self) -> None:
        assert channel_slots.channel_slot_name("slack:1.1") == "slack_1.1"
        assert channel_slots.channel_slot_name("discord:kirocrew:direct:U1") == (
            "discord_kirocrew_direct_U1"
        )

    def test_closed_beats_pinned(self) -> None:
        sessions = [_session("slack:1.1")]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "pinned": True}},
            cutoff=None,
        )
        assert out == []

    @pytest.mark.parametrize("mode", ["incognito", "temporary", "INCOGNITO"])
    def test_ephemeral_threads_are_skipped(self, mode: str) -> None:
        sessions = [_session("slack:1.1")]
        out = channel_slots.eligible_channel_sessions(
            sessions, metadata={"slack:1.1": {"memory_mode": mode}}, cutoff=None
        )
        assert out == []

    @pytest.mark.parametrize("mode", ["incognito", "temporary"])
    def test_ephemeral_detected_from_listing_too(self, mode: str) -> None:
        """The listing carries memory_mode as well; either source disqualifies."""
        sessions = [_session("slack:1.1", memory_mode=mode)]
        out = channel_slots.eligible_channel_sessions(sessions, metadata={}, cutoff=None)
        assert out == []


class TestCloseReactivation:
    """A close stands only until channel-side activity outruns it."""

    def test_activity_after_close_resurfaces(self) -> None:
        """The person kept talking on the channel after the tab was closed."""
        sessions = [_session("slack:1.1", modified=NOW)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
            cutoff=None,
        )
        assert [s["key"] for s in out] == ["slack:1.1"]

    def test_close_newer_than_activity_stands(self) -> None:
        """No channel activity since the close — the dismissal holds."""
        sessions = [_session("slack:1.1", modified=NOW - 600)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "closed_at": NOW}},
            cutoff=None,
        )
        assert out == []

    def test_close_at_exactly_the_activity_instant_stands(self) -> None:
        """Strictly-newer comparison: a tie is not new activity."""
        sessions = [_session("slack:1.1", modified=NOW)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "closed_at": NOW}},
            cutoff=None,
        )
        assert out == []

    def test_legacy_close_falls_back_to_file_mtime(self) -> None:
        """A pre-stamp `closed` flag uses the transcript's mtime as the close
        instant — the closing save is what last wrote that file."""
        sessions = [_session("slack:1.1", modified=NOW)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True}},
            cutoff=None,
            mtimes={"slack:1.1": NOW - 600},
        )
        assert [s["key"] for s in out] == ["slack:1.1"]

    def test_legacy_close_with_stale_mtime_stands(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW - 600)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True}},
            cutoff=None,
            mtimes={"slack:1.1": NOW},
        )
        assert out == []

    def test_garbage_closed_at_falls_back_to_mtime(self) -> None:
        sessions = [_session("slack:1.1", modified=NOW)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "closed_at": "not-a-number"}},
            cutoff=None,
            mtimes={"slack:1.1": NOW - 600},
        )
        assert len(out) == 1

    def test_reactivated_session_still_respects_the_recency_window(self) -> None:
        """Outrunning the close does not exempt a session from the cutoff."""
        sessions = [_session("slack:1.1", modified=NOW - 7200)]
        out = channel_slots.eligible_channel_sessions(
            sessions,
            metadata={"slack:1.1": {"closed": True, "closed_at": NOW - 99999}},
            cutoff=NOW - 1800,
        )
        assert out == []


class TestSurfaceChannelSession:
    def test_creates_slot_seeded_with_the_conversation(self, dashboard_state: Any) -> None:
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1785370133.085469", title="Ship the thing"),
            {},
            [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
        )
        assert slot is not None
        # Deterministic name = the session key folded to the filename charset.
        assert slot.key == "slack_1785370133.085469"
        assert slot.title == "Ship the thing"
        assert [m["content"] for m in slot.messages] == ["hi", "hello"]

    @pytest.mark.parametrize(
        "meta,agent", [({}, "shop-helper"), ({"agent": "sales-agent"}, "sales-agent")]
    )
    def test_a_line_without_an_agent_leaves_it_to_the_session_key(
        self, dashboard_state: Any, meta: dict[str, str], agent: str
    ) -> None:
        """Else the tab starts the chat's session on the default agent."""
        key = "whatsapp:shop-helper:direct:447700900000@s.whatsapp.net"
        slot = channel_slots.surface_channel_session(
            dashboard_state, _session(_safe_key(key)), meta, [], session_key=key
        )
        assert slot is not None
        assert slot.agent == agent

    def test_binds_the_slot_to_the_real_channel_session_key(self, dashboard_state: Any) -> None:
        """The tab IS the conversation, not a picture of it: a reply typed in it
        runs on the channel's own session and lands in the channel transcript,
        which only holds while the slot carries that key.
        """
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack_1.1"),
            {},
            [],
            session_key="slack:1.1",
        )
        assert slot is not None
        assert slot.key == "slack_1.1"
        assert slot.linked_session_key == "slack:1.1"

    @pytest.mark.parametrize(
        "live",
        [
            "whatsapp:+15551234567",
            "imessage:user@example.com",
            "discord:crew_agent:direct:user_1",
            "teams:19:meeting_abc@thread.v2",
            "webex:user@example.com",
            "wecom:crew_agent:direct:user_1",
        ],
    )
    @pytest.mark.parametrize("meta", [{}, {"agent": "sales-agent"}])
    def test_an_unbound_survivor_is_healed_from_the_trusted_map(
        self, dashboard_state: Any, live: str, meta: dict[str, str]
    ) -> None:
        """A slot surfaced unbound is rebound once the map can answer for its stem.

        The reconciler returned early for an already-present slot, so a slot surfaced
        without a resolvable key stayed silent until someone re-linked it by hand.
        Parametrised across the reply-token-bound transports as well, because those go
        quiet on the same path and a Slack-only proof leaves them unestablished.

        The key then names the agent too, for a line that names none: else the tab's next
        message starts the chat's session on the default agent.
        """
        from kiro_crew.history import transcript_stem
        from kiro_crew.messaging.link import session_key_agent

        assert channel_slots.is_channel_session_key(live), f"precondition: {live} is a channel key"
        stem = transcript_stem(live)

        # The pass that cannot resolve the key leaves the slot unbound.
        created = channel_slots.surface_channel_session(
            dashboard_state, _session(stem), meta, [], session_key=""
        )
        assert created is not None and created.linked_session_key == ""
        assert created.agent == meta.get("agent", "")
        created._dirty = False

        channel_slots.surface_channel_session(
            dashboard_state, _session(stem), meta, [], session_key=live
        )
        assert created.linked_session_key == live, "the trusted map answer did not heal the slot"
        assert created._dirty, "an unflagged heal is lost on restart, so the silence would repeat"
        assert created.agent == meta.get("agent", session_key_agent(live))

    def test_a_slot_without_channel_provenance_is_never_rebound(self, dashboard_state: Any) -> None:
        """A NAME is not provenance, and the rebind reaches an existing slot whoever made it.

        Any caller can create a slot named for a live channel stem. Binding on the name
        alone would route that tab's later turns into the channel's conversation, so the
        rebind requires the marker only a channel path sets.
        """
        from kiro_crew.history import transcript_stem

        live = "slack:1785370133.085469"
        stem = transcript_stem(live)
        impostor = dashboard_state.get_or_create_slot(name=channel_slots.channel_slot_name(stem))
        assert not impostor.channel_origin, "precondition: a plain caller sets no provenance"
        assert impostor.linked_session_key == "", "precondition: the impostor starts unbound"

        channel_slots.surface_channel_session(
            dashboard_state, _session(stem), {}, [], session_key=live
        )

        assert (
            impostor.linked_session_key == ""
        ), "a slot with no channel provenance was bound to a channel conversation"

    def test_reconciles_an_interrupted_local_turn_marker(self, dashboard_state: Any) -> None:
        """A dashboard turn on a channel-surfaced slot leaves its in-flight marker
        on the channel transcript's metadata line; surfacing is that slot's only
        restore path, so it converts a leftover marker like the dashboard ones."""
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.1", title="Interrupted channel turn"),
            {"turn_in_flight_generation": 17},
            [
                {"role": "user", "content": "inspect it"},
                {"role": "assistant", "content": "partial result"},
                {"role": "tool", "content": "read complete", "meta": {"done": True}},
            ],
            session_key="slack:1.1",
        )

        assert slot is not None
        assert slot.to_dict()["interrupted"] is True
        assert slot.messages[-1]["meta"]["kind"] == "gateway_restart_interruption"
        assert slot._turn_in_flight_generation == 0
        assert slot._dirty is True
        # Past the window boundary, so the next save writes the row.
        assert slot._disk_window_len == len(slot.messages) - 1

    def test_an_unresolvable_session_key_surfaces_the_slot_unbound(
        self, dashboard_state: Any
    ) -> None:
        """The filename fold is not reversible, so a caller that cannot resolve
        the key must not invent one: the tab shows the history without claiming
        to be two-way, rather than routing replies to a session the channel
        never reads."""
        slot = channel_slots.surface_channel_session(dashboard_state, _session("slack_1.1"), {}, [])
        assert slot is not None
        assert slot.linked_session_key == ""

    def test_refuses_to_bind_to_a_non_channel_session_key(self, dashboard_state: Any) -> None:
        """Only a channel key can be the far side of a channel tab — anything
        else would answer the user from an unrelated conversation."""
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.1"),
            {},
            [],
            session_key="dashboard:chat-1-1",
        )
        assert slot is not None
        assert slot.linked_session_key == ""

    def test_untitled_session_falls_back_to_the_channel_label(self, dashboard_state: Any) -> None:
        slot = channel_slots.surface_channel_session(
            dashboard_state, _session("teams:a:direct:b"), {}, []
        )
        assert slot is not None
        assert slot.title == "Teams"
        assert slot._titled is False

    def test_is_idempotent(self, dashboard_state: Any) -> None:
        info = _session("slack:1.1", title="T")
        first = channel_slots.surface_channel_session(dashboard_state, info, {}, [])
        second = channel_slots.surface_channel_session(dashboard_state, info, {}, [])
        assert first is not None
        assert second is None, "second pass must be a no-op"
        assert len(dashboard_state._slots) == 1

    def test_an_existing_slot_is_never_re_seeded(self, dashboard_state: Any) -> None:
        """A slot the restore path already rebuilt owns its window — seeding a
        second copy of the transcript on top of it would duplicate every turn."""
        existing = dashboard_state.get_or_create_slot(name="slack_1.1")
        existing.append("user", "already here", "msg msg-u", broadcast=False)
        existing.drain()
        assert (
            channel_slots.surface_channel_session(
                dashboard_state,
                _session("slack:1.1"),
                {},
                [{"role": "user", "content": "should not be duplicated"}],
                session_key="slack:1.1",
            )
            is None
        )
        assert [m["content"] for m in existing.messages] == ["already here"]
        assert list(dashboard_state._slots) == ["slack_1.1"]

    def test_ignores_non_channel_keys(self, dashboard_state: Any) -> None:
        assert (
            channel_slots.surface_channel_session(
                dashboard_state, _session("dashboard:chat-1-1"), {}, []
            )
            is None
        )
        assert dashboard_state._slots == {}

    def test_applies_metadata(self, dashboard_state: Any) -> None:
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.1"),
            {
                "agent": "kirocrew",
                "model": "claude-opus-5",
                "workspace": "default",
                "project": "p1",
                "folder_id": "f1",
                "pinned": True,
                "created_at": "2026-07-30T00:00:00Z",
            },
            [],
        )
        assert slot is not None
        assert slot.agent == "kirocrew"
        assert slot.model == "claude-opus-5"
        assert slot.project == "p1"
        assert slot.folder_id == "f1"
        assert slot.pinned is True
        assert slot.created_at == "2026-07-30T00:00:00Z"

    def test_restores_model_and_reasoning_effort_through_shared_helper(
        self, dashboard_state: Any
    ) -> None:
        """Channel surfacing hydrates model fields through the same helper as
        the persistence loaders and History resume: reasoning_effort comes
        back, and a non-string model (metadata is agent-writable) is dropped
        instead of being assigned raw.
        """
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.1"),
            {"model": "claude-opus-5", "reasoning_effort": "high"},
            [],
        )
        assert slot is not None
        assert slot.model == "claude-opus-5"
        assert slot.reasoning_effort == "high"

        tampered = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.2"),
            {"model": {"not": "a string"}, "reasoning_effort": "not-an-effort"},
            [],
        )
        assert tampered is not None
        assert tampered.model == ""
        assert tampered.reasoning_effort == ""

    def test_redacts_titles_and_messages(self, dashboard_state: Any) -> None:
        secret = github_classic(seed=141)
        slot = channel_slots.surface_channel_session(
            dashboard_state,
            _session("slack:1.1", title=f"key {secret}"),
            {},
            [{"role": "assistant", "content": f"token {secret}"}],
        )
        assert slot is not None
        assert secret not in slot.title
        assert secret not in slot.messages[0]["content"]


class _FakeLog:
    def __init__(self, sessions: list[dict[str, Any]], meta: dict[str, dict[str, Any]]) -> None:
        self._sessions = sessions
        self._meta = meta
        #: keys get_metadata was invoked for, in order.
        self.meta_reads: list[str] = []
        self.message_reads: list[str] = []
        #: key -> file mtime, consulted as the fallback close instant. Unset
        #: keys report None (file absent), which keeps a legacy close standing.
        self.mtimes: dict[str, float] = {}
        #: keys clear_closed was invoked for, in order.
        self.cleared: list[str] = []
        #: every clear_closed invocation: (key, only_if_closed_before, outcome).
        self.clear_calls: list[tuple[str, float | None, str]] = []
        #: key -> transcript. Unset keys read empty.
        self.transcripts: dict[str, list[dict[str, Any]]] = {
            s["key"]: [{"role": "user", "content": f"msg for {s['key']}"}] for s in sessions
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        return list(self._sessions)

    def list_sessions_status(self) -> tuple[list[dict[str, Any]], bool]:
        # Routed through list_sessions so a test that patches it on the instance
        # still drives the reconciler's listing.
        return self.list_sessions(), True

    def get_metadata(self, key: str) -> dict[str, Any]:
        self.meta_reads.append(key)
        return dict(self._meta.get(key, {}))

    def get_metadata_status(self, key: str) -> tuple[dict[str, Any], bool]:
        return self.get_metadata(key), True

    def metadata_line_state(self, key: str) -> str:
        return METADATA_LINE_READABLE

    def mtime_of(self, key: str) -> float | None:
        return self.mtimes.get(key)

    def clear_closed(self, key: str, *, only_if_closed_before: float | None = None) -> None:
        meta = self._meta.get(key, {})
        if only_if_closed_before is not None and "closed" in meta:
            raw = meta.get("closed_at")
            try:
                close_time = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                close_time = None
            if close_time is None:
                close_time = self.mtimes.get(key)
            if close_time is not None and close_time >= only_if_closed_before:
                self.clear_calls.append((key, only_if_closed_before, "spared"))
                return
        self.cleared.append(key)
        self.clear_calls.append((key, only_if_closed_before, "cleared"))
        meta.pop("closed", None)
        meta.pop("closed_at", None)

    def read_messages(self, key: str) -> list[dict[str, Any]]:
        self.message_reads.append(key)
        return list(self.transcripts.get(key, []))


@pytest.mark.usefixtures("frozen_clock")
class TestReconcilePass:
    def test_an_old_snoozed_session_is_surfaced_with_its_snooze_and_its_wake_fires(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import session_snooze, snooze_values

        due = NOW + 3600
        dashboard_state.conversation_log = _FakeLog(
            [
                _session("slack:1.1", modified=NOW - 99999),
                _session("slack:2.2", modified=NOW - 99999),
            ],
            # The real log folds both spellings onto one file; the fake needs both keys,
            # because the wake reads the line under the slot's own transcript key.
            {
                "slack:1.1": {"snoozed_until": due, "snooze_woke_at": NOW - 86400},
                "slack_1.1": {"snoozed_until": due, "snooze_woke_at": NOW - 86400},
            },
        )
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        slot = dashboard_state._slots["slack_1.1"]
        assert (slot.snoozed_until, slot.snooze_woke_at) == (due, NOW - 86400)

        written: list[dict[str, Any]] = []
        log = dashboard_state.conversation_log

        def _write(key: str, fields: dict, guard: Any, **kwargs: Any) -> bool:
            assert guard(log.get_metadata(key))
            written.append(fields)
            kwargs["after_commit_under_lock"]()
            return True

        monkeypatch.setattr(log, "update_metadata_if", _write, raising=False)
        monkeypatch.setattr(snooze_values, "clock", lambda: due)
        assert asyncio.run(session_snooze.wake_due_sessions(dashboard_state)) == ["slack_1.1"]
        # The wake writes the pair's two keys and nothing else.
        assert written == [{"snoozed_until": None, "snooze_woke_at": due}]
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, due)

    def test_one_pass_builds_no_more_snoozed_sessions_than_the_room_holds(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each build of a session kept only by its snooze reads the live count first.

        The count rises with every build, so two old snoozed sessions on a count one
        below the cap build one. A pinned old session is outside the bound.
        """
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        old = NOW - 99999
        snoozed = {"snoozed_until": NOW + 3600}
        dashboard_state.conversation_log = _FakeLog(
            [
                _session("slack:1.1", modified=old),
                _session("slack:2.2", modified=old),
                _session("slack:3.3", modified=old),
            ],
            {"slack:1.1": snoozed, "slack:2.2": snoozed, "slack:3.3": {"pinned": True}},
        )
        built = 0
        real_surface = channel_slots.surface_channel_session

        def _counting_surface(*args: Any, **kwargs: Any) -> Any:
            nonlocal built
            slot = real_surface(*args, **kwargs)
            built += 1 if slot else 0
            return slot

        monkeypatch.setattr(channel_slots, "surface_channel_session", _counting_surface)
        dashboard_state.live_slot_count = lambda: MAX_LIVE_SLOTS - 1 + built  # type: ignore[method-assign]
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 2
        # The first snoozed session took the last place. The pinned one still builds at
        # the cap, and the second snoozed one waits for a later pass.
        assert {k for k in dashboard_state._slots if k.startswith("slack_")} == {
            "slack_1.1",
            "slack_3.3",
        }

    def test_a_place_taken_during_the_pass_stops_a_snooze_only_build(
        self, dashboard_state: Any
    ) -> None:
        """The room is counted before the transcript reads. A session created
        during them takes the last place, so the tab only its snooze keeps waits
        for a later pass, while a pinned one still builds."""
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        old = NOW - 99999
        log = _FakeLog(
            [_session("slack:1.1", modified=old), _session("slack:2.2", modified=old)],
            {"slack:1.1": {"snoozed_until": NOW + 3600}, "slack:2.2": {"pinned": True}},
        )
        dashboard_state.conversation_log = log
        dashboard_state.live_slot_count = lambda: MAX_LIVE_SLOTS - 1  # type: ignore[method-assign]
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        real_read = log.read_messages

        def _read_then_fill_the_room(key: str) -> Any:
            dashboard_state.live_slot_count = lambda: MAX_LIVE_SLOTS  # type: ignore[method-assign]
            return real_read(key)

        log.read_messages = _read_then_fill_the_room  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert {k for k in dashboard_state._slots if k.startswith("slack_")} == {"slack_2.2"}

    def test_default_filing_keeps_snoozed_sessions_under_the_live_cap(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A session that only its snooze keeps is surfaced without default filing."""
        from channel_folders_helpers import _write_config

        from kiro_crew.dashboard import channel_folders
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        _write_config("discord", "Discord")
        asyncio.run(channel_folders.ensure_channel_folder(dashboard_state, "discord", "Discord"))
        old = NOW - 99999
        keys = ["discord:kirocrew:direct:U1", "discord:kirocrew:direct:U2"]
        snoozed = {"snoozed_until": NOW + 3600}
        log = _FakeLog([_session(k, modified=old) for k in keys], {k: dict(snoozed) for k in keys})
        filed: list[str] = []

        def _update_metadata_if(key: str, fields: dict, guard: Any, **_kw: Any) -> bool:
            if not guard(log.get_metadata(key)):
                return False
            filed.append(key)
            log._meta.setdefault(key, {}).update(fields)
            return True

        log.update_metadata_if = _update_metadata_if  # type: ignore[attr-defined]
        dashboard_state.conversation_log = log
        built = 0
        real_surface = channel_slots.surface_channel_session

        def _counting_surface(*args: Any, **kwargs: Any) -> Any:
            nonlocal built
            slot = real_surface(*args, **kwargs)
            built += 1 if slot else 0
            return slot

        monkeypatch.setattr(channel_slots, "surface_channel_session", _counting_surface)
        dashboard_state.live_slot_count = lambda: MAX_LIVE_SLOTS - 1 + built  # type: ignore[method-assign]
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        names = {channel_slots.channel_slot_name(k): k for k in keys}
        [built_name] = [n for n in names if n in dashboard_state._slots]
        assert dashboard_state._slots[built_name].folder_id == ""
        assert filed == []
        for key in keys:
            assert "folder_id" not in log._meta[key]
            assert "channel_folder_filed" not in log._meta[key]

    def test_a_filing_await_cannot_take_a_snoozed_build_past_the_live_cap(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from channel_folders_helpers import _write_config

        from kiro_crew.dashboard import channel_folders
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        _write_config("discord", "Discord")
        asyncio.run(channel_folders.ensure_channel_folder(dashboard_state, "discord", "Discord"))
        key = "discord:kirocrew:direct:U1"
        log = _FakeLog(
            [_session(key, modified=NOW - 99999)],
            {key: {"snoozed_until": NOW + 3600}},
        )
        filed: list[str] = []
        taken = 0

        def _update_metadata_if(name: str, fields: dict, guard: Any, **_kw: Any) -> bool:
            nonlocal taken
            taken = 1
            if not guard(log.get_metadata(name)):
                return False
            filed.append(name)
            log._meta.setdefault(name, {}).update(fields)
            return True

        log.update_metadata_if = _update_metadata_if  # type: ignore[attr-defined]
        dashboard_state.conversation_log = log
        built = 0
        real_surface = channel_slots.surface_channel_session

        def _counting_surface(*args: Any, **kwargs: Any) -> Any:
            nonlocal built
            slot = real_surface(*args, **kwargs)
            built += 1 if slot else 0
            return slot

        monkeypatch.setattr(channel_slots, "surface_channel_session", _counting_surface)
        dashboard_state.live_slot_count = (  # type: ignore[method-assign]
            lambda: MAX_LIVE_SLOTS - 1 + built + taken
        )
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30))

        assert dashboard_state.live_slot_count() <= MAX_LIVE_SLOTS
        assert filed == []

    def test_a_recent_wake_is_not_deferred_as_snooze_only_at_the_live_cap(
        self, dashboard_state: Any
    ) -> None:
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        key = "slack:1.1"
        dashboard_state.conversation_log = _FakeLog(
            [_session(key, modified=NOW - 7200)],
            {
                key: {
                    "snoozed_until": NOW + 3600,
                    "snooze_woke_at": NOW - 60,
                }
            },
        )
        dashboard_state.live_slot_count = lambda: MAX_LIVE_SLOTS  # type: ignore[method-assign]
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        surfaced, complete = asyncio.run(channel_slots._reconcile_with_status(dashboard_state, 30))

        assert surfaced == 1
        assert complete is True
        assert "slack_1.1" in dashboard_state._slots

    def test_surfaces_eligible_and_pushes_once(self, dashboard_state: Any) -> None:
        dashboard_state.conversation_log = _FakeLog(
            [
                _session("slack:1.1"),
                _session("discord:a:direct:b"),
                _session("dashboard:chat-1-1"),
                _session("slack:2.2", modified=NOW - 99999),
            ],
            {},
        )
        pushes: list[int] = []
        dashboard_state.push_slots_update = lambda: pushes.append(1)  # type: ignore[method-assign]

        n = asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30))
        assert n == 2
        assert set(dashboard_state._slots) == {"slack_1.1", "discord_a_direct_b"}
        # get_or_create_slot broadcasts on create; the pass adds a final push so
        # a rebind-only pass (no create) still reaches connected clients.
        assert pushes, "the pass must broadcast the new slots"

    def test_an_unbound_survivor_is_rebound_by_a_full_reconcile_pass(
        self, dashboard_state: Any
    ) -> None:
        """The heal must fire from the pass, not only from a direct surface call.

        ``pending`` excludes a slot that already exists and ``_window_refresh_is_safe``
        rejects one with no linked key, so a survivor from an earlier pass reaches
        neither bucket: without the rebind bucket the pass skips it on every tick and
        the tab stays one-way for the process lifetime even once the stem resolves.
        """
        # Stem form, as list_sessions serves it: the ':' fold is what makes the session
        # map the only way back to the real key.
        log = _FakeLog([_session("slack_1.1")], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        # Pass 1: the map cannot answer for the stem, so the slot surfaces unbound.
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        slot = dashboard_state._slots["slack_1.1"]
        assert slot.linked_session_key == "", "precondition: the survivor starts unbound"
        assert slot.channel_origin, "precondition: the pass stamped channel provenance"
        slot._dirty = False
        reads_after_surface = list(log.message_reads)

        # Pass 2: the map now resolves the stem. Nothing else about the session changed.
        _map_stems(dashboard_state, "slack:1.1")
        pushes: list[int] = []
        dashboard_state.push_slots_update = lambda: pushes.append(1)  # type: ignore[method-assign]
        surfaced = asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30))

        assert surfaced == 0, "the pass surfaced no new slot, so it can only have rebound one"
        assert slot.linked_session_key == "slack:1.1", "the pass did not heal the survivor"
        assert slot._dirty, "an unflagged heal is lost on restart, so the silence would repeat"
        assert pushes, "a rebind-only pass must still reach connected clients"
        assert log.message_reads == reads_after_surface, "a rebind must not re-read the transcript"

    def test_a_rebound_pass_republishes_the_slot_to_the_surface_registry(
        self, dashboard_state: Any
    ) -> None:
        """A rebind changes the slot's effective key, so the registry must be rebuilt.

        Open-tab gates read that registry, and the reconciler's own sync keys on a
        surfaced count a rebind never increments, so the rebind must republish.
        """
        dashboard_state.conversation_log = _FakeLog([_session("slack_1.1")], {})
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        slot = dashboard_state._slots["slack_1.1"]
        assert slot.linked_session_key == "", "precondition: the survivor starts unbound"
        assert not has_dashboard_surface(
            "slack:1.1"
        ), "precondition: an unbound slot publishes its dashboard phantom, not the channel key"

        _map_stems(dashboard_state, "slack:1.1")
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert slot.linked_session_key == "slack:1.1", "precondition: the pass healed the survivor"

        assert has_dashboard_surface(
            "slack:1.1"
        ), "the rebound tab never reached the surface registry"

    def test_a_pass_never_rebinds_a_slot_without_channel_provenance(
        self, dashboard_state: Any
    ) -> None:
        """A NAME is not provenance.

        A plain tab that happens to be named for a live channel stem must not be bound
        to that conversation, or the pass would route its later turns into the channel.
        """
        dashboard_state.conversation_log = _FakeLog([_session("slack_1.1")], {})
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        impostor = dashboard_state.get_or_create_slot(name="slack_1.1")
        assert not impostor.channel_origin, "precondition: a plain caller sets no provenance"
        _map_stems(dashboard_state, "slack:1.1")

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert impostor.linked_session_key == "", "the pass bound a tab with no channel provenance"

    def test_a_pass_never_rebinds_a_slot_whose_provenance_came_only_from_disk(
        self, dashboard_state: Any
    ) -> None:
        """Persisted provenance is agent-writable, so it cannot authorize a rebind.

        ``channel_origin`` comes from the transcript, so a forged lookalike could carry it.
        The rebind also requires the in-process record that this run surfaced the slot.
        """
        dashboard_state.conversation_log = _FakeLog([_session("slack_1.1")], {})
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        forged = dashboard_state.get_or_create_slot(name="slack_1.1", channel_origin=True)
        assert forged.channel_origin, "precondition: the restore path's marker is set"
        assert (
            not forged._channel_runtime_origin
        ), "precondition: no pass surfaced this slot, so it holds no runtime provenance"
        assert forged.linked_session_key == "", "precondition: the forged slot starts unbound"
        _map_stems(dashboard_state, "slack:1.1")

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert (
            forged.linked_session_key == ""
        ), "a marker restored from an agent-writable file authorized a rebind"

    def test_a_closed_tab_is_not_reopened_by_the_next_pass(self, dashboard_state: Any) -> None:
        """Closing the tab is a statement about the conversation, and the next
        30s pass must respect it."""
        log = _FakeLog([_session("slack:1.1")], {"slack:1.1": {"closed": True}})
        # The close instant equals the last channel activity — no new activity.
        log.mtimes["slack:1.1"] = NOW
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert dashboard_state._slots == {}
        assert log.cleared == []

    def test_channel_activity_after_close_reopens_and_clears_the_flag(
        self, dashboard_state: Any
    ) -> None:
        """New channel activity outruns the close: the tab comes back, and the
        stale `closed`/`closed_at` flags are dropped so every restore path
        agrees the conversation is open."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            {"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
        )
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_1.1" in dashboard_state._slots
        assert log.cleared == ["slack:1.1"]
        assert "closed" not in log._meta["slack:1.1"]

    def test_a_surfacing_pass_refreshes_the_older_sessions_listing(
        self, dashboard_state: Any
    ) -> None:
        """A surfaced session becomes an open tab and leaves Older Sessions, which
        tabs re-read only on a ``history`` frame; a pass that surfaces nothing sends none."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            {"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
        )
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        refreshes: list[str] = []
        dashboard_state.push_listing_refresh = (  # type: ignore[method-assign]
            lambda: refreshes.append("history")
        )

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert refreshes == ["history"]

        refreshes.clear()
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert refreshes == []

    def test_legacy_close_reopens_via_file_mtime_fallback(self, dashboard_state: Any) -> None:
        """A pre-stamp `closed` flag (no closed_at) reactivates off the
        transcript's mtime — the shape of sessions closed before the stamp."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            {"slack:1.1": {"closed": True}},
        )
        log.mtimes["slack:1.1"] = NOW - 600
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_1.1" in dashboard_state._slots
        assert log.cleared == ["slack:1.1"]

    def test_stale_flags_cleared_before_the_slot_is_visible(self, dashboard_state: Any) -> None:
        """Clearing AFTER the slot broadcast races a user closing the
        just-reactivated tab — the deferred clear would erase the fresh `closed`
        and the next pass would reopen a tab the user just dismissed. The clear
        must complete before the slot exists."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            {"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
        )
        slot_present_at_clear: list[bool] = []
        orig_clear = log.clear_closed

        def _recording_clear(key: str, **kwargs: Any) -> None:
            slot_present_at_clear.append("slack_1.1" in dashboard_state._slots)
            orig_clear(key, **kwargs)

        log.clear_closed = _recording_clear  # type: ignore[method-assign]
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert slot_present_at_clear, "clear_closed must have been invoked"
        assert not any(slot_present_at_clear), "flags must be cleared before the slot is surfaced"

    def test_clears_are_scoped_to_the_snapshot_instant(self, dashboard_state: Any) -> None:
        """The reconciler must pass its snapshot instant as a compare-and-clear
        cutoff, so a `closed` written after the snapshot (user dismissal
        mid-pass, racing writer) survives the clear."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            {"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
        )
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        before = time.time()
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        after = time.time()
        assert log.clear_calls, "clear_closed must have been invoked"
        for _key, cutoff_arg, _outcome in log.clear_calls:
            assert cutoff_arg is not None, "clear must carry the snapshot cutoff"
            assert before <= cutoff_arg <= after

    def test_a_close_fresher_than_the_snapshot_survives_the_clear(
        self, dashboard_state: Any
    ) -> None:
        """A dismissal recorded after the pass's snapshot is not erased: the
        compare-and-clear spares it, and the fresh close keeps standing."""
        log = _FakeLog(
            [_session("slack:1.1", modified=NOW)],
            # Stale in the snapshot the reconciler reads...
            {"slack:1.1": {"closed": True, "closed_at": NOW - 600}},
        )
        # ...but by clear time the user has re-closed: simulate the racing
        # write by bumping closed_at to the future before delegating.
        orig_clear = log.clear_closed

        def _racing_clear(key: str, **kwargs: Any) -> None:
            meta = log._meta.get(key)
            if meta and "closed" in meta:
                meta["closed_at"] = time.time() + 3600
            orig_clear(key, **kwargs)

        log.clear_closed = _racing_clear  # type: ignore[method-assign]
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30))
        assert (
            log._meta["slack:1.1"].get("closed") is True
        ), "a close written after the snapshot must survive the stale clear"

    def test_overlapping_reconciles_are_serialized(self, dashboard_state: Any) -> None:
        """The periodic loop and a dispatcher-triggered immediate pass must not
        interleave — overlapping passes could clear flags from stale snapshots."""
        log = _FakeLog([_session("slack:1.1")], {})
        active = {"n": 0, "max": 0}
        orig_list = log.list_sessions

        def _tracking_list() -> list[dict[str, Any]]:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
            try:
                time.sleep(0.02)
                return orig_list()
            finally:
                active["n"] -= 1

        log.list_sessions = _tracking_list  # type: ignore[method-assign]
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        async def _run_two() -> None:
            await asyncio.gather(
                channel_slots.reconcile_channel_slots(dashboard_state, 30),
                channel_slots.reconcile_channel_slots(dashboard_state, 30),
            )

        asyncio.run(_run_two())
        assert active["max"] == 1, "reconcile passes must not overlap"

    def test_a_tab_closed_mid_pass_is_not_resurrected(self, dashboard_state: Any) -> None:
        """A tab resumed from History and closed while this pass's executor work
        is in flight pops the slot, so the stale `pending` verdict would recreate
        it. The close path's synchronous tombstone must be honored after the
        pass's last await."""
        log = _FakeLog([_session("slack:1.1", modified=NOW)], {})
        orig_meta = log.get_metadata

        def _close_during_pass(key: str) -> dict[str, Any]:
            # Runs in the metadata executor — after the snapshot instant, before
            # the surface loop. Simulates the user closing the tab right here.
            channel_slots.note_slot_closed(dashboard_state, "slack_1.1")
            return orig_meta(key)

        log.get_metadata = _close_during_pass  # type: ignore[method-assign]
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert "slack_1.1" not in dashboard_state._slots

    def test_a_close_just_before_the_snapshot_still_blocks(self, dashboard_state: Any) -> None:
        """The close handler pops the slot and writes the tombstone BEFORE its
        awaits (task cancellation, file lock), so a pass can snapshot still-open
        metadata after the tombstone exists. The tombstone must suppress by the
        disk flag's own rule (activity vs close instant), not by comparing
        against the pass's snapshot time."""
        # Channel activity is OLDER than the close — the dismissal stands.
        log = _FakeLog([_session("slack:1.1", modified=NOW - 60)], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        # Tombstone written before the pass even starts (close save in flight,
        # disk metadata still open).
        channel_slots.note_slot_closed(dashboard_state, "slack_1.1")

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert "slack_1.1" not in dashboard_state._slots

    def test_a_close_and_its_tombstone_check_agree_on_the_slot_key(
        self, dashboard_state: Any
    ) -> None:
        """The close path tombstones the key it popped from ``state._slots``;
        the surface loop re-derives that key from the channel session key. Both
        derivations must land on the same string or a dismissed tab silently
        reopens on the next pass. Driven through real keys on both sides — a
        hardcoded slot name on each side would agree by construction."""
        session = _session("discord:kirocrew:direct:U1", modified=NOW - 60)
        _map_stems(dashboard_state, "discord:kirocrew:direct:U1")
        dashboard_state.conversation_log = _FakeLog([session], {})
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        # Close it the way the tab-close handlers do: pop the slot, then
        # tombstone the key that was popped.
        (slot_key,) = list(dashboard_state._slots)
        dashboard_state._slots.pop(slot_key)
        channel_slots.note_slot_closed(dashboard_state, slot_key)

        assert channel_slots._tombstone_blocks(dashboard_state, session) is True
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert dashboard_state._slots == {}

    def test_channel_activity_newer_than_the_tombstone_resurfaces(
        self, dashboard_state: Any
    ) -> None:
        """A tombstone follows the same outrun rule as the disk flag: channel
        activity strictly newer than the close re-surfaces the conversation."""
        channel_slots.note_slot_closed(dashboard_state, "slack_1.1")
        # Activity AFTER the close: the person kept talking on the channel.
        log = _FakeLog([_session("slack:1.1", modified=time.time() + 1)], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_1.1" in dashboard_state._slots

    def test_close_tombstones_are_pruned(self, dashboard_state: Any) -> None:
        closes = channel_slots._RECENT_CLOSES.setdefault(dashboard_state, {})
        closes["ancient"] = time.time() - channel_slots._CLOSE_TOMBSTONE_TTL_SECS - 1
        channel_slots.note_slot_closed(dashboard_state, "fresh")
        assert "ancient" not in channel_slots._RECENT_CLOSES[dashboard_state]
        assert "fresh" in channel_slots._RECENT_CLOSES[dashboard_state]

    def test_the_close_instant_is_the_stamp_the_close_returned(self, dashboard_state: Any) -> None:
        """What a close save persists as ``closed_at``, readable by value per tab."""
        assert channel_slots.slot_close_instant(dashboard_state, "slack_1.1") is None
        stamped = channel_slots.note_slot_closed(dashboard_state, "slack_1.1")
        assert channel_slots.slot_close_instant(dashboard_state, "slack_1.1") == stamped
        assert channel_slots.slot_close_instant(dashboard_state, "slack_2.2") is None

    def test_surfacing_an_open_session_never_clears_a_flag(self, dashboard_state: Any) -> None:
        """The clear path only runs for sessions that were closed — an ordinary
        first surface must not invoke it at all, not even to spare a flag."""
        log = _FakeLog([_session("slack:1.1")], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert log.clear_calls == []


class TestMtimeOf:
    def test_reports_the_session_file_mtime(self, dashboard_state: Any) -> None:
        log = dashboard_state.conversation_log
        assert log.mtime_of("slack:9.9") is None
        log.append("slack:9.9", "user", "hi")
        stamp = log.mtime_of("slack:9.9")
        assert stamp is not None and abs(stamp - time.time()) < 60


class TestCompareAndClear:
    """ConversationLog.clear_closed(only_if_closed_before=...) semantics."""

    def _write_closed(self, log: Any, key: str, closed_at: float | None) -> None:
        log.append(key, "user", "hi")
        meta: dict[str, Any] = {"closed": True}
        if closed_at is not None:
            meta["closed_at"] = closed_at
        log.update_metadata(key, meta)

    def test_stale_close_is_cleared(self, dashboard_state: Any) -> None:
        log = dashboard_state.conversation_log
        self._write_closed(log, "slack:1.1", time.time() - 600)
        log.clear_closed("slack:1.1", only_if_closed_before=time.time())
        meta = log.get_metadata("slack:1.1")
        assert "closed" not in meta and "closed_at" not in meta

    def test_fresh_close_survives(self, dashboard_state: Any) -> None:
        """A close at/after the cutoff is spared — the caller's snapshot is
        stale with respect to it."""
        log = dashboard_state.conversation_log
        stamp = time.time() + 600
        self._write_closed(log, "slack:1.1", stamp)
        log.clear_closed("slack:1.1", only_if_closed_before=time.time())
        assert log.get_metadata("slack:1.1").get("closed") is True

    def test_unconditional_clear_still_clears(self, dashboard_state: Any) -> None:
        """The resume path clears without a cutoff — unchanged behaviour."""
        log = dashboard_state.conversation_log
        self._write_closed(log, "slack:1.1", time.time() + 600)
        log.clear_closed("slack:1.1")
        assert "closed" not in log.get_metadata("slack:1.1")

    def test_legacy_flag_compares_against_file_mtime(self, dashboard_state: Any) -> None:
        """A pre-stamp flag falls back to the file's mtime as its close instant."""
        log = dashboard_state.conversation_log
        self._write_closed(log, "slack:1.1", None)
        # The write just happened, so mtime ~= now: a past cutoff spares it...
        log.clear_closed("slack:1.1", only_if_closed_before=time.time() - 600)
        assert log.get_metadata("slack:1.1").get("closed") is True
        # ...and a future cutoff clears it.
        log.clear_closed("slack:1.1", only_if_closed_before=time.time() + 600)
        assert "closed" not in log.get_metadata("slack:1.1")


class TestClosedAtStamp:
    """Closing a channel tab stamps WHEN, on the conversation's own transcript.

    The instant is what ``_close_stands`` compares channel activity against, and
    the file is the one ``eligible_channel_sessions`` reads its metadata from —
    a close written anywhere else would be invisible to the next pass.
    """

    def _bound_slot(self, tmp_path: Any, monkeypatch: Any) -> tuple[Any, Any]:
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("slack_1.1", linked_session_key="slack:1.1")
        slot.append("user", "hello")
        slot.drain()
        return state, slot

    def _channel_meta(self, tmp_path: Any) -> dict[str, Any]:
        """First line of the CHANNEL transcript — the file the tab writes to."""
        text = (tmp_path / "slack_1.1.jsonl").read_text(encoding="utf-8")
        return dict(json.loads(text.split("\n")[0]))

    def test_closing_save_stamps_closed_at_on_the_channel_transcript(
        self, tmp_path: Any, monkeypatch: Any
    ) -> None:
        """With no caller-supplied instant the save falls back to save time
        (callers with no user gesture to anchor to)."""
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        state, slot = self._bound_slot(tmp_path, monkeypatch)

        before = time.time()
        _save_slot_to_history(state, slot, closed=True)
        after = time.time()

        meta = self._channel_meta(tmp_path)
        assert meta["closed"] is True
        assert before <= float(meta["closed_at"]) <= after

    @pytest.mark.parametrize("activity_offset", [-1.0, 0.0, 1.0])
    def test_the_close_write_does_not_outrun_its_own_close_instant(
        self, tmp_path: Any, monkeypatch: Any, activity_offset: float
    ) -> None:
        """Closing a tab must not immediately reopen it.

        The reconciler compares mtime with ``closed_at``, and writing the close flag
        touches the transcript, so the pre-close mtime must be kept.
        """
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        state, slot = self._bound_slot(tmp_path, monkeypatch)
        path = tmp_path / "slack_1.1.jsonl"
        _save_slot_to_history(state, slot)  # a normal save: real activity
        # Filesystem and wall-clock samples need not order the same way within
        # one Windows clock tick. Establish the activity/click relationship on
        # the real file with exactly representable timestamps instead of sleeps.
        click_instant = 1_700_000_000.0
        activity_instant = click_instant + activity_offset
        os.utime(path, (activity_instant, activity_instant))
        mtime_before = path.stat().st_mtime
        assert mtime_before == activity_instant

        _save_slot_to_history(state, slot, closed=True, closed_at=click_instant)

        meta = self._channel_meta(tmp_path)
        assert meta["closed"] is True
        assert meta["closed_at"] == click_instant
        assert path.stat().st_mtime == mtime_before
        # Only genuinely newer activity can outrun the click; equality keeps
        # the close standing. The metadata write must not change either verdict.
        assert channel_slots._close_stands(
            _session("slack_1.1", modified=path.stat().st_mtime),
            meta,
            {},
        ) is (activity_offset <= 0)

    def test_caller_supplied_close_instant_is_persisted_verbatim(
        self, tmp_path: Any, monkeypatch: Any
    ) -> None:
        """The close handler's save runs only after its awaits (task
        cancellation, patient lock acquire). Stamping save time would make
        channel activity that landed during that teardown window compare as
        OLDER than the close, hiding a conversation the reactivation rule should
        surface. The persisted closed_at must be the instant the user acted —
        the value note_slot_closed returned — not the (later) save time."""
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        state, slot = self._bound_slot(tmp_path, monkeypatch)

        click_instant = time.time() - 30.0  # user acted well before the save
        _save_slot_to_history(state, slot, closed=True, closed_at=click_instant)

        meta = self._channel_meta(tmp_path)
        assert meta["closed"] is True
        assert float(meta["closed_at"]) == click_instant

    def test_note_slot_closed_returns_the_recorded_instant(self, dashboard_state: Any) -> None:
        """The tombstone and the persisted closed_at must be the SAME instant —
        callers persist the return value, so the in-memory and on-disk close
        records cannot disagree about when the user acted."""
        before = time.time()
        returned = channel_slots.note_slot_closed(dashboard_state, "slack_1.1")
        after = time.time()
        assert before <= returned <= after
        assert channel_slots._RECENT_CLOSES[dashboard_state]["slack_1.1"] == returned

    def test_open_save_carries_no_close_fields(self, tmp_path: Any, monkeypatch: Any) -> None:
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        state, slot = self._bound_slot(tmp_path, monkeypatch)

        _save_slot_to_history(state, slot, closed=True)
        # A later save of the (reopened) slot drops both fields.
        _save_slot_to_history(state, slot)

        meta = self._channel_meta(tmp_path)
        assert "closed" not in meta
        assert "closed_at" not in meta


@pytest.mark.usefixtures("frozen_clock")
class TestReconcileMore:

    def test_a_steady_state_pass_re_reads_metadata_but_no_transcripts(
        self, dashboard_state: Any
    ) -> None:
        """A pass whose sessions all own slots still re-evaluates eligibility —
        so a close or a pin lands within one interval — but costs no transcript
        IO: the expensive read is scoped to sessions being surfaced."""
        log = _FakeLog([_session("slack:1.1")], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]

        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        log.meta_reads.clear()
        log.message_reads.clear()
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert log.meta_reads == ["slack:1.1"], "eligibility must be re-evaluated every pass"
        assert log.message_reads == [], "steady state must not re-read transcripts"

    def test_works_on_stem_form_keys_as_served_by_list_sessions(self, dashboard_state: Any) -> None:
        """list_sessions reports filename stems, where every ':' was folded to
        '_'. The tab binds to the key the session map resolves that stem back
        to, because the fold cannot be undone by guessing."""
        _map_stems(dashboard_state, "slack:1785370133.085469")
        dashboard_state.conversation_log = _FakeLog(
            [_session("slack_1785370133.085469"), _session("dashboard_chat-1-1")], {}
        )
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        slot = dashboard_state._slots["slack_1785370133.085469"]
        assert slot.linked_session_key == "slack:1785370133.085469"

    def test_no_conversation_log_is_a_no_op(self, dashboard_state: Any) -> None:
        dashboard_state.conversation_log = None
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0

    def test_list_sessions_failure_is_swallowed(self, dashboard_state: Any) -> None:
        class Boom:
            def list_sessions_status(self) -> tuple[list[dict[str, Any]], bool]:
                raise OSError("disk gone")

        dashboard_state.conversation_log = Boom()
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert dashboard_state._slot_list_hold_channels is True
        assert dashboard_state.slot_list_held_keys() == []

    def test_one_bad_session_does_not_block_the_others(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dashboard_state.conversation_log = _FakeLog(
            [_session("slack:1.1"), _session("slack:2.2")], {}
        )
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        real = channel_slots.surface_channel_session

        def flaky(state: Any, info: dict[str, Any], meta: Any, msgs: Any, **kw: Any) -> Any:
            if info["key"] == "slack:1.1":
                raise RuntimeError("boom")
            return real(state, info, meta, msgs, **kw)

        monkeypatch.setattr(channel_slots, "surface_channel_session", flaky)
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_2.2" in dashboard_state._slots

    def test_a_refused_surface_keeps_the_reconcile_incomplete(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dashboard_state.conversation_log = _FakeLog([_session("slack:1.1")], {})
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        monkeypatch.setattr(
            channel_slots, "surface_channel_session", lambda *_args, **_kwargs: None
        )

        surfaced, complete = asyncio.run(channel_slots._reconcile_with_status(dashboard_state, 30))

        assert surfaced == 0
        assert complete is False
        assert "slack_1.1" not in dashboard_state._slots
        assert dashboard_state.slot_list_held_keys() == ["slack_1.1"]

    def test_a_crashed_pass_holds_every_channel_key_until_one_completes(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A pass that dies on an unexpected exception knows no more about the
        sessions it missed than one whose listing was unreadable, so it holds
        every channel key. Without that, the partial-label deadline clears with
        no hold at all and the next complete-labelled list drains the unread
        entries and question drafts of every channel session no pass surfaced.
        """
        dashboard_state.conversation_log = _FakeLog([_session("slack:1.1")], {})
        pushes: list[int] = []
        dashboard_state.push_slots_update = lambda: pushes.append(1)  # type: ignore[method-assign]
        real = channel_slots._reconcile_channel_slots_locked

        async def boom(state: Any, window_minutes: int) -> tuple[int, bool]:
            raise RuntimeError("executor gone")

        monkeypatch.setattr(channel_slots, "_reconcile_channel_slots_locked", boom)

        assert asyncio.run(channel_slots._reconcile_pass(dashboard_state, 30)) is False
        assert dashboard_state._slot_list_hold_channels is True
        assert pushes == [1], "the hold must reach the dashboard, not only state"

        monkeypatch.setattr(channel_slots, "_reconcile_channel_slots_locked", real)
        assert asyncio.run(channel_slots._reconcile_pass(dashboard_state, 30)) is True
        assert dashboard_state._slot_list_hold_channels is False
        assert dashboard_state.slot_list_held_keys() == []


class TestReconcileClockCoherence:
    """Reconcile eligibility depends on the stamps alone, not time since import.

    Without ``frozen_clock`` a shard running past 30 minutes ages every stamp out;
    these simulate that long shard directly.
    """

    #: Simulated seconds since module import — well past every window in use.
    ELAPSED = 7200.0

    def _freeze(self, monkeypatch: pytest.MonkeyPatch, instant: float) -> None:
        monkeypatch.setattr(time, "time", lambda: instant)

    def test_a_fresh_stamp_survives_any_shard_elapsed_time(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A session stamped at the pass's own now is eligible even when the
        module has been imported for hours — the exact spot the defect fired."""
        pass_now = NOW + self.ELAPSED
        self._freeze(monkeypatch, pass_now)
        log = _FakeLog([_session("slack:1.1", modified=pass_now)], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_1.1" in dashboard_state._slots

    def test_the_window_still_filters_under_a_frozen_clock(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Freezing the clock must not disable the recency rule: a stamp older
        than the window is still filtered, keeping the suite's ``== 0``
        verdicts meaningful rather than vacuous."""
        pass_now = NOW + self.ELAPSED
        self._freeze(monkeypatch, pass_now)
        log = _FakeLog([_session("slack:1.1", modified=pass_now - 1801)], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 0
        assert dashboard_state._slots == {}

    def test_a_stamp_exactly_at_the_cutoff_is_eligible(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Boundary pin: eligibility filters strictly (``modified < cutoff``),
        so a session exactly at the window edge still surfaces. Guards the
        comparison against drifting to ``<=`` now that the clock is pinnable."""
        pass_now = NOW + self.ELAPSED
        self._freeze(monkeypatch, pass_now)
        log = _FakeLog([_session("slack:1.1", modified=pass_now - 1800)], {})
        dashboard_state.conversation_log = log
        dashboard_state.push_slots_update = lambda: None  # type: ignore[method-assign]
        assert asyncio.run(channel_slots.reconcile_channel_slots(dashboard_state, 30)) == 1
        assert "slack_1.1" in dashboard_state._slots


class TestImmediateDispatcherSurface:
    def test_reconciles_with_the_configured_restore_window(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[Any, int]] = []

        async def fake_reconcile(state: Any, window_minutes: int) -> int:
            calls.append((state, window_minutes))
            return 1

        monkeypatch.setattr(channel_slots, "reconcile_channel_slots", fake_reconcile)
        dispatcher = SimpleNamespace(
            cfg=SimpleNamespace(
                dashboard=SimpleNamespace(
                    surface_channel_sessions=True,
                    restore_window_minutes=47,
                )
            ),
            dashboard_state=dashboard_state,
        )

        asyncio.run(channel_slots.surface_dispatcher_session(dispatcher))

        assert calls == [(dashboard_state, 47)]

    def test_respects_the_surface_channel_sessions_gate(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        called = False

        async def fake_reconcile(state: Any, window_minutes: int) -> int:
            nonlocal called
            called = True
            return 1

        monkeypatch.setattr(channel_slots, "reconcile_channel_slots", fake_reconcile)
        dispatcher = SimpleNamespace(
            cfg=SimpleNamespace(
                dashboard=SimpleNamespace(
                    surface_channel_sessions=False,
                    restore_window_minutes=30,
                )
            ),
            dashboard_state=dashboard_state,
        )

        asyncio.run(channel_slots.surface_dispatcher_session(dispatcher))

        assert not called


@pytest.mark.usefixtures("frozen_clock")
class TestFailedTranscriptReadDefers:
    """A read failure must not look like an empty conversation.

    Surfacing an empty window gives the slot a zero frozen-prefix count, so the
    next dashboard reply writes its turns ahead of the history still on disk.
    ``_load_messages`` omits the key on failure precisely so the surface loop can
    tell the two apart.
    """

    @pytest.mark.asyncio
    async def test_a_failed_read_defers_surfacing(self, dashboard_state: Any) -> None:
        state = dashboard_state
        _map_stems(state, "slack:1.1")
        state.conversation_log.list_sessions_status = lambda: ([_session("slack_1.1")], True)
        state.conversation_log.get_metadata_status = lambda key: ({}, True)

        def _boom(key: str) -> Any:
            raise OSError("transient read failure")

        state.conversation_log.read_messages = _boom
        assert await channel_slots.reconcile_channel_slots(state, 60) == 0
        assert "slack_1.1" not in state._slots

    @pytest.mark.asyncio
    async def test_a_genuinely_empty_transcript_still_surfaces(self, dashboard_state: Any) -> None:
        state = dashboard_state
        _map_stems(state, "slack:1.1")
        state.conversation_log.list_sessions_status = lambda: ([_session("slack_1.1")], True)
        state.conversation_log.get_metadata_status = lambda key: ({}, True)
        state.conversation_log.read_messages = lambda key: []
        assert await channel_slots.reconcile_channel_slots(state, 60) == 1
        assert "slack_1.1" in state._slots

    @pytest.mark.asyncio
    async def test_a_listing_that_skipped_one_file_still_surfaces_the_rest(
        self, dashboard_state: Any
    ) -> None:
        state = dashboard_state
        _map_stems(state, "slack:1.1")
        # complete=False: one unrelated session file could not be stat'ed.
        state.conversation_log.list_sessions_status = lambda: ([_session("slack_1.1")], False)
        state.conversation_log.get_metadata_status = lambda key: ({}, True)
        state.conversation_log.read_messages = lambda key: []
        surfaced, complete = await channel_slots._reconcile_with_status(state, 60)
        assert surfaced == 1
        assert "slack_1.1" in state._slots
        # The pass still cannot name the session it skipped, so every channel key stays held.
        assert complete is False
        assert state.slot_list_hold_channels() is True


@pytest.mark.usefixtures("frozen_clock")
def test_a_pass_after_a_channel_turn_reads_one_listing_row_at_any_size(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass lists sessions from the listing index, so its cost follows the change.

    A channel turn written in this process moves the write epoch, which made the
    direct scan re-read a row per transcript on the next pass; the index re-reads
    the one transcript that changed, however many sit beside it.
    """
    reads: dict[int, int] = {}
    real = SessionCatalogProjection._listing_row
    for bulk in (50, 800):
        (tmp_path / str(bulk)).mkdir()
        state = _make_state(tmp_path / str(bulk))
        _map_stems(state, "slack:1.1")
        state.push_slots_update = lambda: None  # type: ignore[method-assign]
        log = state.conversation_log
        # A stopped clock: no stat reconcile falls due, so none can add its reads to the count.
        log._listing_index = SessionListingIndex(log, clock=lambda: 0.0)
        log.append("slack:1.1", "user", "hi")
        for i in range(bulk):
            (log._dir / f"dashboard_chat-{i}-{i}.jsonl").write_text(
                json.dumps({"_type": "metadata", "title": f"t{i}"}) + "\n", encoding="utf-8"
            )
        assert asyncio.run(channel_slots.reconcile_channel_slots(state, 30)) == 1
        log.append("slack:1.1", "assistant", "a channel reply")
        calls: list[str] = []

        def _counted(self: Any, path: str, key: str, entry: Any) -> Any:
            if self._log is log:
                calls.append(key)
            return real(self, path, key, entry)

        with monkeypatch.context() as mp:
            mp.setattr(SessionCatalogProjection, "_listing_row", _counted)
            asyncio.run(channel_slots.reconcile_channel_slots(state, 30))
        reads[bulk] = len(calls)
    assert reads == {50: 1, 800: 1}


@pytest.mark.usefixtures("frozen_clock")
class TestReconcileKeepsMarkedEffort:
    """A backend-advertised effort level outlives a restart on channel surfacing.

    After a restart ``minimal`` is unknown to the effort vocabulary, so reconcile
    hands the gateway-owned marker to ``surface_channel_session`` to keep the level.
    """

    @pytest.mark.asyncio
    async def test_marked_custom_effort_survives_reconcile(
        self, dashboard_state: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_persistence

        monkeypatch.setattr(
            chat_persistence,
            "_reasoning_effort_values",
            set(chat_persistence._REASONING_EFFORT_FALLBACK),
        )
        assert "minimal" not in chat_persistence._REASONING_EFFORT_FALLBACK
        monkeypatch.setattr(chat_persistence, "_reasoning_effort_marked", set())
        seen: list[object] = []

        def fake_marker(raw: object) -> bool:
            seen.append(raw)
            return raw == "minimal"

        monkeypatch.setattr(chat_persistence, "_has_validated_effort_marker", fake_marker)
        state = dashboard_state
        _map_stems(state, "slack:1.1", "slack:1.2")
        state.conversation_log.list_sessions_status = lambda: (
            [_session("slack_1.1"), _session("slack_1.2")],
            True,
        )
        efforts = {"slack_1.1": "minimal", "slack_1.2": "turbo"}
        state.conversation_log.get_metadata_status = lambda key: (
            {"reasoning_effort": efforts[key]},
            True,
        )
        state.conversation_log.read_messages = lambda key: []

        assert await channel_slots.reconcile_channel_slots(state, 60) == 2
        assert sorted(str(x) for x in seen) == ["minimal", "turbo"]
        # Marked level is kept; an unmarked unknown level is still rejected.
        assert state._slots["slack_1.1"].reasoning_effort == "minimal"
        assert state._slots["slack_1.2"].reasoning_effort == ""


def test_an_incomplete_pass_still_pushes_a_channel_turn_ending(tmp_path: Any) -> None:
    """A pass whose listing fails still pushes when a channel tab's turn ends.

    The flip comes from the tab's turn lease, not from the listing, so the push
    must not wait for the next complete pass.
    """
    from unittest.mock import MagicMock

    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    busy = {"slack:1.1"}
    state.sessions.is_busy = lambda key: key in busy
    slot = channel_slots.surface_channel_session(
        state,
        {"key": "slack:1.1", "title": "Slack thread", "modified": 0},
        {},
        [{"role": "user", "content": "ask", "ts": "2026-10-20T21:00:16+00:00"}],
        session_key="slack:1.1",
    )
    assert slot is not None and slot.linked_session_key == "slack:1.1"

    def _unreadable() -> Any:
        raise OSError("session folder unreadable")

    state.conversation_log = SimpleNamespace(list_sessions_status=_unreadable)
    state.push_slots_update = MagicMock()

    assert asyncio.run(channel_slots._reconcile_with_status(state, 30)) == (0, False)
    pushes = state.push_slots_update.call_count
    assert asyncio.run(channel_slots._reconcile_with_status(state, 30)) == (0, False)
    assert state.push_slots_update.call_count == pushes, "no flip and no new hold, no push"

    busy.discard("slack:1.1")
    assert asyncio.run(channel_slots._reconcile_with_status(state, 30)) == (0, False)
    assert state.push_slots_update.call_count == pushes + 1, "turn end pushed"

"""Tests for the shared channel-neutral ConversationState + disk-seeded generation.

Covers: the shared generation/awaiting counter, SessionMap.max_generation, and
the restart regression where /new must advance past a stale generation left on
disk instead of colliding with it and resuming the old session.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew.messaging import conversation
from kiro_crew.messaging.conversation import ConversationState, reserve_new_generation
from kiro_crew.session_map import SessionMap


@pytest.fixture()
def session_map(tmp_path):
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        yield SessionMap()


class TestConversationStateBasics:
    def test_default_starts_at_zero(self):
        c: ConversationState[int] = ConversationState()
        assert c.current_gen(7) == 0

    def test_bump_increments(self):
        c: ConversationState[int] = ConversationState()
        assert c.bump_gen(7) == 1
        assert c.bump_gen(7) == 2
        assert c.current_gen(7) == 2

    def test_keys_isolated(self):
        c: ConversationState[str] = ConversationState()
        c.bump_gen("a")
        assert c.current_gen("a") == 1
        assert c.current_gen("b") == 0

    def test_awaiting_flag(self):
        c: ConversationState[int] = ConversationState()
        assert c.is_awaiting(1) is False
        c.set_awaiting(1)
        assert c.is_awaiting(1) is True
        c.clear_awaiting(1)
        assert c.is_awaiting(1) is False

    def test_bump_clears_awaiting(self):
        c: ConversationState[int] = ConversationState()
        c.set_awaiting(1)
        c.bump_gen(1)
        assert c.is_awaiting(1) is False

    def test_first_message_never_rotates(self):
        c: ConversationState[int] = ConversationState()
        # last_active == 0 → nothing to roll over yet.
        assert c.maybe_rotate(1, now=1000.0, idle_minutes=1) is False
        assert c.current_gen(1) == 0

    def test_idle_rotate_bumps(self):
        c: ConversationState[int] = ConversationState()
        c.maybe_rotate(1, now=1000.0, idle_minutes=10)  # seed last_active
        assert c.maybe_rotate(1, now=1000.0 + 11 * 60, idle_minutes=10) is True
        assert c.current_gen(1) == 1

    def test_idle_counts_from_the_turn_end(self):
        c: ConversationState[int] = ConversationState()
        c.maybe_rotate(1, now=1000.0, idle_minutes=10)  # a turn starts
        c.record_turn_end(1, 1000.0 + 30 * 60)  # and answers 30 minutes later
        assert c.maybe_rotate(1, now=1000.0 + 32 * 60, idle_minutes=10) is False
        assert c.current_gen(1) == 0
        c.record_turn_end(1, 1000.0 + 33 * 60)
        assert c.maybe_rotate(1, now=1000.0 + 44 * 60, idle_minutes=10) is True
        assert c.current_gen(1) == 1

    def test_would_rotate_answers_as_maybe_rotate_and_records_nothing(self):
        c: ConversationState[int] = ConversationState()
        c.maybe_rotate(1, now=1000.0, idle_minutes=10)
        c.record_turn_end(1, 1000.0 + 30 * 60)
        assert c.would_rotate(1, 1000.0 + 32 * 60, idle_minutes=10) is False
        assert c.would_rotate(1, 1000.0 + 41 * 60, idle_minutes=10) is True
        assert c.current_gen(1) == 0
        assert c.last_active(1) == 1000.0

    def test_a_turn_end_alone_never_rotates_the_first_message(self):
        c: ConversationState[int] = ConversationState()
        c.record_turn_end(1, 1000.0)
        assert c.maybe_rotate(1, now=1000.0 + 60 * 60, idle_minutes=10) is False

    def test_daily_boundary_reads_the_last_message_not_the_turn_end(self):
        from datetime import date, datetime, time

        boundary = datetime.combine(date(2026, 6, 15), time(4)).timestamp()
        c: ConversationState[int] = ConversationState()
        c.maybe_rotate(1, now=boundary - 30 * 60, daily_reset_hour=4)  # a turn starts 03:30
        c.record_turn_end(1, boundary + 60 * 60)  # and answers 05:00
        assert c.maybe_rotate(1, now=boundary + 62 * 60, daily_reset_hour=4) is True


class TestSeeding:
    def test_seed_sets_initial_gen(self):
        c: ConversationState[str] = ConversationState(seed_fn=lambda k: 2)
        assert c.current_gen("x") == 2
        assert c.bump_gen("x") == 3

    def test_seed_negative_floors_to_zero(self):
        c: ConversationState[str] = ConversationState(seed_fn=lambda k: -1)
        assert c.current_gen("x") == 0

    def test_seed_called_once_per_key(self):
        calls: list[str] = []

        def seed(k: str) -> int:
            calls.append(k)
            return 1

        c: ConversationState[str] = ConversationState(seed_fn=seed)
        c.current_gen("x")
        c.bump_gen("x")
        c.current_gen("x")
        assert calls == ["x"]  # seeded exactly once


class TestMaxGeneration:
    def test_none_returns_minus_one(self, session_map):
        assert session_map.max_generation("telegram:kirocrew:direct:U") == -1

    def test_base_only_returns_zero(self, session_map):
        session_map.set("telegram:kirocrew:direct:U", "sid0", provider="claude_code")
        assert session_map.max_generation("telegram:kirocrew:direct:U") == 0

    def test_highest_generation(self, session_map):
        b = "telegram:kirocrew:direct:U"
        session_map.set(b, "sid0", provider="claude_code")
        session_map.set(f"{b}:gen1", "sid1", provider="claude_code")
        session_map.set(f"{b}:gen2", "sid2", provider="claude_code")
        assert session_map.max_generation(b) == 2

    def test_ignores_other_buckets(self, session_map):
        session_map.set("telegram:kirocrew:direct:U:gen5", "sid", provider="claude_code")
        # A different (prefix-lookalike) user must not leak in.
        assert session_map.max_generation("telegram:kirocrew:direct:U2") == -1
        assert session_map.max_generation("telegram:kirocrew:direct:U") == 5


class TestRestartRegression:
    def test_new_after_restart_advances_past_stale_gen(self, session_map):
        """The bug: after a gateway restart the in-memory counter reset to 0 and
        /new bumped 0→1, colliding with a stale :gen1 on disk and resuming it.
        Seeding from disk makes current resume the latest and /new go fresh."""
        b = "telegram:kirocrew:direct:U"
        session_map.set(b, "sid0", provider="claude_code")
        session_map.set(f"{b}:gen1", "sid1", provider="claude_code")
        session_map.set(f"{b}:gen2", "sid2", provider="claude_code")

        # Fresh state after restart, seeded from the persisted map.
        conv: ConversationState[str] = ConversationState(
            seed_fn=lambda k: session_map.max_generation(b)
        )
        assert conv.current_gen("U") == 2  # resume the latest, not stale gen0
        assert conv.bump_gen("U") == 3  # /new → fresh, no collision with gen1/gen2


class TestEntryCap:
    """The map keeps at most ``CONVERSATION_STATE_MAX_ENTRIES`` conversations."""

    CAP = 8

    @pytest.fixture(autouse=True)
    def _small_cap(self, monkeypatch):
        # raising=False so the cases fail on an assertion, not at setup, without the cap.
        monkeypatch.setattr(conversation, "CONVERSATION_STATE_MAX_ENTRIES", self.CAP, raising=False)

    def test_distinct_keys_past_the_cap_stay_bounded(self):
        c: ConversationState[str] = ConversationState(seed_fn=lambda k: 0)
        for i in range(self.CAP + 100):
            c.maybe_rotate(f"u{i}", 1000.0 + i, idle_minutes=60)
        assert len(c._state) == self.CAP
        assert list(c._state) == [f"u{i}" for i in range(100, self.CAP + 100)]

    def test_access_keeps_a_key_recent(self):
        c: ConversationState[str] = ConversationState()
        for i in range(self.CAP):
            c.current_gen(f"u{i}")
        c.current_gen("u0")
        c.current_gen("new")
        assert "u0" in c._state
        assert "u1" not in c._state

    def test_evicted_key_is_seeded_again_when_it_returns(self):
        saved = {"a": 4}
        seeded: list[str] = []

        def seed(k: str) -> int:
            seeded.append(k)
            return saved.get(k, 0)

        c: ConversationState[str] = ConversationState(seed_fn=seed)
        assert c.current_gen("a") == 4
        for i in range(self.CAP):
            c.current_gen(f"u{i}")
        assert "a" not in c._state
        saved["a"] = 6
        assert c.current_gen("a") == 6
        assert seeded.count("a") == 2
        assert "a" in c._state

    def test_awaiting_compact_entry_is_passed_over(self):
        c: ConversationState[str] = ConversationState()
        c.set_awaiting("waiting")
        for i in range(self.CAP):
            c.current_gen(f"u{i}")
        assert "waiting" in c._state
        assert c.is_awaiting("waiting") is True
        assert "u0" not in c._state

    def test_a_turn_in_flight_keeps_its_entry_and_pin(self):
        c: ConversationState[str] = ConversationState()
        c.pinned("busy", lambda: "agent-a")
        c.maybe_rotate("busy", 1000.0)
        c.maybe_rotate("done", 1001.0)
        c.record_turn_end("done", 1002.0)
        for i in range(self.CAP - 1):
            c.current_gen(f"u{i}")
        assert "busy" in c._state
        assert c._pins == {"busy": "agent-a"}
        assert "done" not in c._state

    def test_all_awaiting_still_holds_the_cap(self):
        c: ConversationState[str] = ConversationState()
        for i in range(self.CAP + 3):
            c.set_awaiting(f"u{i}")
        assert len(c._state) == self.CAP
        assert "u0" not in c._state

    def test_eviction_drops_only_the_evicted_pin(self):
        c: ConversationState[str] = ConversationState()
        c.pinned("old", lambda: "agent-old")
        c.current_gen("old")
        c.pinned("kept", lambda: "agent-kept")
        c.current_gen("kept")
        for i in range(self.CAP - 1):
            c.current_gen(f"u{i}")
        assert "old" not in c._state
        assert "old" not in c._pins
        assert c._pins == {"kept": "agent-kept"}


class _ReservationSessions:
    def __init__(self, *, flush_error: Exception | None = None) -> None:
        self.reserved: list[str] = []
        self.flushes = 0
        self.flush_error = flush_error

    def reserve_generation(self, session_key: str) -> None:
        self.reserved.append(session_key)

    async def aflush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error


class TestReserveNewGeneration:
    @pytest.mark.asyncio
    async def test_reserves_and_flushes_before_success(self) -> None:
        sessions = _ReservationSessions()
        key = "telegram:kirocrew:direct:u1:gen3"

        assert await reserve_new_generation(sessions, key, channel_type="Telegram") is True
        assert sessions.reserved == [key]
        assert sessions.flushes == 1

    @pytest.mark.asyncio
    async def test_flush_failure_is_reported_to_the_channel(self) -> None:
        sessions = _ReservationSessions(flush_error=OSError("disk unavailable"))

        assert (
            await reserve_new_generation(
                sessions,
                "telegram:kirocrew:direct:u1:gen3",
                channel_type="Telegram",
            )
            is False
        )

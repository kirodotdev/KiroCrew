"""Background compaction for KAS dashboard chats (``rfc-background-compaction.md``).

The owner's decisions in section 7 each have a test here: the setting off changes
nothing; a cron chat is never covered; the switch runs on a warm cache, and only at a
turn start, never while a turn holds the session; a session KAS compacted on its own
drops the summary; the lines follow the autocompact setting held at 80%; Crew's own
threshold compaction stays off on a covered chat; a context-cap chat keeps its cap.
The checks run through ``chat_runner``'s names on a real slot and dashboard state,
against a session manager that answers like one live KAS session.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import _slot, _state
from member_essential_context_helpers import env  # noqa: F401  (fixture)

from kiro_crew import background_compaction_scope as scope
from kiro_crew.dashboard import chat_runner

KEY = "dashboard:chat-bgc"
SLOT = "chat-bgc"
SUMMARY = "Goal: ship the feature. Decided: keep the cap."


@pytest.fixture(autouse=True)
def _clean_tables():
    tables = [
        chat_runner._BG_COMPACT_SUMMARIES,
        chat_runner._BG_COMPACT_SEEDS,
        chat_runner._BG_COMPACT_LANDINGS,
        chat_runner._BG_COMPACT_SWITCHED,
        chat_runner._BG_COMPACT_NO_REPLAY,
        chat_runner._BG_COMPACT_LAUNCHES,
        chat_runner._CONTEXT_CAP_TRIMS,
    ]
    for table in tables:
        table.clear()
    yield
    for table in tables:
        table.clear()


@pytest.fixture
def preview(monkeypatch) -> dict[str, bool]:
    """``session.background_compaction``, on unless a test turns it off."""
    flag = {"on": True}
    monkeypatch.setattr(scope, "enabled", lambda cfg=None: flag["on"])
    return flag


@pytest.fixture
def bg_calls(monkeypatch) -> list[dict[str, Any]]:
    """Stand in for ``run_bg_oneliner``: records each call and answers ``SUMMARY``."""
    from kiro_crew import llm_helpers

    calls: list[dict[str, Any]] = []

    async def _run(sessions, prompt, **kwargs):
        # The real call awaits ``confirm_session`` once its session is acquired,
        # before it sends anything: a refusal there means nothing was sent.
        if kwargs.get("confirm_session") is not None:
            await kwargs["confirm_session"](None)
        # And the prompt gate, called at the write: a raise there sends nothing.
        if kwargs.get("prompt_gate") is not None:
            kwargs["prompt_gate"]()
        calls.append({"prompt": prompt, **kwargs})
        if kwargs.get("model") == "raise":
            raise RuntimeError("background session refused")
        return SUMMARY

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _run)
    return calls


class _Provider:
    harness_managed_compaction_backend: Any = "kas"
    served_model = "claude-opus-5.5"

    def __init__(self, pct: float, *, window: int = 1_000_000) -> None:
        self.pct = pct
        self.window = window
        self.session_id = "acp-1"

    def context_usage_pct(self) -> float:
        return self.pct

    def context_usage_unknown(self) -> bool:
        return False

    def context_window_tokens(self) -> int:
        return self.window


class _Sessions:
    """The session-manager calls background compaction makes, for one live session."""

    def __init__(self, pct: float, *, autocompact: float = 90.0, sid: str = "sid-1") -> None:
        self.provider: _Provider | None = _Provider(pct)
        self.sid = sid
        self.autocompact = autocompact
        self.busy = False
        self.history_owed = False
        self.suppressed = False
        self.discards: list[tuple[str, bool, bool]] = []

    def get_provider(self, key: str) -> _Provider | None:
        return self.provider if key == KEY else None

    def mapped_sid(self, key: str) -> str:
        return self.sid

    def effective_autocompact_pct(self, key: str) -> float:
        return self.autocompact

    def first_turn_history_owed_pending(self, key: str) -> bool:
        return self.history_owed

    def rotation_replay_owed(self, key: str) -> int:
        return 0

    def consume_replay_suppression(self, key: str) -> bool:
        suppressed, self.suppressed = self.suppressed, False
        return suppressed

    def consume_first_turn_history_owed(self, key: str) -> bool:
        owed, self.history_owed = self.history_owed, False
        return owed

    def restoring_start_in_flight(self, key: str) -> bool:
        return False

    async def discard_conversation(
        self, key: str, *, replay=True, skip_if_busy=False, refuse_if=None, **_
    ) -> bool:
        self.discards.append((key, replay, skip_if_busy))
        if refuse_if is not None and refuse_if():
            return False
        if skip_if_busy and self.busy:
            return False
        self.provider, self.sid = None, ""
        return True


def _chat(tmp_path, sessions: _Sessions, *, agent: str = "kirocrew") -> tuple[Any, Any]:
    state, slot = _state(tmp_path), _slot(SLOT)
    state.sessions = sessions
    slot.agent = agent
    slot.append("user", "the opening request", "msg u-0")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:00+00:00"
    return state, slot


async def _start(state, slot, sessions) -> str:
    """A turn end: start the summary, and let it finish."""
    result = chat_runner._start_background_summary(state, slot, KEY, sessions.provider)
    record = chat_runner._BG_COMPACT_SUMMARIES.get(KEY)
    if record is not None and record.task is not None:
        await record.task
    return result


async def _switch(state, slot, *, is_slash: bool = False) -> str:
    return await chat_runner._switch_background_compaction(state, slot, KEY, is_slash=is_slash)


async def _replay(state, slot) -> str:
    return await chat_runner._session_replay_history(
        state,
        SimpleNamespace(conversation_log=state.conversation_log),
        slot,
        _Provider(10.0),
        KEY,
        _context_is_new=True,
        _provider_has_history=False,
        _current_replay_message=None,
    )


# ── the lines (decision 4) ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        ({}, True),
        ({"background_compaction": False}, False),
        ({"background_compaction": True}, True),
        ({"background_compaction": "false"}, True),
    ],
)
def test_the_setting_is_on_by_default_and_reads_only_a_real_bool(session, expected):
    """``session.background_compaction`` is on unless a real ``false`` is stored."""
    from kiro_crew.config.loader_builders import _build_session_config

    cfg = SimpleNamespace(session=_build_session_config(session))
    assert scope.enabled(cfg) is expected


def test_an_unreadable_config_reads_as_on():
    """The reader falls back to the default, on, when the config cannot be read."""
    assert scope.enabled(SimpleNamespace()) is True


@pytest.mark.parametrize(
    ("setting", "lines"),
    [(50.0, (40.0, 50.0)), (70.0, (60.0, 70.0)), (80.0, (70.0, 80.0)), (85.0, (70.0, 80.0))],
)
def test_the_switch_line_is_the_setting_held_at_80_and_the_start_10_below(setting, lines):
    assert scope.lines(setting) == lines


@pytest.mark.parametrize(("setting", "covered"), [(49.0, False), (50.0, True), (70.0, True)])
@pytest.mark.asyncio
async def test_a_setting_under_50_keeps_todays_compaction(
    tmp_path, preview, bg_calls, setting, covered
):
    sessions = _Sessions(setting, autocompact=setting)
    state, slot = _chat(tmp_path, sessions)

    result = await _start(state, slot, sessions)

    assert result == ("started" if covered else "out_of_scope")
    assert scope.applies(KEY, sessions.provider, setting) is covered


@pytest.mark.parametrize(
    ("window", "covered"), [(200_000, False), (399_999, False), (400_000, True), (1_000_000, True)]
)
@pytest.mark.asyncio
async def test_a_window_under_400k_keeps_todays_compaction(
    tmp_path, preview, bg_calls, window, covered
):
    sessions = _Sessions(75.0, autocompact=70.0)
    sessions.provider.window = window
    state, slot = _chat(tmp_path, sessions)

    assert await _start(state, slot, sessions) == ("started" if covered else "out_of_scope")


def test_an_unknown_window_keeps_todays_compaction(preview):
    provider = _Provider(75.0, window=0)
    provider.served_model = "a-model-no-registry-knows"
    assert scope.window_in_scope(provider) is False
    assert scope.applies(KEY, provider, 70.0) is False


@pytest.mark.asyncio
async def test_a_summary_starts_at_a_turn_end_past_the_start_line(tmp_path, preview, bg_calls):
    sessions = _Sessions(69.9, autocompact=90.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("user", "hello there", "msg u-1")
    # Stamped before the snapshot, so the summary covers it on any clock resolution.
    slot.messages[-1]["ts"] = "2026-12-17T00:00:01+00:00"
    assert await _start(state, slot, sessions) == "below_start"
    assert bg_calls == []

    sessions.provider.pct = 70.0
    assert await _start(state, slot, sessions) == "started"

    record = chat_runner._BG_COMPACT_SUMMARIES[KEY]
    assert record.ready and record.summary == SUMMARY and record.sid == "sid-1"
    (call,) = bg_calls
    # Decision 2: the chat's own model, as a hard requirement, charged to the chat.
    assert call["model"] == "claude-opus-5.5" and call["strict_model"] is True
    assert call["crew_log_session_key"] == KEY and call["crew_log_kind"] == "summary"
    assert "hello there" in call["prompt"]
    # One summary per session: the next turn end does not start another.
    assert await _start(state, slot, sessions) == "summary_ready"
    assert len(bg_calls) == 1


# ── setting off, cron, other harnesses (decision 3) ─────────────────────────


@pytest.mark.asyncio
async def test_with_the_setting_off_nothing_starts_or_switches(tmp_path, preview, bg_calls):
    preview["on"] = False
    sessions = _Sessions(79.0)
    state, slot = _chat(tmp_path, sessions)

    assert await _start(state, slot, sessions) == "out_of_scope"
    assert await _switch(state, slot) == "no_summary"
    assert bg_calls == [] and sessions.discards == []


def test_a_cron_chat_and_a_channel_key_are_never_covered():
    assert scope.key_in_scope(KEY)
    assert not scope.key_in_scope("cron:job-1")
    assert not scope.key_in_scope("slack:123.456")
    assert not scope.key_in_scope("dashboard:cron:job-1")
    assert not scope.key_in_scope("dashboard:cron-job-1")


@pytest.mark.asyncio
async def test_a_cron_chat_never_starts_a_summary(tmp_path, preview, bg_calls):
    sessions = _Sessions(79.0)
    state, slot = _chat(tmp_path, sessions)
    result = chat_runner._start_background_summary(state, slot, "cron:job-1", sessions.provider)
    assert result == "out_of_scope" and bg_calls == []


@pytest.mark.asyncio
async def test_a_non_kas_chat_never_starts_a_summary(tmp_path, preview, bg_calls):
    sessions = _Sessions(79.0)
    sessions.provider.harness_managed_compaction_backend = "claude"
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "out_of_scope" and bg_calls == []


# ── the switch (decision 1) ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_warm_chat_past_the_switch_line_switches_at_a_turn_start(
    tmp_path, preview, bg_calls
):
    sessions = _Sessions(72.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "below_switch"
    assert sessions.discards == []

    # The previous turn ended a moment ago: the cache is warm, and the switch runs.
    sessions.provider.pct = 80.0
    assert await _switch(state, slot) == "switched"

    assert sessions.discards == [(KEY, True, True)]
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES
    assert chat_runner._BG_COMPACT_SEEDS[KEY].summary == SUMMARY


@pytest.mark.parametrize("took_the_session", [True, False])
@pytest.mark.asyncio
async def test_a_stop_during_the_switch_keeps_the_seed_once_the_session_is_gone(
    tmp_path, preview, bg_calls, monkeypatch, took_the_session
):
    """The teardown awaits after it removed the session, and a Stop cancels there."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    record = chat_runner._BG_COMPACT_SUMMARIES[KEY]

    async def _stopped(key, **kwargs):
        if took_the_session:
            sessions.provider, sessions.sid = None, ""
        raise asyncio.CancelledError

    monkeypatch.setattr(sessions, "discard_conversation", _stopped)
    with pytest.raises(asyncio.CancelledError):
        await _switch(state, slot)

    if took_the_session:
        assert chat_runner._BG_COMPACT_SEEDS[KEY].summary == SUMMARY
        assert KEY not in chat_runner._BG_COMPACT_SUMMARIES
    else:
        assert KEY not in chat_runner._BG_COMPACT_SEEDS
        assert chat_runner._BG_COMPACT_SUMMARIES[KEY] is record
        assert KEY not in chat_runner._BG_COMPACT_SWITCHED


@pytest.mark.asyncio
async def test_the_setting_turned_off_during_the_switch_keeps_the_session(
    tmp_path, preview, bg_calls, monkeypatch
):
    """Read again under the discard's lock: an off setting refuses the discard."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    discard = sessions.discard_conversation

    async def _off_meanwhile(key, **kwargs):
        preview["on"] = False
        return await discard(key, **kwargs)

    monkeypatch.setattr(sessions, "discard_conversation", _off_meanwhile)

    assert await _switch(state, slot) == "busy"
    assert sessions.provider is not None
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.parametrize("where", ["summary", "switch"])
@pytest.mark.asyncio
async def test_a_busy_transcript_is_a_retry_not_a_fallback_for_good(
    tmp_path, preview, bg_calls, monkeypatch, caplog, where
):
    """A lock held past the read's deadline is not an over-size transcript."""
    from kiro_crew.history import TranscriptBusy

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    read = state.conversation_log.derive_messages_chained_full_with_keys

    def _busy(*args, **kwargs):
        raise TranscriptBusy("held")

    if where == "summary":
        monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", _busy)
        with caplog.at_level("INFO"):
            assert await _start(state, slot, sessions) == "started"
        assert "dropped_input_too_large" not in caplog.text
        # The failure cooldown, not the hold for the session's whole life.
        assert scope._FALLBACK[KEY][1] is not None
    else:
        assert await _start(state, slot, sessions) == "started"
        reads: list[int] = []

        def _busy_after_the_digest(*args, **kwargs):
            # The switch reads twice: the digest check, then the rows after the snapshot.
            reads.append(1)
            if len(reads) > 1:
                raise TranscriptBusy("held")
            return read(*args, **kwargs)

        monkeypatch.setattr(
            state.conversation_log, "derive_messages_chained_full_with_keys", _busy_after_the_digest
        )
        assert await _switch(state, slot) == "transcript_unavailable"
        assert KEY not in scope._FALLBACK
        # The summary waits; the next turn start switches.
        monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", read)
        assert await _switch(state, slot) == "switched"


@pytest.mark.asyncio
async def test_the_seed_carries_the_summary_redacted(tmp_path, preview, bg_calls, monkeypatch):
    """The model may repeat a credential or a signed URL it read; the replay masks both.

    So does the ledger snapshot the seed's head carries.
    """
    import sys

    from kiro_crew import session_ledger

    ledger_token = (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJsZWRnZXIifQ.c2lnbmF0dXJlc2lnbmF0dXJlc2lnbmF0dXJl"
    )
    monkeypatch.setattr(
        session_ledger,
        "render_snapshot",
        lambda key: f"Work ledger: deploy step\nAuthorization: Bearer {ledger_token}",
    )
    secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    signature = "abcdef0123456789abcdef0123456789"
    monkeypatch.setattr(
        sys.modules[__name__],
        "SUMMARY",
        f"Goal: ship.\nAuthorization: Bearer {secret}\n"
        f"https://bucket.s3.amazonaws.com/f?X-Amz-Signature={signature}",
    )
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"

    seed = await _replay(state, slot)

    # The URL stays readable with only its signature masked. Asserted as the whole
    # expected URL, not a bare host substring (CodeQL incomplete-url-substring).
    kept_url = "https://bucket.s3.amazonaws.com/f?X-Amz-Signature=[REDACTED: credential]"
    assert "Goal: ship." in seed and kept_url in seed
    assert secret not in seed and signature not in seed
    assert "Work ledger: deploy step" in seed and ledger_token not in seed


@pytest.mark.asyncio
async def test_a_busy_digest_read_keeps_the_ready_summary(tmp_path, preview, bg_calls, monkeypatch):
    """A lock held past the read's deadline is not a rewrite: the switch retries next turn."""
    from kiro_crew.history import TranscriptBusy

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    record = chat_runner._BG_COMPACT_SUMMARIES[KEY]
    read = state.conversation_log.derive_messages_chained_full_with_keys

    def _busy(*args, **kwargs):
        raise TranscriptBusy("held")

    monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", _busy)
    assert await _switch(state, slot) == "transcript_unavailable"
    assert chat_runner._BG_COMPACT_SUMMARIES[KEY] is record and record.ready
    assert KEY not in scope._FALLBACK

    monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", read)
    assert await _switch(state, slot) == "switched"
    assert len(bg_calls) == 1


@pytest.mark.asyncio
async def test_a_busy_pre_send_read_sends_nothing_and_says_why(
    tmp_path, preview, bg_calls, monkeypatch, caplog
):
    from kiro_crew.history import TranscriptBusy

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    read = chat_runner._bg_compact_digest_matches

    def _busy_at_send(*args):
        from kiro_crew.dashboard.background_compaction_rows import CorpusUnavailable

        raise CorpusUnavailable(TranscriptBusy.__name__)

    monkeypatch.setattr(chat_runner, "_bg_compact_digest_matches", _busy_at_send)
    with caplog.at_level("INFO"):
        assert await _start(state, slot, sessions) == "started"
    monkeypatch.setattr(chat_runner, "_bg_compact_digest_matches", read)

    assert bg_calls == []
    assert "dropped_transcript_unavailable" in caplog.text
    assert "dropped_transcript_changed" not in caplog.text


@pytest.mark.asyncio
async def test_no_switch_while_a_turn_holds_the_session(tmp_path, preview, bg_calls):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    sessions.busy = True

    assert await _switch(state, slot) == "busy"

    assert sessions.provider is not None
    assert chat_runner._BG_COMPACT_SUMMARIES[KEY].ready
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_a_summary_still_being_written_does_not_switch(tmp_path, preview, monkeypatch):
    from kiro_crew import llm_helpers

    gate = asyncio.Event()

    async def _slow(sessions, prompt, **kwargs):
        await gate.wait()
        return SUMMARY

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _slow)
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert chat_runner._start_background_summary(state, slot, KEY, sessions.provider) == "started"

    assert await _switch(state, slot) == "summary_pending"
    assert sessions.discards == []
    gate.set()
    await chat_runner._BG_COMPACT_SUMMARIES[KEY].task
    assert await _switch(state, slot) == "switched"


@pytest.mark.parametrize(
    ("arrange", "hold"),
    [
        (lambda s, slot: setattr(slot, "_pending_discard_conversation_key", KEY), "reset_queued"),
        (
            lambda s, slot: setattr(slot, "_question_pending", {"q-1": object()}),
            "interaction_pending",
        ),
    ],
    ids=["reset_queued", "question_pending"],
)
@pytest.mark.asyncio
async def test_a_hold_keeps_the_session(tmp_path, preview, bg_calls, arrange, hold):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    arrange(sessions, slot)
    assert await _switch(state, slot) == hold
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_attached_subagents_keep_the_session(tmp_path, preview, bg_calls, monkeypatch):
    attached = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_runner, "subagents_attached_async", attached)
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"

    assert await _switch(state, slot) == "subagents_attached"

    attached.assert_awaited_once_with(state, slot, KEY, "background_compaction")
    assert sessions.discards == []
    assert sessions.provider is not None
    assert chat_runner._BG_COMPACT_SUMMARIES[KEY].ready
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_a_slash_command_never_switches(tmp_path, preview, bg_calls):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot, is_slash=True) == "slash_command"
    assert sessions.discards == []


# ── dropping the summary ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_session_kas_compacted_on_its_own_drops_the_summary(tmp_path, preview, bg_calls):
    """KAS's ``summarization_completed`` mid-turn: the summary covers a history gone."""
    from kiro_crew.acp.types import EVENT_COMPACTION_STATUS, AcpEvent

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    turn = MagicMock()
    turn.state, turn.slot, turn.session_key = state, slot, KEY
    turn.client = sessions.provider
    turn.assistant_text = ""
    turn._deferred_cut_text = ""

    await chat_runner._on_compaction_status(
        turn, AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="KAS summary")
    )

    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES
    assert await _switch(state, slot) == "no_summary"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_replaced_session_drops_the_summary(tmp_path, preview, bg_calls):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    sessions.sid = "sid-2"

    assert await _switch(state, slot) == "session_changed"
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES and sessions.discards == []


@pytest.mark.asyncio
async def test_a_failed_summary_gives_the_session_todays_compaction_for_the_cooldown(
    tmp_path, preview, bg_calls
):
    sessions = _Sessions(80.0)
    sessions.provider.served_model = "raise"
    state, slot = _chat(tmp_path, sessions)

    assert await _start(state, slot, sessions) == "started"

    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES
    # Crew's threshold gate opens again for this session, and no summary starts.
    assert scope.applies(KEY, sessions.provider, 90.0) is False
    assert await _start(state, slot, sessions) == "out_of_scope"
    assert len(bg_calls) == 1


@pytest.mark.asyncio
async def test_the_cooldown_ends(tmp_path, preview, bg_calls):
    sessions = _Sessions(80.0)
    sessions.provider.served_model = "raise"
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    sid, until = scope._FALLBACK[KEY]
    assert until is not None

    # Its deadline passed: the session is covered again.
    scope._FALLBACK[KEY] = (sid, 0.0)
    assert scope.applies(KEY, sessions.provider, 90.0) is True


# ── the seed ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_switched_session_gets_the_summary_and_only_the_rows_after_it(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.messages.clear()
    slot.append("user", "old question", "msg u-1")
    slot.append("assistant", "old answer", "msg a-1")
    for row in slot.messages:
        row["ts"] = "2026-12-17T00:00:00+00:00"
    assert await _start(state, slot, sessions) == "started"
    slot.append("user", "new question", "msg u-2")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"
    assert await _switch(state, slot) == "switched"

    seed = await _replay(state, slot)

    assert seed.startswith(chat_runner.BG_COMPACT_NOTE)
    assert SUMMARY in seed
    assert "new question" in seed
    assert "old question" not in seed and "old answer" not in seed
    # A fresh cold start carries the full start; the switch arms no re-injection.
    assert "[REINJECTED AFTER COMPACTION" not in seed
    # The seed is kept until a first turn delivers it, then spent.
    assert chat_runner._BG_COMPACT_SEEDS[KEY].seeded
    chat_runner._spend_background_seed(KEY)
    assert KEY not in chat_runner._BG_COMPACT_SEEDS
    assert not (await _replay(state, slot)).startswith(chat_runner.BG_COMPACT_NOTE)


@pytest.mark.asyncio
async def test_a_request_the_queue_holds_back_is_never_summarized(
    tmp_path, preview, bg_calls, monkeypatch
):
    """A put-back request not yet run stays out of the summary, its digest and the seed."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("user", "the held request", "msg u-held")
    held = slot.messages[-1]
    held["ts"] = "2026-12-17T00:00:01+00:00"
    slot._queue.append(
        {"id": "q-1", "content": "the held request", PUT_BACK_KEY: "g1", "_responsive_row": held}
    )
    assert await _start(state, slot, sessions) == "started"
    (call,) = bg_calls
    assert "the opening request" in call["prompt"]
    assert "the held request" not in call["prompt"]
    # Still held at the switch: the digest matches, and the seed leaves it out too.
    assert await _switch(state, slot) == "switched"
    seed = await _replay(state, slot)
    assert SUMMARY in seed and "the held request" not in seed


@pytest.mark.asyncio
async def test_a_held_request_sent_since_the_summary_drops_it(tmp_path, preview, bg_calls):
    from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("user", "the held request", "msg u-held")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:01+00:00"
    slot._queue.append(
        {
            "id": "q-1",
            "content": "the held request",
            PUT_BACK_KEY: "g1",
            "_responsive_row": slot.messages[-1],
        }
    )
    assert await _start(state, slot, sessions) == "started"
    # The request ran: its row is history now, which the summary never read.
    slot._queue.clear()

    assert await _switch(state, slot) == "transcript_changed"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_summary_dropped_before_it_is_sent_spends_nothing(tmp_path, preview, bg_calls):
    """KAS compacting first (or any drop) while the summary waits for its session."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert chat_runner._start_background_summary(state, slot, KEY, sessions.provider) == "started"
    record = chat_runner._BG_COMPACT_SUMMARIES[KEY]

    chat_runner._drop_background_summary(KEY, "kas_compacted_first")
    await record.task

    assert bg_calls == []
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES


@pytest.mark.asyncio
async def test_the_setting_turned_off_before_the_summary_is_sent_spends_nothing(
    tmp_path, preview, bg_calls, caplog
):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert chat_runner._start_background_summary(state, slot, KEY, sessions.provider) == "started"
    record = chat_runner._BG_COMPACT_SUMMARIES[KEY]

    preview["on"] = False
    with caplog.at_level("INFO"):
        await record.task

    assert bg_calls == []
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES
    assert "dropped_setting_off" in caplog.text


@pytest.mark.asyncio
async def test_the_setting_turned_off_after_the_switch_replays_the_ordinary_tail(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"
    preview["on"] = False

    replay = await _replay(state, slot)

    assert not replay.startswith(chat_runner.BG_COMPACT_NOTE)
    assert SUMMARY not in replay
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_a_session_a_reset_started_without_replay_keeps_todays_compaction(
    tmp_path, preview, bg_calls
):
    """The transcript keeps what the reset dropped, so no summary may read it back."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    sessions.suppressed = True
    assert await _replay(state, slot) == ""

    assert await _start(state, slot, sessions) == "reset_without_replay"
    # A later session on the same reset conversation (a native resume) too.
    sessions.provider.session_id = "acp-2"
    assert await _start(state, slot, sessions) == "reset_without_replay"
    assert bg_calls == []
    assert scope.applies(KEY, sessions.provider, 90.0) is False
    # A cold start that replays the transcript brings the old rows back anyway.
    await _replay(state, slot)
    assert await _start(state, slot, sessions) == "started"


@pytest.mark.asyncio
async def test_the_reset_boundary_survives_a_gateway_restart(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew.session_map import SessionMap

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    sessions = _Sessions(80.0)
    sessions._session_map = SessionMap()
    state, slot = _chat(tmp_path, sessions)
    sessions.suppressed = True
    assert await _replay(state, slot) == ""

    # A restart: the in-memory table is gone, the session map is read from disk once
    # its write has landed.
    flush = sessions._session_map._flush_task
    if flush is not None:
        await flush
    chat_runner._BG_COMPACT_NO_REPLAY.clear()
    sessions._session_map = SessionMap()

    assert await _start(state, slot, sessions) == "reset_without_replay"
    assert bg_calls == []


def test_the_write_marks_move_on_any_write_through_the_log(tmp_path):
    """An append, a write by another log over the same folder, and a delete."""
    from kiro_crew.dashboard.background_compaction_rows import write_marks
    from kiro_crew.history import ConversationLog

    log, other = ConversationLog(tmp_path), ConversationLog(tmp_path)
    seen = [write_marks(log, [KEY])]
    log.append(KEY, "user", "a row")
    seen.append(write_marks(log, [KEY]))
    other.append(KEY, "assistant", "a reply")
    seen.append(write_marks(log, [KEY]))
    log.delete_session(KEY)
    seen.append(write_marks(log, [KEY]))
    assert len(set(seen)) == 4


def _seed_budget(monkeypatch, chars: int, switch: float = 80.0) -> None:
    """Make the seed budget *chars* for a 1M window at *switch*."""
    ratio = (chars + 0.5) / (1_000_000 * switch / 100 * 0.5)
    monkeypatch.setattr(scope, "SEED_CHARS_PER_TOKEN", ratio)
    assert scope.seed_budget_chars(switch, 1_000_000) == chars


def test_the_seed_budget_is_half_the_switch_line():
    # 80% of 1M is 800K tokens; half is 400K tokens at 1.6 chars each.
    assert scope.seed_budget_chars(80.0, 1_000_000) == 640_000
    assert scope.seed_budget_chars(80.0, None) == 0


@pytest.mark.asyncio
async def test_a_delta_alone_over_the_seed_cap_falls_back_to_todays_compaction(
    tmp_path, preview, bg_calls, monkeypatch
):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    _seed_budget(monkeypatch, 100)
    slot.append("user", "y" * 500, "msg u-2")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"

    assert await _switch(state, slot) == "fell_back"

    assert sessions.discards == [] and KEY not in chat_runner._BG_COMPACT_SUMMARIES
    # This session is back on today's path: no new summary, and the gate lets Crew
    # compact it again.
    assert scope.applies(KEY, sessions.provider, 90.0) is False
    assert await _start(state, slot, sessions) == "out_of_scope"
    # A new session on the chat is eligible again.
    sessions.provider.session_id = "acp-2"
    assert scope.eligible(KEY, sessions.provider, 90.0) is True


@pytest.mark.asyncio
async def test_a_summary_plus_delta_over_the_seed_cap_drops_the_summary(
    tmp_path, preview, bg_calls, monkeypatch
):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    slot.append("user", "y" * 40, "msg u-2")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"
    _seed_budget(monkeypatch, 60)

    assert await _switch(state, slot) == "seed_too_large"

    assert sessions.discards == [] and KEY not in chat_runner._BG_COMPACT_SUMMARIES
    assert scope.applies(KEY, sessions.provider, 90.0) is True


@pytest.mark.asyncio
async def test_rows_written_after_the_switch_past_its_budget_replay_the_ordinary_tail(
    tmp_path, preview, bg_calls, monkeypatch
):
    """A stopped first reply leaves a row the switch never measured: the bound still holds."""
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"
    seed = chat_runner._BG_COMPACT_SEEDS[KEY]
    assert seed.budget > 0
    # The first reply was stopped part way: its row is saved after the snapshot.
    slot.append("assistant", "z" * (seed.budget + 1), "msg a-late")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"

    replay = await _replay(state, slot)

    assert not replay.startswith(chat_runner.BG_COMPACT_NOTE)
    assert SUMMARY not in replay
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_the_summary_is_asked_to_fit_half_the_seed(tmp_path, preview, bg_calls):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    (call,) = bg_calls
    assert "under 320000 characters" in call["prompt"]
    assert call["max_output_bytes"] == 3 * 320_000


@pytest.mark.asyncio
async def test_a_low_setting_does_not_compact_every_turn(tmp_path, preview, bg_calls):
    """At 50%, a switch that lands at 45% (over the 40% start line) starts no new
    summary until the reading grows 10 points past its landing."""
    sessions = _Sessions(50.0, autocompact=50.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"
    chat_runner._spend_background_seed(KEY)
    sessions.provider, sessions.sid = _Provider(45.0), "sid-2"

    results = []
    for pct in (45.0, 48.0, 51.0, 54.9):
        sessions.provider.pct = pct
        results.append(await _start(state, slot, sessions))
        results.append(await _switch(state, slot))
    assert results == ["damped", "no_summary"] * 4
    assert len(bg_calls) == 1

    sessions.provider.pct = 55.0
    assert await _start(state, slot, sessions) == "started"
    assert len(bg_calls) == 2
    # One attempt at a time: a second turn end starts none while it is held.
    assert await _start(state, slot, sessions) == "summary_ready"
    assert len(bg_calls) == 2


# ── Crew's own threshold compaction (decision 4) ────────────────────────────


def _coordinator(explicit: bool):
    from kiro_crew.session_compaction import CompactionCoordinator

    co = CompactionCoordinator.__new__(CompactionCoordinator)
    co._owner = SimpleNamespace(
        _fold_key=lambda key: key,
        _sessions={},
        _cfg=SimpleNamespace(session=SimpleNamespace(autocompact_pct=50.0)),
    )
    co._deps = SimpleNamespace(
        is_cc_managed=lambda provider: False,
        logger=MagicMock(),
        context_pct_is_unknown=lambda provider: False,
        agent_autocompact_pct=lambda session: None,
    )
    co.state = SimpleNamespace(
        pct_overrides={KEY: 50.0, "cron:job-1": 50.0} if explicit else {},
        compacting=set(),
        # Tables of deadlines, empty: no cooldown or backoff is armed.
        **{"cooldown_until": {}, "timeout_backoff": {}},
    )
    return co


class _KasProvider(_Provider):
    harness_compact_verb_advertised = True
    compaction_unmanaged_backend = None


@pytest.mark.parametrize("on", [True, False])
def test_crews_threshold_compaction_stays_off_on_a_covered_chat(preview, on, monkeypatch):
    from kiro_crew import session_compaction

    monkeypatch.setattr(session_compaction, "_compact_unsupported_backend", lambda p: None)
    preview["on"] = on
    co = _coordinator(explicit=True)
    provider = _KasProvider(60.0)
    # Until the dashboard's turn end takes the session on, Crew compacts as before.
    assert co._gate_rung(KEY, provider, 60.0, log=True) is None
    scope.cover(KEY, provider)

    rung = co._gate_rung(KEY, provider, 60.0, log=True)

    assert rung == ("background_compaction" if on else None)
    # A cron chat keeps Crew's threshold compaction either way.
    scope.cover("cron:job-1", provider)
    assert co._gate_rung("cron:job-1", provider, 60.0, log=True) is None


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
@pytest.mark.asyncio
async def test_a_private_chat_keeps_crews_threshold_compaction_from_the_start(
    tmp_path, preview, bg_calls, monkeypatch, mode
):
    from kiro_crew import session_compaction

    monkeypatch.setattr(session_compaction, "_compact_unsupported_backend", lambda p: None)
    co = _coordinator(explicit=True)
    provider = _KasProvider(60.0)
    sessions = _Sessions(80.0)
    sessions.provider = provider
    state, slot = _chat(tmp_path, sessions)
    slot.memory_mode = mode

    assert co._gate_rung(KEY, provider, 60.0, log=True) is None
    assert await _start(state, slot, sessions) == "private"
    assert co._gate_rung(KEY, provider, 60.0, log=True) is None


# ── context-cap chats (decision 3) ──────────────────────────────────────────


@pytest.mark.parametrize(("capped", "checked"), [("out_of_scope", True), ("trimmed", False)])
@pytest.mark.asyncio
async def test_a_turn_start_checks_the_switch_before_its_claim_unless_the_cap_trimmed(
    monkeypatch, capped, checked
):
    """The cap runs first; a chat it just trimmed has no session left to switch."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_TEXT_CHUNK,
        STOP_REASON_END_TURN,
        AcpEvent,
    )

    seen: list[tuple[str, int]] = []

    async def _cap(state, slot, session_key, cfg, *, is_slash, kiro_agent=None):
        return capped

    async def _bg(state, slot, session_key, *, is_slash):
        seen.append((session_key, state.sessions.get_or_create.call_count))
        return "no_summary"

    monkeypatch.setattr(chat_runner, "_cap_conductor_context", _cap)
    monkeypatch.setattr(chat_runner, "_switch_background_compaction", _bg)
    ended: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "_start_background_summary",
        lambda state, slot, session_key, client: ended.append(session_key) or "out_of_scope",
    )

    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )

    assert seen == ([("dashboard:chat-1", 0)] if checked else [])
    # The turn end is where a summary starts.
    assert ended == ["dashboard:chat-1"]
    assert record.stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_conductors_cold_trim_still_runs_with_the_setting_on(tmp_path, preview):
    from test_conductor_context_cap import _cfg
    from test_conductor_context_cap import _Provider as _CapProvider
    from test_conductor_context_cap import _Sessions as _CapSessions

    # The stand-in's default clock reads the previous turn an hour ago: a cold cache.
    sessions = _CapSessions(_CapProvider(412_000))
    state, slot = _state(tmp_path), _slot("member-kirocrew-conductor")
    state.sessions = sessions
    slot.agent = "kirocrew-conductor"

    result = await chat_runner._cap_conductor_context(
        state, slot, "dashboard:member-kirocrew-conductor", _cfg(), is_slash=False
    )
    assert result == "trimmed"


# ── the attempt log line ────────────────────────────────────────────────────


def _attempts(caplog) -> list[dict[str, Any]]:
    import json

    prefix = "Background compaction attempt: "
    return [
        json.loads(r.getMessage()[len(prefix) :])
        for r in caplog.records
        if r.getMessage().startswith(prefix)
    ]


@pytest.mark.asyncio
async def test_a_switched_attempt_logs_one_line_with_tokens_before_and_after(
    tmp_path, preview, bg_calls, caplog
):
    caplog.set_level("INFO")
    sessions = _Sessions(72.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    sessions.provider.pct = 81.0
    assert await _switch(state, slot) == "switched"
    assert _attempts(caplog) == []

    # The new session's first turn end gives the tokens after.
    sessions.provider, sessions.sid = _Provider(12.0), "sid-2"
    assert await _start(state, slot, sessions) == "below_start"

    (line,) = _attempts(caplog)
    assert line["outcome"] == "switched"
    assert line["pct_start"] == 72.0 and line["pct_switch"] == 81.0
    assert line["tokens_before"] == 810_000 and line["tokens_after"] == 120_000
    assert isinstance(line["summary_secs"], float)


@pytest.mark.asyncio
async def test_a_kas_compaction_first_logs_its_outcome(tmp_path, preview, bg_calls, caplog):
    caplog.set_level("INFO")
    sessions = _Sessions(75.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"

    chat_runner._drop_background_summary(KEY, "kas_compacted_first")

    (line,) = _attempts(caplog)
    assert line["outcome"] == "dropped_kas_compacted_first"
    assert line["pct_start"] == 75.0 and line["tokens_before"] == 750_000


@pytest.mark.parametrize(
    ("error", "outcome"), [(RuntimeError("refused"), "failed"), (asyncio.TimeoutError(), "timeout")]
)
@pytest.mark.asyncio
async def test_a_failed_or_timed_out_summary_logs_its_outcome(
    tmp_path, preview, monkeypatch, caplog, error, outcome
):
    from kiro_crew import llm_helpers

    async def _raise(sessions, prompt, **kwargs):
        raise error

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _raise)
    caplog.set_level("INFO")
    sessions = _Sessions(75.0)
    state, slot = _chat(tmp_path, sessions)

    assert await _start(state, slot, sessions) == "started"

    (line,) = _attempts(caplog)
    assert line["outcome"] == outcome and line["pct_start"] == 75.0


@pytest.mark.asyncio
async def test_the_seed_keeps_every_row_after_the_snapshot_whole(
    tmp_path, preview, bg_calls, monkeypatch
):
    """The replay clips a note to 2,000 chars and keeps 10 notes; the seed keeps all."""
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    slot.append("inject", "N" * 2_999 + "!", "msg n-0")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"
    for i in range(1, 15):
        slot.append("inject", f"note-{i:02d}", f"msg n-{i}")
        slot.messages[-1]["ts"] = f"2999-01-01T00:00:{i:02d}+00:00"
    assert await _switch(state, slot) == "switched"

    seed = await _replay(state, slot)

    assert "N" * 2_999 + "!" in seed
    assert all(f"note-{i:02d}" in seed for i in range(1, 15))


@pytest.mark.asyncio
async def test_rows_over_the_cap_fall_back_rather_than_be_cut(
    tmp_path, preview, bg_calls, monkeypatch
):
    """Many short rows whose sum is over the cap are not cut down to fit."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    _seed_budget(monkeypatch, 1_000)
    for i in range(600):
        slot.append("user", f"row {i:03d}", f"msg r-{i}")
        slot.messages[-1]["ts"] = f"2999-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00"

    assert await _switch(state, slot) == "fell_back"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_large_seed_reaches_the_first_message_head_and_all(
    tmp_path, env, preview, bg_calls, monkeypatch  # noqa: F811
):
    """The session start keeps a seed near the cap whole: its note and summary too."""
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    slot.append("user", "z" * 500_000 + " NEWEST", "msg u-2")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"
    assert await _switch(state, slot) == "switched"
    seed = await _replay(state, slot)

    message, _ = env.builder.build_message(
        "hello",
        True,
        session_key="dashboard:member-x",
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
        compressed_history=seed,
    )

    assert "[Context compacted:" in message
    assert SUMMARY in message and "NEWEST" in message


# ── the summary's input ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_summary_reads_every_row_whole(tmp_path, preview, bg_calls):
    """The replay keeps 10 notes of 2,000 chars at most; the summary reads them all."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("inject", "N" * 2_999 + "!", "msg n-0")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:01+00:00"
    for i in range(1, 15):
        slot.append("inject", f"note-{i:02d}", f"msg n-{i}")
        slot.messages[-1]["ts"] = f"2026-12-17T00:00:{i + 1:02d}+00:00"

    assert await _start(state, slot, sessions) == "started"

    prompt = bg_calls[0]["prompt"]
    assert "N" * 2_999 + "!" in prompt
    assert all(f"note-{i:02d}" in prompt for i in range(1, 15))


@pytest.mark.asyncio
async def test_rows_over_the_input_budget_keep_todays_compaction(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew.dashboard import background_compaction_summary as summary_mod

    monkeypatch.setattr(summary_mod, "SUMMARY_INPUT_CHARS", 10)
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)

    assert await _start(state, slot, sessions) == "started"

    assert bg_calls == [] and KEY not in chat_runner._BG_COMPACT_SUMMARIES
    assert scope.applies(KEY, sessions.provider, 90.0) is False


@pytest.mark.asyncio
async def test_the_summary_reads_rows_size_rotation_archived(
    tmp_path, preview, bg_calls, monkeypatch
):
    """A long chat's oldest rows move to the rotated archive; the summary still reads them."""
    from kiro_crew import history as history_module

    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 400)
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 3)
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.messages.clear()
    for i in range(12):
        state.conversation_log.append(KEY, "user", f"row-{i:02d} " + "x" * 60)
    assert state.conversation_log.read_rotated_messages(KEY), "nothing rotated"

    assert await _start(state, slot, sessions) == "started"

    prompt = bg_calls[0]["prompt"]
    assert all(f"row-{i:02d}" in prompt for i in range(12))


@pytest.mark.parametrize("error", [RuntimeError("late"), asyncio.TimeoutError()])
@pytest.mark.asyncio
async def test_a_summary_failing_after_it_was_dropped_logs_one_attempt(
    tmp_path, preview, monkeypatch, caplog, error
):
    from kiro_crew import llm_helpers

    gate = asyncio.Event()

    async def _late(sessions, prompt, **kwargs):
        await gate.wait()
        raise error

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _late)
    caplog.set_level("INFO")
    sessions = _Sessions(75.0)
    state, slot = _chat(tmp_path, sessions)
    assert chat_runner._start_background_summary(state, slot, KEY, sessions.provider) == "started"
    task = chat_runner._BG_COMPACT_SUMMARIES[KEY].task

    chat_runner._drop_background_seed(state, KEY)
    gate.set()
    await task

    (line,) = _attempts(caplog)
    assert line["outcome"] == "dropped_conversation_reset"
    # The dropped session keeps background compaction: no fallback was armed.
    assert scope.applies(KEY, sessions.provider, 90.0) is True


# ── rewrites of the covered rows ────────────────────────────────────────────


def _clear(slot):
    slot.append("user", "/clear", "msg clr")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:05+00:00"


def _edit(slot):
    slot.messages[0]["content"] = "an edited request"


def _variant(slot):
    slot.messages[1]["content"] = "the other variant"


def _delete_and_recreate(slot):
    slot.messages.clear()


REWRITES = [_clear, _edit, _variant, _delete_and_recreate]


async def _covered_chat(tmp_path, monkeypatch):
    """A chat whose summary covers a request and a reply, both in the live window."""
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("assistant", "the first reply", "msg a-0")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:01+00:00"
    return sessions, state, slot


def _delete_chat(state, slot, sessions):
    """A permanent delete: the slot leaves the registry and its session ends."""
    state._slots.pop(slot.key, None)
    sessions.sid = ""


def _clear_history(state, slot, sessions):
    """A bulk history clear on a chat whose slot stays: its session ends."""
    sessions.sid = ""


def _rewrite_rows(state, slot, sessions):
    _edit(slot)


def _rewrite_disk_only(state, slot, sessions):
    """A write to the transcript files that leaves the live window as it was."""
    state.conversation_log.append(KEY, "user", "a row written to disk only")


@pytest.mark.parametrize(
    "change", [_delete_chat, _clear_history, _rewrite_rows], ids=lambda f: f.__name__.strip("_")
)
@pytest.mark.asyncio
async def test_a_chat_deleted_or_rewritten_while_its_summary_waits_sends_nothing(
    tmp_path, preview, bg_calls, monkeypatch, change
):
    """The prompt was built before the session came: it is checked again before it goes."""
    from kiro_crew import llm_helpers

    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    state._slots[slot.key] = slot
    send = llm_helpers.run_bg_oneliner

    async def _session_comes_later(*args, **kwargs):
        # The change lands after the prompt was built, while the session is acquired.
        change(state, slot, sessions)
        return await send(*args, **kwargs)

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _session_comes_later)
    assert await _start(state, slot, sessions) == "started"

    assert bg_calls == []
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES


@pytest.mark.parametrize(
    "change",
    [_delete_chat, _clear_history, _rewrite_rows, _rewrite_disk_only],
    ids=lambda f: f.__name__.strip("_"),
)
@pytest.mark.asyncio
async def test_a_change_during_the_pre_send_read_still_sends_nothing(
    tmp_path, preview, bg_calls, monkeypatch, change
):
    """The checks run after the transcript read, so a change during it is seen too."""
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    state._slots[slot.key] = slot
    read = chat_runner._bg_compact_digest_matches
    seen: list[bool] = []

    def _read_then_change(*args):
        matched = read(*args)
        seen.append(matched)
        change(state, slot, sessions)
        return matched

    monkeypatch.setattr(chat_runner, "_bg_compact_digest_matches", _read_then_change)
    assert await _start(state, slot, sessions) == "started"

    # The read itself matched: only the checks after it refuse the send.
    assert seen == [True]

    assert bg_calls == []
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES


@pytest.mark.parametrize(
    "change",
    [_delete_chat, _clear_history, _rewrite_rows, _rewrite_disk_only, "preview_off"],
    ids=lambda f: f if isinstance(f, str) else f.__name__.strip("_"),
)
@pytest.mark.asyncio
async def test_a_change_after_the_pre_send_check_still_sends_nothing(
    tmp_path, preview, bg_calls, monkeypatch, change
):
    """Between the pre-send check and the prompt's write the gate is asked once more."""
    from kiro_crew import llm_helpers

    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    state._slots[slot.key] = slot
    send = llm_helpers.run_bg_oneliner

    async def _late_change(*args, **kwargs):
        confirm = kwargs.pop("confirm_session")

        async def _confirm_then_change(session):
            await confirm(session)
            if change == "preview_off":
                preview["on"] = False
            else:
                change(state, slot, sessions)

        return await send(*args, confirm_session=_confirm_then_change, **kwargs)

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", _late_change)
    assert await _start(state, slot, sessions) == "started"

    assert bg_calls == []
    assert KEY not in chat_runner._BG_COMPACT_SUMMARIES


@pytest.mark.parametrize("rewrite", REWRITES, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.asyncio
async def test_a_rewrite_before_the_switch_drops_the_summary(
    tmp_path, preview, bg_calls, monkeypatch, rewrite
):
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    assert await _start(state, slot, sessions) == "started"

    rewrite(slot)

    assert await _switch(state, slot) == "transcript_changed"
    assert sessions.discards == [] and KEY not in chat_runner._BG_COMPACT_SUMMARIES


@pytest.mark.parametrize("rewrite", REWRITES, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.asyncio
async def test_a_rewrite_after_the_switch_gives_the_ordinary_replay(
    tmp_path, preview, bg_calls, monkeypatch, rewrite
):
    """A seed is used only while the rows it covers are unchanged."""
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"

    rewrite(slot)
    seed = await _replay(state, slot)

    assert SUMMARY not in seed and not seed.startswith(chat_runner.BG_COMPACT_NOTE)
    assert KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_a_regenerate_turn_never_switches(tmp_path, preview, bg_calls, monkeypatch):
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    assert await _start(state, slot, sessions) == "started"
    monkeypatch.setattr(chat_runner, "owned_regenerate_target", lambda slot: object())

    assert await _switch(state, slot) == "regenerate"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_seed_covering_the_reply_a_regenerate_replaces_is_not_used(
    tmp_path, preview, bg_calls, monkeypatch
):
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"
    replaced = slot.messages[1]
    monkeypatch.setattr(chat_runner, "regenerate_replaced_rows", lambda slot: [replaced])

    seed = await _replay(state, slot)

    assert SUMMARY not in seed and "the first reply" not in seed


@pytest.mark.asyncio
async def test_the_switch_waits_while_a_kas_workflow_holds_the_session(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew.dashboard import slot_retention

    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"
    monkeypatch.setattr(slot_retention, "kas_run_held", lambda state, slot: True)

    assert await _switch(state, slot) == "busy"
    assert sessions.provider is not None
    assert chat_runner._BG_COMPACT_SUMMARIES[KEY].ready


@pytest.mark.parametrize("held", ["wake_unread", "wake_awaited"])
@pytest.mark.asyncio
async def test_the_switch_waits_for_the_turn_a_jobs_end_starts(
    tmp_path, preview, bg_calls, monkeypatch, held
):
    """The turn that reports a job's result lives in the session the switch would end."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard.background_tasks import is_bot_slot

    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("acp-1", bt.BACKEND_KAS))
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert not is_bot_slot(slot)
    assert await _start(state, slot, sessions) == "started"
    pending = {"unread": held == "wake_unread"}
    sessions.provider.agent_turn_pending = lambda: pending["unread"]
    if held == "wake_awaited":
        bt.STORE.upsert("acp-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        bt.STORE.upsert("acp-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)

    assert await _switch(state, slot) == "busy"
    assert sessions.provider is not None
    assert chat_runner._BG_COMPACT_SUMMARIES[KEY].ready
    assert KEY not in chat_runner._BG_COMPACT_SEEDS

    # The turn was read: the next turn start switches with the same summary.
    pending["unread"] = False
    if held == "wake_awaited":
        bt.STORE._records["acp-1"].ended_awaiting_wake = 0.0
    assert await _switch(state, slot) == "switched"


@pytest.mark.asyncio
async def test_the_switch_waits_while_a_kas_workflow_launch_is_in_flight(
    tmp_path, preview, bg_calls
):
    """From the launch's settle to its run's registration the router holds nothing yet."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    assert await _start(state, slot, sessions) == "started"

    with chat_runner._bg_compact_launch_hold(KEY):
        assert await _switch(state, slot) == "busy"
    assert KEY not in chat_runner._BG_COMPACT_LAUNCHES
    assert await _switch(state, slot) == "switched"


@pytest.mark.parametrize(
    ("message", "switches"),
    [
        ("hello", True),
        ("[Workflow `w` done] the run ended (observe " + "0" * 32 + ")", False),
        ("Reconnect workflow runs (reconnect " + "0" * 32 + ")", False),
    ],
    ids=["ordinary", "observe", "reconnect"],
)
@pytest.mark.asyncio
async def test_a_workflow_observe_or_reconnect_turn_settles_without_a_switch(
    monkeypatch, message, switches
):
    """Those turns read the session a run lives in: a switch first would lose it."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_END_TURN, AcpEvent

    settle = chat_runner._settle_live_session
    asked: list[bool] = []

    async def _spy(*args, **kwargs):
        asked.append(kwargs.get("switch_background", True))
        return await settle(*args, **kwargs)

    monkeypatch.setattr(chat_runner, "_settle_live_session", _spy)
    await run_turn(
        TurnScript(
            message=message,
            events=[AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)],
        )
    )

    assert asked == [switches]


@pytest.mark.asyncio
async def test_the_summary_reads_only_the_rows_its_digest_covers(tmp_path, preview, bg_calls):
    """A row stamped after the snapshot is the delta's, never the summary's."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.append("user", "a later row", "msg u-late")
    slot.messages[-1]["ts"] = "2999-01-01T00:00:00+00:00"

    assert await _start(state, slot, sessions) == "started"

    assert "the opening request" in bg_calls[0]["prompt"]
    assert "a later row" not in bg_calls[0]["prompt"]
    # Withdrawing that row later changes nothing the summary holds.
    slot.messages.pop()
    assert await _switch(state, slot) == "switched"


# ── private chats, a bounded corpus, a failed read ──────────────────────────


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
@pytest.mark.asyncio
async def test_a_private_chat_gets_no_summary_and_keeps_todays_compaction(
    tmp_path, preview, bg_calls, mode
):
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    slot.memory_mode = mode

    assert await _start(state, slot, sessions) == "private"

    assert bg_calls == []
    assert scope.applies(KEY, sessions.provider, 90.0) is False


@pytest.mark.parametrize("exit_", ["unknown_model", "no_session"])
@pytest.mark.asyncio
async def test_an_exit_before_the_summary_keeps_crews_threshold_compaction(
    tmp_path, preview, bg_calls, exit_
):
    """Only a summary about to be written takes the session on; an early exit does not."""
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    if exit_ == "unknown_model":
        # An ``auto`` chat before KAS names the model it served.
        sessions.provider.served_model = ""
    else:
        sessions.sid = ""

    assert await _start(state, slot, sessions) == exit_

    assert bg_calls == []
    assert scope.applies(KEY, sessions.provider, 90.0) is False


@pytest.mark.parametrize("switch_background", [True, False])
@pytest.mark.asyncio
async def test_the_settle_switches_only_when_asked(tmp_path, monkeypatch, switch_background):
    """The live-session settle runs the background switch unless its caller opts out."""
    from kiro_crew.dashboard import session_control

    async def _none(*args, **kwargs):
        return None

    async def _default_model(*args, **kwargs):
        return ""

    async def _fresh(*args, **kwargs):
        from kiro_crew.agent_sdk.spec_hooks import PROJECTION_FRESH

        return PROJECTION_FRESH

    switched: list[str] = []

    async def _switch(state, slot, session_key, *, is_slash):
        switched.append(session_key)
        return "no_summary"

    async def _cap(*args, **kwargs):
        return "out_of_scope"

    monkeypatch.setattr(chat_runner, "_chat_default_model", _default_model)
    monkeypatch.setattr(chat_runner, "_live_session_off_chat", lambda *a, **k: False)
    monkeypatch.setattr(chat_runner, "_consume_pending_reset", _none)
    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", _none)
    monkeypatch.setattr(chat_runner, "_cap_conductor_context", _cap)
    monkeypatch.setattr(chat_runner, "_switch_background_compaction", _switch)
    monkeypatch.setattr(chat_runner, "invalidate_stale_kas_session", _fresh)
    monkeypatch.setattr(session_control, "apply_pending_model_pick", lambda *a, **k: False)
    monkeypatch.setattr(session_control, "apply_deferred_model_switch", _none)
    state, slot = _state(tmp_path), _slot(SLOT)

    await chat_runner._settle_live_session(
        state,
        slot,
        KEY,
        None,
        kiro_agent=None,
        crew_alias="",
        agent_model="",
        is_slash=False,
        person_projection=False,
        require_binding=lambda: None,
        switch_background=switch_background,
    )

    assert switched == ([KEY] if switch_background else [])


@pytest.mark.asyncio
async def test_a_kas_workflow_launch_settles_the_chat_without_a_background_switch(
    tmp_path, monkeypatch
):
    """The launch claims the chat's session, so a switch there would discard it (a 409)."""
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_FRESH
    from kiro_crew.dashboard.handlers import kas_workflows

    calls: list[dict] = []

    async def _settle(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(default_model="", projection=PROJECTION_FRESH)

    async def _resolved(slot, key):
        return SimpleNamespace(cfg=None, kiro_agent=None, crew_alias="", agent_model="")

    monkeypatch.setattr(chat_runner, "_settle_live_session", _settle)
    monkeypatch.setattr(chat_runner, "_resolve_slot_bindings", _resolved)
    monkeypatch.setattr(chat_runner, "_chat_binding", lambda slot: ("bound",))

    assert await kas_workflows._settle_idle_chat(_state(tmp_path), _slot(SLOT), KEY) is True

    assert [c.get("switch_background") for c in calls] == [False]


@pytest.mark.asyncio
async def test_a_corpus_over_the_byte_bound_is_declined_before_it_is_read(
    tmp_path, preview, bg_calls, monkeypatch
):
    from kiro_crew.dashboard import background_compaction_rows as covered_rows

    monkeypatch.setattr(covered_rows, "_DELTA_MAX_CORPUS_BYTES", 10)
    sessions = _Sessions(80.0)
    state, slot = _chat(tmp_path, sessions)
    state.conversation_log.append(KEY, "user", "x" * 100)
    read = MagicMock(side_effect=AssertionError("the corpus was read"))
    monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", read)

    assert await _start(state, slot, sessions) == "started"

    assert bg_calls == [] and read.call_count == 0
    assert scope.applies(KEY, sessions.provider, 90.0) is False


@pytest.mark.asyncio
async def test_a_failed_read_at_the_cold_start_replays_the_ordinary_tail(
    tmp_path, preview, bg_calls, monkeypatch
):
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"
    monkeypatch.setattr(
        state.conversation_log,
        "derive_messages_chained_full_with_keys",
        MagicMock(side_effect=OSError("segment vanished")),
    )

    seed = await _replay(state, slot)

    assert SUMMARY not in seed and KEY not in chat_runner._BG_COMPACT_SEEDS


@pytest.mark.asyncio
async def test_the_cold_start_uses_the_seed_when_this_turns_message_is_covered(
    tmp_path, preview, bg_calls, monkeypatch
):
    """A message queued before the summary and run after the switch is the turn's
    current message; it does not make the seed's digest differ."""
    sessions, state, slot = await _covered_chat(tmp_path, monkeypatch)
    slot.append("user", "a queued request", "msg u-q")
    slot.messages[-1]["ts"] = "2026-12-17T00:00:02+00:00"
    queued = slot.messages[-1]
    assert await _start(state, slot, sessions) == "started"
    assert await _switch(state, slot) == "switched"

    seed = await chat_runner._session_replay_history(
        state,
        SimpleNamespace(conversation_log=state.conversation_log),
        slot,
        _Provider(10.0),
        KEY,
        _context_is_new=True,
        _provider_has_history=False,
        _current_replay_message=queued,
    )

    assert seed.startswith(chat_runner.BG_COMPACT_NOTE) and SUMMARY in seed

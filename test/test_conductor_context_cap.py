"""The conductor context cap (``docs/request-for-change/rfc-conductor-context-cap.md``).

Section 5 of the RFC asks for a test per rule and per hold, each failing first: the
cold-only gate (a warm cache is never trimmed), the 300-s clock read from the previous turn's release rather than its
acquire, the damping guard, an unknown reading, a slash command, a queued reset, a
pending question, attached sub-agents, a refused teardown and the off switch; and
for the seed, its budget, its note, its snapshot and the notice row its replay
skips. The check runs through ``chat_runner._cap_conductor_context`` on a real slot
and dashboard state, against a session manager that answers like one live KAS
session; the seed through ``chat_runner._session_replay_history`` on a real
transcript; the call site through one whole dashboard turn.

Invariant: a conductor turn either runs on its old session untouched (every hold) or
starts a new one whose replay is the seed, and only a turn start ever trims.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _slot, _state
from member_essential_context_helpers import env  # noqa: F401  (fixture)
from turn_harness import TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.context import build_session_replay
from kiro_crew.dashboard import chat_runner

KEY = "dashboard:member-kirocrew-conductor"
CONDUCTOR = "kirocrew-conductor"
#: ``meta.notice`` on the trim's row: the contract the replay and the compaction card read.
NOTICE = "context_cap"
#: The block the stand-in session-ledger reader answers with.
SNAPSHOT = "[work ledger — durable state for this session; authoritative over memory of prior cycles]\ngoal: ship"


@pytest.fixture(autouse=True)
def _forget_trims():
    # Read with a default so that, with the cap reverted, each test fails at its own
    # assertion rather than every one erroring here.
    trims = getattr(chat_runner, "_CONTEXT_CAP_TRIMS", {})
    ratios = getattr(chat_runner, "_CONTEXT_CAP_CHARS_PER_TOKEN", {})
    trims.clear()
    ratios.clear()
    yield
    trims.clear()
    ratios.clear()


class _Provider:
    """A live KAS session's context meter."""

    harness_managed_compaction_backend: Any = "kas"

    def __init__(
        self, tokens: int, *, window: int = 1_000_000, unknown: bool = False, reports_window=True
    ) -> None:
        self.pct = tokens * 100 / window
        self.window = window if reports_window else 0
        self.unknown = unknown

    def context_usage_pct(self) -> float:
        return self.pct

    def context_usage_unknown(self) -> bool:
        return self.unknown

    def context_window_tokens(self) -> int:
        return self.window


class _Sessions:
    """The session-manager calls the cap and the replay make, for one live session.

    A plain class rather than a mock: a call the cap is not expected to make is an
    AttributeError, not a truthy answer.
    """

    def __init__(
        self, provider: _Provider | None, *, idle_secs: float = 3_600.0, sid: str = "sid-1"
    ) -> None:
        self.provider = provider
        self.sid = sid
        #: The backend the session map records for the mapped session.
        self.backend = "kas"
        self.busy = False
        #: A start is loading the saved conversation (a resume prefetch).
        self.restoring = False
        self.history_owed = False
        self.suppressed = False
        self.discards: list[tuple[str, bool, bool]] = []
        self._sessions: dict[str, Any] = {}
        self.set_idle(idle_secs)

    def set_idle(self, idle_secs: float) -> None:
        self._sessions[KEY] = SimpleNamespace(last_used=time.monotonic() - idle_secs)

    def get_provider(self, key: str) -> _Provider | None:
        return self.provider if key == KEY else None

    def mapped_sid(self, key: str) -> str:
        return self.sid

    def resumable_sid(self, key: str) -> str | None:
        return self.sid or None

    def conversation_provider(self, key: str) -> str:
        return self.backend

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
        return self.restoring

    async def discard_conversation(
        self,
        key: str,
        *,
        replay: bool = True,
        skip_if_busy: bool = False,
        refuse_only_on_active_turn: bool = False,
        refuse_if=None,
    ) -> bool:
        self.discards.append((key, replay, skip_if_busy))
        if refuse_if is not None and refuse_if():
            return False
        if skip_if_busy and self.busy:
            return False
        self.provider, self.sid = None, ""
        return True

    def start_session(self, tokens: int, *, sid: str, idle_secs: float = 3_600.0) -> None:
        """The session the next turn's claim starts, as it reads at a later turn start."""
        self.provider, self.sid = _Provider(tokens), sid
        self.set_idle(idle_secs)


def _cfg(on: bool = True, *, worker: bool = False) -> Any:
    return SimpleNamespace(session=SimpleNamespace(context_cap=on, worker_context_cap=worker))


def _conductor(tmp_path, sessions: _Sessions) -> tuple[Any, Any]:
    state, slot = _state(tmp_path), _slot("member-kirocrew-conductor")
    state.sessions = sessions
    slot.agent = CONDUCTOR
    return state, slot


async def _check(
    state, slot, *, cfg: Any = None, is_slash: bool = False, kiro_agent: str | None = None
) -> str:
    """The turn-start check; *kiro_agent* is the agent the turn resolved for the slot."""
    # Passed only when named, so the tests that do not need it run on a build without it.
    resolved = {} if kiro_agent is None else {"kiro_agent": kiro_agent}
    return await chat_runner._cap_conductor_context(
        state, slot, KEY, _cfg() if cfg is None else cfg, is_slash=is_slash, **resolved
    )


def _notices(slot) -> list[dict]:
    return [m for m in slot.messages if (m.get("meta") or {}).get("notice") == NOTICE]


# ── the rules ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("tokens", "idle", "rule"),
    [
        (400_001, 0.0, None),
        (900_000, 299.9, None),
        (900_000, None, None),
        (200_001, 300.0, "B"),
        (200_000, 300.0, None),
        (200_001, 299.9, None),
        (200_001, None, None),
        (900_000, 300.0, "B"),
    ],
)
def test_only_a_cold_cache_over_the_line_trims(tokens, idle, rule):
    """Past 200K once 300 s have passed; a warm or unknown cache never, at any size."""
    assert chat_runner._context_cap_rule(tokens, idle) == rule


@pytest.mark.parametrize("tokens", [412_000, 900_000])
@pytest.mark.asyncio
async def test_a_warm_conductor_over_400k_is_never_trimmed(tmp_path, tokens):
    """No warm-cache line: the window and KAS compaction carry a warm chat."""
    sessions = _Sessions(_Provider(tokens), idle_secs=0.0)
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot) == "below_marks"

    assert sessions.discards == []
    assert chat_runner._take_context_cap_seed(KEY) is False


@pytest.mark.asyncio
async def test_a_cold_conductor_over_400k_is_trimmed(tmp_path):
    sessions = _Sessions(_Provider(412_000), idle_secs=300.0)
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot) == "trimmed"

    assert sessions.discards == [(KEY, True, True)]
    assert slot.messages == []
    assert chat_runner._take_context_cap_seed(KEY) is True


@pytest.mark.asyncio
async def test_conductor_modes_default_agent_is_in_the_wake_reset_set(tmp_path):
    """``autonudge_selfarm.WAKE_RESET_AGENTS`` holds conductor mode's default agent, so
    its context cap and wake reset run for a conductor mode chat."""
    from kiro_crew import crew_mode
    from kiro_crew.autonudge_selfarm import WAKE_RESET_AGENTS

    assert crew_mode.DEFAULT_CREW_MODE_AGENT in WAKE_RESET_AGENTS
    sessions = _Sessions(_Provider(412_000), idle_secs=300.0)
    state, slot = _conductor(tmp_path, sessions)
    slot.agent = crew_mode.DEFAULT_CREW_MODE_AGENT
    assert await _check(state, slot) == "trimmed"


@pytest.mark.asyncio
async def test_a_trim_appends_no_transcript_row(tmp_path):
    """The rows the reply scans read are the same before and after a trim."""
    from kiro_crew.dashboard.chat_backfill import _is_conversational
    from kiro_crew.dashboard.state_parts.transcript_rows import is_turn_interrupted

    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    slot.append("assistant", "done", "msg msg-a")
    slot.append("user", "next", "msg msg-u")
    before = [dict(m) for m in slot.messages]

    assert await _check(state, slot) == "trimmed"

    assert slot.messages == before
    # Interrupted-turn detection, Slack backfill and the Regenerate target all
    # read these rows, so each answers as it does with no trim.
    assert is_turn_interrupted(slot.messages) is True
    assert [m["content"] for m in slot.messages if _is_conversational(m)] == ["done", "next"]


@pytest.mark.asyncio
async def test_rule_b_trims_over_200k_once_the_previous_turn_ended_a_cache_life_ago(tmp_path):
    sessions = _Sessions(_Provider(250_000), idle_secs=3_600.0)
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot) == "trimmed"
    assert sessions.discards == [(KEY, True, True)]


@pytest.mark.asyncio
async def test_a_warm_session_between_the_marks_is_left_alone(tmp_path):
    sessions = _Sessions(_Provider(250_000), idle_secs=0.0)
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot) == "below_marks"
    assert sessions.discards == [] and _notices(slot) == []


@pytest.mark.asyncio
async def test_the_clock_is_the_previous_turns_release_not_its_acquire(tmp_path):
    """A long turn that ended a minute ago is warm, however long ago it acquired."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager, _Session

    mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    record = _Session(provider=_Provider(250_000))
    mgr._sessions[mgr._fold_key(KEY)] = record
    state, slot = _state(tmp_path), _slot("member-kirocrew-conductor")
    state.sessions = mgr
    slot.agent = CONDUCTOR
    # Held so a fired rule stops at a hold instead of tearing the session down.
    slot._pending_discard_conversation_key = KEY
    # The turn acquired eleven minutes ago and is still running.
    await record.semaphore.acquire()
    record.last_used = time.monotonic() - 660.0
    assert await _check(state, slot) == "reset_queued"

    mgr.release(KEY)

    assert await _check(state, slot) == "below_marks"


# ── the damping guard ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_trimmed_session_is_not_trimmed_again_until_it_grows_50k_past_its_first_reading(
    tmp_path,
):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    assert await _check(state, slot) == "trimmed"
    # The trim landed high: Rule B fires at the first cold turn start on the new session.
    sessions.start_session(215_000, sid="sid-2", idle_secs=3_600.0)
    assert await _check(state, slot) == "damped"

    sessions.start_session(264_999, sid="sid-2", idle_secs=3_600.0)
    assert await _check(state, slot) == "damped"

    sessions.start_session(265_000, sid="sid-2", idle_secs=3_600.0)
    assert await _check(state, slot) == "trimmed"
    assert len(sessions.discards) == 2


@pytest.mark.asyncio
async def test_damping_ends_with_the_session_the_trim_started(tmp_path):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    assert await _check(state, slot) == "trimmed"
    sessions.start_session(150_000, sid="sid-2")
    assert await _check(state, slot) == "below_marks"
    # A reset or a recycle replaced that session: nothing a trim started is left.
    sessions.start_session(215_000, sid="sid-3", idle_secs=3_600.0)

    assert await _check(state, slot) == "trimmed"


# ── the holds ───────────────────────────────────────────────────────────────


def _unknown(sessions, state, slot) -> None:
    sessions.provider = _Provider(412_000, unknown=True)


def _zero(sessions, state, slot) -> None:
    sessions.provider = _Provider(0)


def _no_window(sessions, state, slot) -> None:
    sessions.provider = _Provider(412_000, reports_window=False)


def _no_session(sessions, state, slot) -> None:
    # Nothing live and nothing mapped: the claim starts fresh, with the plain replay.
    sessions.provider, sessions.sid = None, ""


def _not_kas(sessions, state, slot) -> None:
    sessions.provider.harness_managed_compaction_backend = None


def _not_conductor(sessions, state, slot) -> None:
    slot.agent = "kirocrew"


def _reset_queued(sessions, state, slot) -> None:
    slot._pending_discard_conversation_key = KEY


def _question_pending(sessions, state, slot) -> None:
    slot._question_pending = {"q-1": object()}


def _approval_pending(sessions, state, slot) -> None:
    slot._approval_futures = {"req-1": MagicMock(done=MagicMock(return_value=False))}


def _subagents_attached(sessions, state, slot) -> None:
    state.subagents = MagicMock(running_agents_for=MagicMock(return_value=["child-1"]))


@pytest.mark.parametrize(
    ("arrange", "hold"),
    [
        (_unknown, "unknown_reading"),
        (_zero, "unknown_reading"),
        (_no_window, "unknown_reading"),
        (_no_session, "no_session"),
        (_not_kas, "out_of_scope"),
        (_not_conductor, "out_of_scope"),
        (_reset_queued, "reset_queued"),
        (_question_pending, "interaction_pending"),
        (_approval_pending, "interaction_pending"),
        (_subagents_attached, "subagents_attached"),
    ],
    ids=lambda value: getattr(value, "__name__", value),
)
@pytest.mark.asyncio
async def test_a_hold_leaves_the_session_in_place(tmp_path, arrange, hold):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    arrange(sessions, state, slot)

    assert await _check(state, slot) == hold

    assert sessions.discards == []
    assert _notices(slot) == []
    assert chat_runner._take_context_cap_seed(KEY) is False


@pytest.mark.asyncio
async def test_a_slash_command_is_never_trimmed(tmp_path):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot, is_slash=True) == "slash_command"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_refused_teardown_changes_nothing(tmp_path):
    """Another turn holds the session: the discard refuses under its lock."""
    sessions = _Sessions(_Provider(412_000))
    sessions.busy = True
    state, slot = _conductor(tmp_path, sessions)

    assert await _check(state, slot) == "busy"

    assert sessions.discards == [(KEY, True, True)]
    assert sessions.provider is not None
    assert _notices(slot) == []
    assert chat_runner._take_context_cap_seed(KEY) is False


@pytest.mark.parametrize("cfg", [_cfg(on=False), None], ids=["off", "unreadable"])
@pytest.mark.asyncio
async def test_the_off_switch_leaves_every_session_alone(tmp_path, cfg):
    sessions = _Sessions(_Provider(900_000), idle_secs=3_600.0)
    state, slot = _conductor(tmp_path, sessions)

    result = await chat_runner._cap_conductor_context(state, slot, KEY, cfg, is_slash=False)

    assert result == "cap_off"
    assert sessions.discards == [] and _notices(slot) == []


def test_the_cap_is_on_by_default_and_config_json_turns_it_off():
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader_builders import _build_session_config

    assert getattr(KiroCrewConfig().session, "context_cap", None) is True
    assert _build_session_config({}).context_cap is True
    assert _build_session_config({"context_cap": False}).context_cap is False


def test_the_worker_cap_is_off_by_default_and_config_json_turns_it_on():
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader_builders import _build_session_config

    assert getattr(KiroCrewConfig().session, "worker_context_cap", None) is False
    assert _build_session_config({}).worker_context_cap is False
    assert _build_session_config({"worker_context_cap": True}).worker_context_cap is True
    baseline = Path(__file__).resolve().parents[1] / "config-baseline.json"
    entries = {e["path"]: e for e in json.loads(baseline.read_text(encoding="utf-8"))["entries"]}
    assert entries["session.worker_context_cap"]["defaultValue"] is False


def test_the_setting_is_published_with_its_default():
    """The settings registry the dashboard renders lists the key, on by default."""
    baseline = Path(__file__).resolve().parents[1] / "config-baseline.json"
    entries = {e["path"]: e for e in json.loads(baseline.read_text(encoding="utf-8"))["entries"]}

    assert entries["session"]["defaultValue"].get("context_cap") is True
    assert entries.get("session.context_cap", {}).get("defaultValue") is True
    assert entries["session.context_cap"]["type"] == "boolean"


# ── the seed ────────────────────────────────────────────────────────────────


def _transcript(state, rows: int = 700, size: int = 1_000) -> None:
    for i in range(rows):
        role = "user" if i % 2 == 0 else "assistant"
        state.conversation_log.append(KEY, role, f"{i:04d} " + "x" * size)


async def _replay(state, slot, provider: _Provider | None = None) -> str:
    return await chat_runner._session_replay_history(
        state,
        SimpleNamespace(conversation_log=state.conversation_log),
        slot,
        provider or _Provider(150_000),
        KEY,
        _context_is_new=True,
        _provider_has_history=False,
        _current_replay_message=None,
    )


@pytest.fixture
def snapshot_reads(monkeypatch) -> list[str]:
    from kiro_crew import session_ledger

    reads: list[str] = []

    def _render(key: str) -> str:
        reads.append(key)
        return SNAPSHOT

    monkeypatch.setattr(session_ledger, "render_snapshot", _render)
    return reads


@pytest.mark.asyncio
async def test_the_trimmed_cold_start_replays_the_note_the_snapshot_and_a_fallback_tail(
    tmp_path, snapshot_reads
):
    """With no measured trim yet, the tail is 90K tokens at the fallback 1.6 chars each."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state)
    assert await _check(state, slot) == "trimmed"

    seed = await _replay(state, slot)

    head = chat_runner.CONTEXT_CAP_TRIM_NOTE + "\n\n" + SNAPSHOT + "\n\n"
    assert seed.startswith(head)
    assert snapshot_reads == ["member-kirocrew-conductor"]
    tail = seed[len(head) :]
    assert 140_000 < len(tail) <= 144_000
    assert tail.endswith("0699 " + "x" * 1_000)
    assert "search_chat_history" in chat_runner.CONTEXT_CAP_TRIM_NOTE


def _tokens(text: str) -> int:
    """A stand-in tokenizer: a CJK char is a token, three other chars are one."""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cjk + (len(text) - cjk) // 3


#: A conductor turn as R11 measured them: Chinese and English with a table, ~1.75
#: chars per token under ``_tokens``.
_MIXED_ROW = ("等待检查结果" * 60) + ("| PR | lane | state |\n|---|---|---|\n" * 18)[:640]
#: What a trimmed session holds before its tail: KAS's start, the note and the message.
_SEED_BASE = 57_000


async def _landing(state, slot) -> int:
    """The first reading of the session a trim seeded: its base plus the seed's tokens."""
    return _SEED_BASE + _tokens(await _replay(state, slot))


@pytest.mark.asyncio
async def test_a_mixed_chinese_transcript_trims_to_within_10_percent_of_low(
    tmp_path, snapshot_reads
):
    """Each trim of a ~1.75 chars-per-token chat lands near 150K, not near 210K."""
    low = chat_runner.CONTEXT_CAP_LOW_TOKENS
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    for i in range(700):
        state.conversation_log.append(KEY, "user" if i % 2 == 0 else "assistant", _MIXED_ROW)
    assert await _check(state, slot) == "trimmed"
    first = await _landing(state, slot)
    # The next turn start reads the seeded session and measures the chat's ratio.
    sessions.start_session(first, sid="sid-2")
    assert await _check(state, slot) == "below_marks"
    sessions.start_session(first + 120_000, sid="sid-2", idle_secs=3_600.0)
    assert await _check(state, slot) == "trimmed"
    second = await _landing(state, slot)

    assert abs(first - low) <= low // 10
    assert abs(second - low) <= low // 10


@pytest.mark.asyncio
async def test_a_measured_tail_is_never_longer_than_270k_chars(tmp_path, snapshot_reads):
    """A reading that implies more than 3 chars per token is held to 3."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state)
    assert await _check(state, slot) == "trimmed"
    await _replay(state, slot)
    sessions.start_session(61_000, sid="sid-2")
    assert await _check(state, slot) == "below_marks"
    sessions.start_session(412_000, sid="sid-2")
    assert await _check(state, slot) == "trimmed"

    head = chat_runner.CONTEXT_CAP_TRIM_NOTE + "\n\n" + SNAPSHOT + "\n\n"
    assert 260_000 < len((await _replay(state, slot))[len(head) :]) <= 270_000


@pytest.mark.asyncio
async def test_a_seed_never_delivered_measures_nothing(tmp_path, snapshot_reads):
    """A reading of a session that does not hold the seed keeps the fallback tail."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state)
    assert await _check(state, slot) == "trimmed"
    await _replay(state, slot)
    sessions.start_session(61_000, sid="sid-2")
    sessions.history_owed = True
    await _check(state, slot)

    assert KEY not in chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN
    assert chat_runner._context_cap_tail_chars(KEY) == 144_000


@pytest.mark.asyncio
async def test_a_reading_at_or_under_the_base_measures_nothing(tmp_path, snapshot_reads):
    """A first reading no larger than the 60K base leaves the fallback, not the 3.0 top."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state)
    assert await _check(state, slot) == "trimmed"
    await _replay(state, slot)
    sessions.start_session(chat_runner.CONTEXT_CAP_SEED_BASE_TOKENS, sid="sid-2")
    assert await _check(state, slot) == "below_marks"

    assert KEY not in chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN
    assert chat_runner._context_cap_tail_chars(KEY) == 144_000


@pytest.mark.asyncio
async def test_every_other_cold_start_keeps_the_80k_replay(tmp_path, snapshot_reads):
    sessions = _Sessions(_Provider(150_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state)

    replay = await _replay(state, slot)

    assert not replay.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    assert 70_000 < len(replay) <= 80_000
    assert snapshot_reads == []


def test_the_replay_budget_is_the_one_asked_for(tmp_path):
    state = _state(tmp_path)
    _transcript(state)

    default = build_session_replay(state.conversation_log, KEY)
    trimmed = build_session_replay(state.conversation_log, KEY, budget_chars=270_000)

    assert len(default) <= 80_000 < len(trimmed) <= 270_000


@pytest.mark.asyncio
async def test_a_stored_trim_notice_row_is_not_replayed(tmp_path, snapshot_reads):
    """A transcript can still hold a notice row; the seed keeps the note and skips it."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=4, size=10)
    assert await _check(state, slot) == "trimmed"
    state.conversation_log.append(
        KEY,
        "assistant",
        "♻️ Context reached 412K tokens, so the session was restarted on a shorter context.",
        extra_meta={"kind": "compaction", "notice": NOTICE},
    )
    state.conversation_log.append(KEY, "user", "after the trim")

    seed = await _replay(state, slot)

    assert seed.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    assert "after the trim" in seed
    assert "Context reached" not in seed
    later = build_session_replay(state.conversation_log, KEY)
    assert later is not None and "after the trim" in later
    assert "Context reached" not in later


@pytest.mark.asyncio
async def test_the_seed_outlives_a_first_turn_that_did_not_deliver_it(tmp_path, snapshot_reads):
    """A cold start that fails before the provider keeps its prompt is rebuilt from the seed."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=4, size=10)
    assert await _check(state, slot) == "trimmed"
    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    # The first turn died before the provider kept its history; the session is live.
    sessions.start_session(0, sid="sid-2")
    sessions.history_owed = True
    await _check(state, slot)
    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    # Delivered: the next turn start spends the seed, and a later cold start is ordinary.
    sessions.history_owed = False
    await _check(state, slot)

    assert not (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)


@pytest.mark.asyncio
async def test_the_seed_outlives_a_session_that_died_before_delivering_it(tmp_path, snapshot_reads):
    """KAS died before keeping the seeded prompt, and the recovery reset removed it."""
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=4, size=10)
    assert await _check(state, slot) == "trimmed"
    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    # The recovery turn starts with no session: nothing shows a provider kept the seed.
    sessions.provider = None
    assert await _check(state, slot) == "no_session"

    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)


class _Debt:
    """The session manager's FRESH first-turn history debt, tracked for real."""

    def __init__(self) -> None:
        self.owed = False

    def first_turn_history_owed_pending(self, _key: str) -> bool:
        return self.owed

    def mark_first_turn_history_owed(self, _key: str) -> bool:
        self.owed = True
        return True

    def consume_first_turn_history_owed(self, _key: str) -> bool:
        owed, self.owed = self.owed, False
        return owed

    def provider_switch_replay_pending(self, _key: str) -> bool:
        return False

    def consume_replay_suppression(self, _key: str) -> bool:
        return False


async def _seeded_first_turn(tmp_path, monkeypatch, events) -> tuple[Any, str]:
    """One whole ``_run_chat`` first turn on a cold start a trim began; returns its prompt."""
    from recovery_l1_chat_runner_helpers import _l1_state, _RecordingSlot

    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.providers.base import LLMEvent

    state, client = _l1_state(tmp_path)
    client.last_infra_error = None
    debt = _Debt()
    for name in (
        "first_turn_history_owed_pending",
        "mark_first_turn_history_owed",
        "consume_first_turn_history_owed",
        "provider_switch_replay_pending",
        "consume_replay_suppression",
    ):
        setattr(state.sessions, name, getattr(debt, name))
    monkeypatch.setattr("kiro_crew.context.build_session_replay", lambda *a, **k: "User: earlier")

    def _stream(*_a, **_kw):
        async def _gen():
            for kind, payload in events:
                if kind == "raise":
                    raise payload
                yield LLMEvent(kind=kind, **payload)

        return _gen()

    client.stream = MagicMock(side_effect=_stream)
    slot = _RecordingSlot("chat-cap-seed")
    key = effective_session_key(slot)
    chat_runner._remember_context_cap_trim(key)
    with patch("kiro_crew.dashboard.chat.sel") as mock_sel:
        mock_sel.return_value = MagicMock()
        await _run_chat(state, slot, "hello")
        if slot.task:
            # flake-ok: awaits the turn task _run_chat itself started, on a scripted client that never blocks
            await slot.task
    built = state.context_builder.build_message.call_args_list[0]
    return chat_runner._CONTEXT_CAP_TRIMS[key], built.kwargs["compressed_history"]


@pytest.mark.asyncio
async def test_a_landed_first_turn_spends_the_seed_it_carried(
    tmp_path, monkeypatch, snapshot_reads
):
    trim, prompt = await _seeded_first_turn(
        tmp_path,
        monkeypatch,
        [
            (EVENT_TEXT_CHUNK, {"text": "done"}),
            (EVENT_COMPLETE, {"stop_reason": STOP_REASON_END_TURN}),
        ],
    )

    assert prompt.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    assert prompt.endswith("User: earlier")
    assert trim.seed_pending is False


@pytest.mark.asyncio
async def test_a_first_turn_that_fails_before_output_keeps_the_seed(
    tmp_path, monkeypatch, snapshot_reads
):
    from kiro_crew.acp.client import AcpError

    trim, prompt = await _seeded_first_turn(
        tmp_path, monkeypatch, [("raise", AcpError("the backend refused the prompt"))]
    )

    assert prompt.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    assert trim.seeded is True and trim.seed_pending is True


@pytest.mark.asyncio
async def test_a_reset_that_forgets_drops_the_seed(tmp_path, snapshot_reads):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=4, size=10)
    assert await _check(state, slot) == "trimmed"
    sessions.suppressed = True
    assert await _replay(state, slot) == ""

    assert not (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)


# ── the call site ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_dashboard_turn_checks_the_cap_before_it_claims_its_session(monkeypatch):
    seen: list[tuple[str, bool, bool, int]] = []
    agents: list[str | None] = []

    async def _record(state, slot, session_key, cfg, *, is_slash, kiro_agent=None):
        seen.append(
            (session_key, is_slash, cfg is not None, state.sessions.get_or_create.call_count)
        )
        agents.append(kiro_agent)
        return "out_of_scope"

    monkeypatch.setattr(chat_runner, "_cap_conductor_context", _record, raising=False)

    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )

    assert seen == [("dashboard:chat-1", False, True, 0)]
    # The agent the claim then asks for, which names a Bot's chat with no session live.
    assert agents == [record.allocations[0].kwargs["agent"]]
    assert record.stop_reason == STOP_REASON_END_TURN


# ── the worker cap (session.worker_context_cap) ────────────────────────────

WORKER = "kirocrew-worker"


def _worker(tmp_path, sessions: _Sessions) -> tuple[Any, Any]:
    state, slot = _conductor(tmp_path, sessions)
    slot.agent = WORKER
    return state, slot


@pytest.mark.parametrize(
    ("tokens", "idle", "result"),
    [
        (300_001, 300.0, "trimmed"),
        (900_000, 0.0, "below_marks"),
        (300_001, 299.9, "below_marks"),
        (300_000, 3_600.0, "below_marks"),
        (250_000, 3_600.0, "below_marks"),
    ],
    ids=["cold-over", "warm-over", "just-warm", "cold-at-line", "cold-under"],
)
@pytest.mark.asyncio
async def test_a_worker_trims_only_on_a_cold_cache_over_300k(
    tmp_path, monkeypatch, tokens, idle, result
):
    sessions = _Sessions(_Provider(tokens), idle_secs=idle)
    state, slot = _worker(tmp_path, sessions)
    # The gap is pinned, so a slow runner cannot push 299.9 s past the cache life.
    # The clock itself is covered by test_the_clock_is_the_previous_turns_release_not_its_acquire.
    monkeypatch.setattr(  # flake-ok: pins the idle-gap reading; nothing waits on it
        chat_runner, "_context_cap_idle_secs", lambda _state, _key: idle
    )

    assert await _check(state, slot, cfg=_cfg(worker=True)) == result

    assert len(sessions.discards) == (1 if result == "trimmed" else 0)


@pytest.mark.asyncio
async def test_the_worker_cap_is_its_own_switch(tmp_path):
    """The conductor's switch does not reach workers, and the worker's not conductors."""
    sessions = _Sessions(_Provider(900_000))
    state, slot = _worker(tmp_path, sessions)
    assert await _check(state, slot, cfg=_cfg(on=True, worker=False)) == "cap_off"

    state, slot = _conductor(tmp_path, sessions)
    assert await _check(state, slot, cfg=_cfg(on=False, worker=True)) == "cap_off"
    assert sessions.discards == []


# ── the tool pointers (D2) ──────────────────────────────────────────────────


def _tool_row(state, call_id: str, label: str, command: str, output: str) -> None:
    state.conversation_log.append(
        KEY,
        "tool",
        "\U0001f527 " + label,
        extra_meta={
            "tool_call_id": call_id,
            "input": json.dumps({"command": command}),
            "output": output,
            "done": True,
        },
    )


@pytest.mark.asyncio
async def test_the_seed_names_no_tool_call_from_before_a_clear(tmp_path, monkeypatch):
    """A call the person cleared away is not listed again in a seed's pointers."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.chat_turn.context_cap import _context_cap_seed_head

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda key: "")
    state = _state(tmp_path)
    _tool_row(state, "toolu_old", "Read the secret plan", "cat plan.txt", "x" * 9)
    state.conversation_log.append(KEY, "user", "/clear")
    _tool_row(state, "toolu_new", "Run the tests", "pytest test/x.py", "3 passed")

    head = await _context_cap_seed_head(KEY, state.conversation_log)

    assert "toolu_new" in head
    assert "toolu_old" not in head and "plan.txt" not in head


@pytest.mark.asyncio
async def test_the_trimmed_seed_lists_each_stored_tool_result(tmp_path, snapshot_reads):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=4, size=10)
    _tool_row(state, "toolu_aaa", "Run the tests", "pytest test/x.py", "3 passed")
    _tool_row(state, "toolu_bbb", "Check PR", "gh pr checks 1 | head", "y" * 1_234)
    assert await _check(state, slot) == "trimmed"

    seed = await _replay(state, slot)

    head, _, tail = seed.partition("User: 0000")
    assert head.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE + "\n\n" + SNAPSHOT + "\n\n")
    assert f"session_key: {KEY}" in head
    assert "toolu_aaa | Run the tests | pytest test/x.py | 8 chars" in head
    # A "|" in the args cannot break the line's columns.
    assert "toolu_bbb | Check PR | gh pr checks 1 / head | 1,234 chars" in head
    assert head.index("toolu_aaa") < head.index("toolu_bbb")
    assert "yyyy" not in seed


@pytest.mark.asyncio
async def test_the_pointer_list_keeps_the_newest_100(tmp_path, snapshot_reads):
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    _transcript(state, rows=2, size=10)
    for i in range(105):
        _tool_row(state, f"toolu_{i:03d}", "Read", f"cat f{i}", "z")
    assert await _check(state, slot) == "trimmed"

    seed = await _replay(state, slot)

    assert "toolu_004 |" not in seed and "toolu_005 |" in seed and "toolu_104 |" in seed
    assert "(5 older results not listed.)" in seed


def test_the_trim_note_names_the_tools_that_really_return_tool_output():
    """D3: get_chat_session(tool_call_id) for output, a fresh read for a file."""
    note = chat_runner.CONTEXT_CAP_TRIM_NOTE
    assert "tool_call_id" in note and "get_chat_session" in note
    assert "re-read a file" in note
    assert "search_chat_history searches it and get_chat_session reads it" not in note


# ── a Bot's own chat and a Bot's worker ─────────────────────────────────────
# Owner ruling: the docs/decisions/ entry on a Bot's chat getting the conductor context cap.

BOT = "writer"
MATE_CONDUCTOR = "kirocrew-mate-conductor"
MATE_WORKER = "kirocrew-mate-worker"


def _bot(tmp_path, sessions: _Sessions, *, runs: str = MATE_CONDUCTOR) -> tuple[Any, Any]:
    """A Bot's own chat: the slot names the Bot, the live session the agent it runs."""
    state, slot = _conductor(tmp_path, sessions)
    slot.agent, slot.mode = BOT, "member"
    if sessions.provider is not None:
        sessions.provider._agent = runs
    return state, slot


@pytest.mark.parametrize(
    ("tokens", "idle", "result"),
    [
        (412_000, 300.0, "trimmed"),
        (200_001, 3_600.0, "trimmed"),
        (900_000, 0.0, "below_marks"),
        (412_000, 299.9, "below_marks"),
        (200_000, 3_600.0, "below_marks"),
    ],
    ids=["cold-over", "cold-just-over", "warm-over", "just-warm", "cold-at-line"],
)
@pytest.mark.asyncio
async def test_a_bots_chat_has_the_conductors_line_and_cold_only_rule(
    tmp_path, monkeypatch, tokens, idle, result
):
    sessions = _Sessions(_Provider(tokens), idle_secs=idle)
    state, slot = _bot(tmp_path, sessions)
    monkeypatch.setattr(  # flake-ok: pins the idle-gap reading; nothing waits on it
        chat_runner, "_context_cap_idle_secs", lambda _state, _key: idle
    )

    assert await _check(state, slot) == result

    assert sessions.discards == ([(KEY, True, True)] if result == "trimmed" else [])
    assert chat_runner._take_context_cap_seed(KEY) is (result == "trimmed")


@pytest.mark.asyncio
async def test_a_bots_chat_follows_the_conductors_switch_not_the_workers(tmp_path):
    sessions = _Sessions(_Provider(412_000), idle_secs=3_600.0)
    state, slot = _bot(tmp_path, sessions)
    assert await _check(state, slot, cfg=_cfg(on=False, worker=True)) == "cap_off"
    assert sessions.discards == []
    assert await _check(state, slot, cfg=_cfg(on=True, worker=False)) == "trimmed"


@pytest.mark.asyncio
async def test_a_bot_on_another_template_keeps_its_session(tmp_path):
    """Only a Bot chat whose live session runs the Bot conductor is in scope."""
    sessions = _Sessions(_Provider(900_000), idle_secs=3_600.0)
    state, slot = _bot(tmp_path, sessions, runs="kirocrew")
    assert await _check(state, slot) == "out_of_scope"
    assert sessions.discards == []


@pytest.mark.parametrize(
    ("worker_on", "tokens", "result"),
    [
        (True, 300_001, "trimmed"),
        (True, 250_000, "below_marks"),
        (False, 900_000, "cap_off"),
    ],
    ids=["on-over", "on-under", "off"],
)
@pytest.mark.asyncio
async def test_a_bots_worker_follows_the_worker_setting(tmp_path, worker_on, tokens, result):
    sessions = _Sessions(_Provider(tokens), idle_secs=3_600.0)
    state, slot = _conductor(tmp_path, sessions)
    slot.agent = MATE_WORKER

    assert await _check(state, slot, cfg=_cfg(on=True, worker=worker_on)) == result

    assert len(sessions.discards) == (1 if result == "trimmed" else 0)


@pytest.mark.asyncio
async def test_a_trimmed_bot_keeps_its_identity_soul_and_rules(
    tmp_path, env, snapshot_reads  # noqa: F811
):
    """The trim ends only the KAS conversation: the new session's first message is a
    Bot cold start, so the member section (Soul, rules) is read again from disk, and
    the trim's seed rides behind it as the history."""
    from kiro_crew.members import write_member_soul

    write_member_soul(env.member, member=BOT, text="WRITER_SOUL warm and brief", enabled=True)
    sessions = _Sessions(_Provider(412_000), idle_secs=3_600.0)
    state, slot = _bot(tmp_path, sessions)
    _transcript(state, rows=40)

    assert await _check(state, slot) == "trimmed"
    seed = await _replay(state, slot)
    assert seed.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)

    message, _ = env.builder.build_message(
        "hello",
        True,
        session_key=KEY,
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
        compressed_history=seed,
    )
    assert "WRITER_SOUL warm and brief" in message
    assert "Do not publish drafts." in message
    assert "[Context trimmed:" in message


# ── a chat with no live session: it expired, or a restart lost it ──────────


@pytest.fixture
def cap_clock(manual_clock, monkeypatch):
    """The runner's wall and monotonic clocks, frozen: every idle gap a check reads is exact."""
    manual_clock.install(monkeypatch, chat_runner)
    return manual_clock


def _stored(state, slot, tokens: int | None, clock: Any, *, ago: float | None = 3_600.0) -> None:
    """The reading the chat's last turn stored (``context_snapshots.json``), *ago* s back.

    ``tokens=None`` stores none. ``ago=None`` stores one with no time, as a reading
    recorded before readings carried it.
    """
    with state._context_snapshots_lock:
        state._context_snapshots_loaded = True
        state._context_snapshots.pop(slot.key, None)
        if tokens is None:
            return
        snapshot: dict[str, Any] = {
            "pct": tokens * 100 / 1_000_000,
            "model": "",
            "window_tokens": 1_000_000,
            "used_tokens": tokens,
        }
        if ago is not None:
            snapshot["at"] = clock.time() - ago
        state._context_snapshots[slot.key] = snapshot


def _expired_bot(tmp_path, tokens: int | None, clock: Any, *, ago: float | None = 3_600.0):
    """A Bot's chat whose session is gone, its KAS session still mapped."""
    sessions = _Sessions(None)
    state, slot = _bot(tmp_path, sessions)
    _stored(state, slot, tokens, clock, ago=ago)
    return sessions, state, slot


@pytest.mark.parametrize(
    ("tokens", "ago", "arrange", "result"),
    [
        (375_000, 3_600.0, None, "trimmed"),
        (160_000, 3_600.0, None, "below_marks"),
        (200_000, 3_600.0, None, "below_marks"),
        (375_000, 360.0, None, "trimmed"),
        (375_000, 60.0, None, "below_marks"),
        (None, 3_600.0, None, "unknown_reading"),
        (375_000, None, None, "below_marks"),
        (375_000, 3_600.0, "nothing_mapped", "no_session"),
        (375_000, 3_600.0, "kiro_cli_session", "out_of_scope"),
        (375_000, 3_600.0, "pct_only", "unknown_reading"),
    ],
    ids=[
        "expired-over",
        "expired-under",
        "expired-at-line",
        "restart-cache-cold",
        "restart-cache-warm",
        "no-stored-reading",
        "reading-without-time",
        "nothing-mapped",
        "not-kas",
        "reading-without-window",
    ],
)
@pytest.mark.asyncio
async def test_a_bot_with_no_live_session_is_decided_from_its_stored_reading(
    tmp_path, cap_clock, tokens, ago, arrange, result
):
    """The claim would reload the mapped session; the cap reads what it last stored."""
    sessions, state, slot = _expired_bot(tmp_path, tokens, cap_clock, ago=ago)
    if arrange == "nothing_mapped":
        sessions.sid = ""
    elif arrange == "kiro_cli_session":
        sessions.backend = "acp"
    elif arrange == "pct_only":
        # A frame with no token counts (a reset frame) stores the percentage alone.
        state._context_snapshots[slot.key].pop("window_tokens")

    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == result

    trimmed = result == "trimmed"
    assert sessions.discards == ([(KEY, True, True)] if trimmed else [])
    assert chat_runner._take_context_cap_seed(KEY) is trimmed


@pytest.mark.parametrize("kiro_agent", ["kirocrew", None], ids=["another-template", "unresolved"])
@pytest.mark.asyncio
async def test_a_bot_on_another_template_with_no_live_session_keeps_its_session(
    tmp_path, cap_clock, kiro_agent
):
    """With nothing live, the agent the turn resolved names the Bot's chat, or does not."""
    sessions, state, slot = _expired_bot(tmp_path, 900_000, cap_clock)

    assert await _check(state, slot, kiro_agent=kiro_agent) == "out_of_scope"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_goal_conductor_with_no_live_session_is_decided_the_same_way(tmp_path, cap_clock):
    sessions = _Sessions(None)
    state, slot = _conductor(tmp_path, sessions)
    _stored(state, slot, 375_000, cap_clock)

    assert await _check(state, slot, kiro_agent=CONDUCTOR) == "trimmed"
    assert sessions.discards == [(KEY, True, True)]


def _resolved(chat: str, tmp_path, tokens, clock, ago) -> tuple[_Sessions, Any, Any, str]:
    """An expired *chat* (``bot`` or ``goal conductor``) and the agent its turn resolves."""
    if chat == "bot":
        return *_expired_bot(tmp_path, tokens, clock, ago=ago), MATE_CONDUCTOR
    sessions = _Sessions(None)
    state, slot = _conductor(tmp_path, sessions)
    _stored(state, slot, tokens, clock, ago=ago)
    return sessions, state, slot, CONDUCTOR


@pytest.fixture
def left_to_the_turn(monkeypatch):
    """What a start ahead of the turn (the resume prefetch) is told about a chat."""
    from kiro_crew.config import live

    async def _ask(state, slot, agent: str, *, cfg: Any = None) -> bool:
        monkeypatch.setattr(live, "snapshot", lambda: _cfg() if cfg is None else cfg)
        return await chat_runner._context_cap_owns_start(
            state, slot, KEY, agent, kept_secs=chat_runner._RESUME_PREFETCH_TTL_SECS
        )

    return _ask


@pytest.mark.parametrize(
    ("tokens", "ago", "left"),
    [
        (375_000, 3_600.0, True),
        # Warm now, and cold before the session that start brings up has waited its time.
        (375_000, 60.0, True),
        (200_001, 0.0, True),
        (200_000, 3_600.0, False),
        (160_000, 3_600.0, False),
        (None, 3_600.0, False),
        (375_000, None, False),
    ],
    ids=["cold", "warm", "just-over", "at-line", "under", "no-reading", "reading-without-time"],
)
@pytest.mark.parametrize("chat", ["bot", "goal conductor"])
@pytest.mark.asyncio
async def test_a_start_ahead_of_the_turn_leaves_it_every_chat_it_may_trim(
    tmp_path, cap_clock, left_to_the_turn, chat, tokens, ago, left
):
    """A session loaded before the turn has no reading and a new idle clock, so the turn
    could not trim it. The answer is the turn's own, for the last message it could serve."""
    sessions, state, slot, agent = _resolved(chat, tmp_path, tokens, cap_clock, ago)

    assert await left_to_the_turn(state, slot, agent) is left

    cap_clock.advance(chat_runner._RESUME_PREFETCH_TTL_SECS)
    assert (await _check(state, slot, kiro_agent=agent) == "trimmed") is left


@pytest.mark.asyncio
async def test_a_chat_no_cap_trims_is_started_ahead_of_its_turn(
    tmp_path, cap_clock, left_to_the_turn
):
    sessions, state, slot = _expired_bot(tmp_path, 900_000, cap_clock)

    assert await left_to_the_turn(state, slot, MATE_CONDUCTOR)
    assert not await left_to_the_turn(state, slot, MATE_CONDUCTOR, cfg=_cfg(on=False))
    # A Bot on another template, a plain chat, and a worker: its cap is off by default.
    assert not await left_to_the_turn(state, slot, "kirocrew")
    slot.agent = "kirocrew-worker"
    assert not await left_to_the_turn(state, slot, "kirocrew-worker")
    assert await left_to_the_turn(state, slot, "kirocrew-worker", cfg=_cfg(worker=True))
    # A conversation kept by another harness compacts itself.
    sessions.backend = "acp"
    assert not await left_to_the_turn(state, slot, MATE_CONDUCTOR)
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_an_expired_bots_trim_starts_a_seeded_session(tmp_path, cap_clock, snapshot_reads):
    """The trim drops the mapped sid, so the claim starts a session and replays the seed."""
    sessions, state, slot = _expired_bot(tmp_path, 375_000, cap_clock)
    _transcript(state, rows=40)

    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "trimmed"

    assert sessions.sid == ""
    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)


@pytest.mark.asyncio
async def test_a_trim_waits_for_a_start_that_is_loading_the_saved_conversation(tmp_path, cap_clock):
    """A resume prefetch would register the old conversation again after the discard."""
    sessions, state, slot = _expired_bot(tmp_path, 375_000, cap_clock)
    sessions.restoring = True

    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "busy"

    assert sessions.sid == "sid-1"
    assert chat_runner._take_context_cap_seed(KEY) is False


@pytest.mark.asyncio
async def test_the_reading_a_turn_stored_decides_once_its_session_is_gone(
    tmp_path, cap_clock, monkeypatch
):
    """Through the real writer: the turn end's reading and its time are what the cap reads."""
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.dashboard.state_parts.dashboard_services import _persistence_for

    sessions = _Sessions(None)
    state = _state(tmp_path)
    state.sessions = sessions
    slot = state.get_or_create_slot("chat-cap-bot")
    slot.agent, slot.mode = BOT, "member"
    with state._context_snapshots_lock:
        state._context_snapshots_loaded = True
    monkeypatch.setattr(_persistence_for(state), "_wall_time_provider", cap_clock.time)
    DashboardState.broadcast_context_usage(
        state,
        slot.key,
        {"slot": slot.key, "pct": 37.5, "used_tokens": 375_000, "window_tokens": 1_000_000},
    )
    # The cache is warm a moment after the turn ended.
    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "below_marks"
    # An hour later, the session has expired.
    cap_clock.advance(3_600.0)

    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "trimmed"


@pytest.mark.asyncio
async def test_a_stored_reading_from_before_a_trim_is_damped(tmp_path, cap_clock, snapshot_reads):
    """The seeded session's first turn stored no reading, and that session is gone too."""
    sessions, state, slot = _expired_bot(tmp_path, 375_000, cap_clock)
    _transcript(state, rows=4, size=10)
    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "trimmed"
    assert (await _replay(state, slot)).startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    chat_runner._spend_context_cap_seed(KEY)
    # The claim mapped the seeded session; it ended before any reading was stored.
    sessions.sid = "sid-2"

    assert await _check(state, slot, kiro_agent=MATE_CONDUCTOR) == "damped"
    assert len(sessions.discards) == 1


@pytest.mark.asyncio
async def test_discarding_an_expired_conversation_clears_its_sid_and_keeps_replay(tmp_path):
    """The real teardown the trim calls, with no session live: the claim cannot reload it."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    manager = SessionManager(KiroCrewConfig())
    manager.seed_conversation(KEY, "sid-expired", provider="kas")
    assert manager.get_provider(KEY) is None

    assert manager.resumable_sid(KEY) == "sid-expired"

    assert await manager.discard_conversation(KEY, replay=True, skip_if_busy=True) is True

    assert not manager.resumable_sid(KEY)
    assert manager.consume_replay_suppression(KEY) is False


# ── every decision logs one line ───────────────────────────────────────────


def _cap_lines(caplog, slot_key: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == chat_runner.logger.name
        and r.getMessage().startswith(f"Context cap: slot {slot_key}:")
    ]


def _raise(*_a, **_kw):
    raise RuntimeError("session map unreadable")


@pytest.mark.parametrize(
    ("arrange", "result", "detail"),
    [
        ("unreadable_config", "cap_off", ": cap_off"),
        ("off", "cap_off", ": cap_off (agent kirocrew-conductor)"),
        ("not_a_conductor", "out_of_scope", ": out_of_scope (agent kirocrew)"),
        ("slash", "slash_command", ": slash_command (agent kirocrew-conductor)"),
        ("nothing_mapped", "no_session", ": no_session (agent kirocrew-conductor)"),
        ("no_stored_reading", "unknown_reading", "stored reading unknown, idle unknown"),
        ("expired_under", "below_marks", "stored reading 160K, idle 3600 s)"),
        ("live_warm", "below_marks", "live reading 412K, idle 0 s)"),
        ("reset_queued", "reset_queued", "live reading 412K, idle 3600 s, rule B"),
        ("busy", "busy", "live reading 412K, idle 3600 s, rule B"),
        ("live_cold", "trimmed", "live reading 412K, idle 3600 s, rule B"),
        ("expired_over", "trimmed", "stored reading 375K, idle 3600 s, rule B"),
        ("raises", "error", ": error (the check failed; the turn keeps its session)"),
    ],
)
@pytest.mark.asyncio
async def test_every_decision_logs_one_line(tmp_path, caplog, cap_clock, arrange, result, detail):
    """Early returns included: one line naming the decision and, once read, its inputs."""
    import logging

    live = arrange in ("live_warm", "reset_queued", "busy", "live_cold")
    idle = 0.0 if arrange == "live_warm" else 3_600.0
    sessions = _Sessions(_Provider(412_000) if live else None)
    sessions._sessions[KEY].last_used = cap_clock.monotonic() - idle
    state, slot = _conductor(tmp_path, sessions)
    slot.key = f"cap-decision-log-{arrange}"
    stored = {"no_stored_reading": None, "expired_under": 160_000}.get(arrange, 375_000)
    _stored(state, slot, stored, cap_clock)
    cfg: Any = _cfg()
    if arrange == "unreadable_config":
        cfg = None
    elif arrange == "off":
        cfg = _cfg(on=False)
    elif arrange == "not_a_conductor":
        slot.agent = "kirocrew"
    elif arrange == "nothing_mapped":
        sessions.sid = ""
    elif arrange == "reset_queued":
        slot._pending_discard_conversation_key = KEY
    elif arrange == "busy":
        sessions.busy = True
    elif arrange == "raises":
        sessions.get_provider = _raise
    caplog.set_level(logging.INFO)

    got = await chat_runner._cap_conductor_context(
        state, slot, KEY, cfg, is_slash=arrange == "slash"
    )

    assert got == result
    lines = _cap_lines(caplog, slot.key)
    assert len(lines) == 1, lines
    assert lines[0].startswith(f"Context cap: slot {slot.key}:")
    assert detail in lines[0]


def _as_bot(monkeypatch) -> None:
    """The conductor slot reads as a Bot's thread: only a Bot's keeps a job's session."""
    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(dash_bt, "is_bot_slot", lambda _slot: True)


@pytest.mark.parametrize("held", ["wake_queued", "job_running"])
@pytest.mark.asyncio
async def test_a_session_holding_a_job_or_its_wake_is_not_trimmed(tmp_path, monkeypatch, held):
    from kiro_crew.agent_sdk import background_tasks as bt

    _as_bot(monkeypatch)
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    if held == "wake_queued":
        # A job's wake waits in the session, unread: the trim would throw it away.
        sessions.provider.agent_turn_pending = lambda: True
    else:
        # A running job ends with its session.
        monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
        bt.STORE.upsert("sid-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)

    assert await _check(state, slot) == "jobs_held"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_conductor_that_is_no_bot_keeps_mains_cap_while_a_job_runs(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_tasks as dash_bt

    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    monkeypatch.setattr(dash_bt, "is_bot_slot", lambda _slot: False)  # a worker's conductor
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    bt.STORE.upsert("sid-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)

    assert await _check(state, slot) == "trimmed"


@pytest.mark.asyncio
async def test_a_wake_that_queues_while_the_trim_waits_keeps_the_session(tmp_path, monkeypatch):
    _as_bot(monkeypatch)
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    reads = iter([False, True])
    # Nothing is held at the check; the job's wake queues before the teardown's lock.
    sessions.provider.agent_turn_pending = lambda: next(reads, True)

    assert await _check(state, slot) == "busy"
    assert sessions.provider is not None


@pytest.mark.asyncio
async def test_a_session_whose_job_just_ended_waits_for_its_wake(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import background_tasks as bt

    _as_bot(monkeypatch)
    sessions = _Sessions(_Provider(412_000))
    state, slot = _conductor(tmp_path, sessions)
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    bt.STORE.upsert("sid-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
    # The job ended; its wake turn has not reached the session yet.
    bt.STORE.upsert("sid-1", bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)

    assert await _check(state, slot) == "jobs_held"
    assert sessions.discards == []
    # A wake that never comes holds the session for the grace only.
    bt.STORE._records["sid-1"].ended_awaiting_wake -= bt.WAKE_GRACE_SECS + 1
    assert await _check(state, slot) == "trimmed"

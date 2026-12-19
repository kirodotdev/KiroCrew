"""A trim's record follows only the session the trim seeded (``dashboard/chat_turn/context_cap.py``).

``_CONTEXT_CAP_TRIMS`` is "the trim that started the session now on that key": the
damping guard counts from that session's first reading, and the chat's chars per
token is measured off it. When the seeded session is replaced before any turn start
reads it (the conductor's round-close ``reset_conversation``, a model or project
switch, a recycle), the next cold start builds an ordinary replay into a new session.
That session never held the seed, so it must neither be damped (``A session that
replaced it since is not damped``) nor measured.

Driven through the real ``_cap_conductor_context`` and ``_session_replay_history`` on
a real transcript, against a session manager that answers like one live KAS session.
Counts: the tail budget in chars and the check's verdict. No clock is waited on.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import context_cap

KEY = "dashboard:member-kirocrew-conductor"
FALLBACK_TAIL_CHARS = int(
    chat_runner.CONTEXT_CAP_TAIL_TOKENS * chat_runner.CONTEXT_CAP_FALLBACK_CHARS_PER_TOKEN
)


@pytest.fixture(autouse=True)
def _forget_trims():
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN.clear()
    yield
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN.clear()


@pytest.fixture
def _no_ledger(monkeypatch):
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "render_snapshot", lambda _key: "")


class _Provider:
    harness_managed_compaction_backend: Any = "kas"

    def __init__(self, tokens: int) -> None:
        self.pct = tokens * 100 / 1_000_000

    def context_usage_pct(self) -> float:
        return self.pct

    def context_usage_unknown(self) -> bool:
        return False

    def context_window_tokens(self) -> int:
        return 1_000_000


class _Sessions:
    """One live KAS session on KEY, as the cap and the replay read it."""

    def __init__(self, tokens: int) -> None:
        self.provider: _Provider | None = None
        self.sid = ""
        self.suppressed = False
        self._sessions: dict[str, Any] = {}
        self.start_session(tokens, sid="sid-1")

    def start_session(self, tokens: int, *, sid: str, idle_secs: float = 3_600.0) -> None:
        self.provider, self.sid = _Provider(tokens), sid
        self._sessions[KEY] = SimpleNamespace(last_used=context_cap.time.monotonic() - idle_secs)

    def end_session(self) -> None:
        """A reset, a model switch or a recycle popped the session."""
        self.provider, self.sid = None, ""
        self._sessions.pop(KEY, None)

    def get_provider(self, key: str):
        return self.provider if key == KEY else None

    def mapped_sid(self, key: str) -> str:
        return self.sid

    def resumable_sid(self, key: str) -> str | None:
        return self.sid or None

    def conversation_provider(self, key: str) -> str:
        return "kas"

    def first_turn_history_owed_pending(self, key: str) -> bool:
        return False

    def rotation_replay_owed(self, key: str) -> int:
        return 0

    def restoring_start_in_flight(self, key: str) -> bool:
        return False

    def consume_replay_suppression(self, key: str) -> bool:
        suppressed, self.suppressed = self.suppressed, False
        return suppressed

    def consume_first_turn_history_owed(self, key: str) -> bool:
        return False

    async def discard_conversation(self, key: str, **_kw) -> bool:
        self.end_session()
        return True


def _conductor(tmp_path, sessions: _Sessions):
    state, slot = _state(tmp_path), _slot("member-kirocrew-conductor")
    state.sessions = sessions
    slot.agent = "kirocrew-conductor"
    for i in range(700):
        state.conversation_log.append(
            KEY, "user" if i % 2 == 0 else "assistant", f"{i:04d} " + "x" * 1_000
        )
    return state, slot


async def _check(state, slot) -> str:
    cfg = SimpleNamespace(session=SimpleNamespace(context_cap=True, worker_context_cap=False))
    return await chat_runner._cap_conductor_context(state, slot, KEY, cfg, is_slash=False)


async def _cold_start(state, slot) -> str:
    return await chat_runner._session_replay_history(
        state,
        SimpleNamespace(conversation_log=state.conversation_log),
        slot,
        _Provider(0),
        KEY,
        _context_is_new=True,
        _provider_has_history=False,
        _current_replay_message=None,
    )


async def _trim_then_replace(state, slot, sessions, *, forget: bool) -> None:
    """Trim, deliver the seed, then lose the seeded session before any turn start reads it."""
    assert await _check(state, slot) == "trimmed"
    seed = await _cold_start(state, slot)
    assert seed.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    # The seeded first turn landed: _turn_settle_debts spends the seed.
    chat_runner._spend_context_cap_seed(KEY)
    # It called reset_conversation at its round close (or the person switched the
    # model): the session is popped, and the next turn start finds none.
    sessions.end_session()
    sessions.suppressed = forget
    assert await _check(state, slot) == "no_session"
    replay = await _cold_start(state, slot)
    assert not replay.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)


@pytest.mark.parametrize("forget", [False, True], ids=["reset-keeps-replay", "reset-forgets"])
@pytest.mark.usefixtures("_no_ledger")
@pytest.mark.asyncio
async def test_a_session_that_never_held_the_seed_measures_no_ratio(tmp_path, forget):
    sessions = _Sessions(412_000)
    state, slot = _conductor(tmp_path, sessions)
    await _trim_then_replace(state, slot, sessions, forget=forget)
    # The replacement's first reading: KAS's base plus its own first turn, no seed.
    sessions.start_session(100_000, sid="sid-3", idle_secs=0.0)
    assert await _check(state, slot) == "below_marks"

    # Measured off sid-3, 144,000 seed chars over 40K tokens reads 3.6 chars per
    # token (held to 3.0): the next trim would replay 270,000 chars and land over
    # the 200K line instead of near 150K.
    assert KEY not in chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN
    assert chat_runner._context_cap_tail_chars(KEY) == FALLBACK_TAIL_CHARS


@pytest.mark.parametrize("forget", [False, True], ids=["reset-keeps-replay", "reset-forgets"])
@pytest.mark.usefixtures("_no_ledger")
@pytest.mark.asyncio
async def test_a_session_that_replaced_the_trimmed_one_is_not_damped(tmp_path, forget):
    sessions = _Sessions(412_000)
    state, slot = _conductor(tmp_path, sessions)
    await _trim_then_replace(state, slot, sessions, forget=forget)
    sessions.start_session(190_000, sid="sid-3", idle_secs=0.0)
    assert await _check(state, slot) == "below_marks"
    # A cache life later, the replacement is over the line.
    sessions.start_session(230_000, sid="sid-3", idle_secs=3_600.0)

    assert await _check(state, slot) == "trimmed"

"""A Stop recorded while a channel turn builds its prompt ends the turn unprompted.

Between ``prepare`` and the prompt, the shared pipeline awaits the identity
publish, the cancelled-turn restore, the temporary-conversation check and the
prompt build (``ctx_builder.build_message`` in the embed pool, which can wait up
to ``TURN_BUILD_ADMISSION_TIMEOUT_SECS`` for a busy memory pool). A Stop in that
window finds no provider turn to cancel, so only the Stop count records it.

The pipeline compares that count once more right before the driver runs, so a
Stop in the window ends the turn the way a Stop during ``prepare`` does: no
prompt, a cancelled DONE, ``Verdict.ABANDONED`` and nothing recorded. This holds
for every audience, including a turn built without the operator's context (a
group, a shared channel, a guest), which has no script hooks to read the count.

Counts prompts sent, records written and the DONE events the renderer got; no
clock is read.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeSessions,
    Recorder,
    RecordingCtxBuilder,
    RecordingRenderer,
    ScriptedProvider,
    answer,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import CONV, KEY, _answer, _asker, _turns

from kiro_crew.acp.types import STOP_REASON_CANCELLED
from kiro_crew.messaging import dispatch as dispatch_module
from kiro_crew.messaging.dispatch import (
    DISCORD_DRIFT,
    TOOLLESS_TURN_AGENT,
    Audience,
    ChannelTurn,
    MonitorWake,
    Verdict,
    drive_turn,
)
from kiro_crew.monitoring.models import MonitorDispatchResult

_DRIFTS = [
    pytest.param(frozenset(), id="default"),
    pytest.param(DISCORD_DRIFT, id="discord-drift"),
]
_AUDIENCES = [
    pytest.param(Audience.SHARED, id="group"),
    pytest.param(Audience.OWNER, id="owner-dm"),
]


class _StoppedDuringBuild(RecordingCtxBuilder):
    """A context builder during whose build the person's Stop is recorded."""

    def __init__(self, sessions: FakeSessions) -> None:
        super().__init__(ledger=sessions.ledger)
        self._sessions = sessions

    def build_message(self, message: str, is_new: bool, session_key: str, **kw: Any) -> Any:
        # What ``SessionManager.note_stop`` does for a key whose session is held:
        # bump the Stop count. No provider turn exists yet to cancel.
        self._sessions.stop_gen += 1
        return super().build_message(message, is_new, session_key, **kw)


@pytest.mark.parametrize("drift", _DRIFTS)
@pytest.mark.parametrize("audience", _AUDIENCES)
def test_a_stop_during_the_build_sends_no_prompt(drift, audience) -> None:
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider)
    recorder = Recorder()
    renderer = RecordingRenderer()

    outcome = _answer(
        _turns(sessions, ctx=_StoppedDuringBuild(sessions), recorder=recorder, drift=drift),
        asker=_asker(audience=audience),
        renderer=renderer,
    )

    assert provider.prompts == [], "the stopped message was sent to the model"
    assert "must not run" not in "".join(renderer.shown)
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]
    assert outcome.verdict is Verdict.ABANDONED
    # Nothing ran, so nothing is filed as an answered exchange or a success.
    assert recorder.records == []
    assert sessions.count("record_success") == 0
    assert sessions.count("release") == 1


@pytest.mark.parametrize("minimal_context", [True, False], ids=["group", "direct"])
def test_an_exchange_only_channel_sends_and_persists_nothing(minimal_context: bool) -> None:
    """Every exchange-only channel reaches the pipeline through ``drive_turn``."""
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider)
    renderer = RecordingRenderer()
    persisted: list[Any] = []
    turn = ChannelTurn(
        channel_type="weixin",
        conversation_id=CONV,
        session_key=KEY,
        agent="agentA",
        user_text="hi",
        renderer=renderer,
        approval_mode="auto",
        owner="",
        minimal_context=minimal_context,
        persist=lambda u, r, n: persisted.append((u, r, n)),
    )

    asyncio.run(drive_turn(turn, sessions=sessions, ctx_builder=_StoppedDuringBuild(sessions)))

    assert provider.prompts == []
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]
    assert persisted == [] and sessions.count("record_success") == 0
    assert sessions.count("release") == 1


def test_a_guest_turn_stopped_during_the_build_sends_no_prompt(monkeypatch) -> None:
    """A guest DM runs tool-less and without script hooks, like a group."""
    monkeypatch.setattr(dispatch_module, "_toolless_spec_before_spawn", lambda _key: True)
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider)
    recorder = Recorder()
    renderer = RecordingRenderer()
    key = f"weixin:{TOOLLESS_TURN_AGENT}:direct:x"

    outcome = _answer(
        _turns(sessions, ctx=_StoppedDuringBuild(sessions), recorder=recorder),
        asker=_asker(key, audience=Audience.GUEST),
        renderer=renderer,
    )

    assert provider.prompts == []
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]
    assert outcome.verdict is Verdict.ABANDONED and recorder.records == []


class _WakeHook:
    """A monitor completion hook that authorizes every wake."""

    accepted = False

    async def authorize(self) -> bool:
        return True

    def mark_accepted(self) -> None:
        self.accepted = True

    async def complete(self, disposition: Any, usage: Any) -> None:
        pass


def test_a_monitor_wake_is_left_to_its_own_gate() -> None:
    """An abandoned wake retires its monitor, so the build check does not end one.

    A group's wake has no script hooks, so it runs and its monitor keeps going.
    """
    provider = ScriptedProvider(answer("the wake's reply"))
    sessions = FakeSessions(provider)

    outcome = _answer(
        _turns(sessions, ctx=_StoppedDuringBuild(sessions), drift=DISCORD_DRIFT),
        asker=_asker(route=None, audience=Audience.SHARED),
        monitor=MonitorWake(_WakeHook(), lambda: True),  # type: ignore[arg-type]
    )

    assert outcome.monitor is MonitorDispatchResult.DISPATCHED
    assert provider.prompts == ["hi"]


def test_a_stopped_first_turn_hands_the_new_session_back() -> None:
    """The claim took a new session's first turn; a Stop before the prompt gives it back."""
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider, is_new=True, resumed=True)
    rearmed: list[tuple[str, Any, bool, int]] = []
    sessions.rearm_first_turn = lambda key, prov, *, resumed: rearmed.append(  # type: ignore[attr-defined]
        (key, prov, resumed, sessions.held)
    )

    outcome = _answer(_turns(sessions, ctx=_StoppedDuringBuild(sessions)))

    assert outcome.verdict is Verdict.ABANDONED and provider.prompts == []
    assert [(k, p, r) for k, p, r, _ in rearmed] == [(KEY, provider, True)]
    assert rearmed[0][3] > 0, "handed back while the turn still held the session"


def test_a_fresh_start_handed_back_is_not_also_owed_as_a_re_injection() -> None:
    """The next claim reads the session as new again, so the flag stays down."""
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider, is_new=True, resumed=False)
    rearmed: list[bool] = []
    sessions.rearm_first_turn = lambda _key, _prov, *, resumed: rearmed.append(  # type: ignore[attr-defined]
        resumed
    )

    outcome = _answer(_turns(sessions, ctx=_StoppedDuringBuild(sessions)))

    assert outcome.verdict is Verdict.ABANDONED and provider.prompts == []
    assert rearmed == [False]
    assert sessions.count("mark_reinjection") == 0


def test_a_stopped_turn_keeps_the_earlier_stopped_turn_owed() -> None:
    """The restore took the turn an earlier Stop cut off; nothing reached the model."""
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider)
    session = SimpleNamespace(prev_turn_cancelled=True)
    sessions._sessions = {KEY: session}  # type: ignore[attr-defined]

    outcome = _answer(_turns(sessions, ctx=_StoppedDuringBuild(sessions)))

    assert outcome.verdict is Verdict.ABANDONED and provider.prompts == []
    assert session.prev_turn_cancelled is True


@pytest.mark.parametrize("audience", _AUDIENCES)
def test_without_a_stop_the_turn_still_runs(audience) -> None:
    """The control: the new check reads the same count and lets an unstopped turn through."""
    provider = ScriptedProvider(answer("the reply"))
    sessions = FakeSessions(provider)
    recorder = Recorder()

    outcome = _answer(_turns(sessions, recorder=recorder), asker=_asker(audience=audience))

    assert outcome.verdict is Verdict.ANSWERED and provider.prompts == ["hi"]
    assert [r.reply_text for r in recorder.records] == ["the reply"]

"""A Stop recorded while a channel turn builds its prompt ends the turn unprompted.

Between its claim and the prompt, the shared pipeline awaits the prompt build
(``ctx_builder.build_message`` in the embed pool, which can wait up to
``TURN_BUILD_ADMISSION_TIMEOUT_SECS`` for a busy memory pool), the identity
publish, the origin bind and the cancelled-turn restore. A Stop in that window
finds no provider turn to cancel (``provider.cancel`` answers ``no_turn``, the
person reads "Nothing was running"), and only the Stop count records it.

The pipeline compares that count once more right before the driver runs, so a
Stop in the window ends the turn the way a Stop during ``prepare`` does: no
prompt, a cancelled DONE, ``Verdict.ABANDONED`` and nothing recorded. This
holds for every audience, including a turn built without the operator's
context (a group space, a shared channel, any ``minimal_context`` turn), which
has no script hooks to read the count.

Counts prompts sent, records written and the DONE events the renderer got;
no clock is read.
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
from slack_transport_dispatch_helpers import _MSG_TS, RecordingSlackClient
from slack_transport_dispatch_helpers import ScriptedProvider as SlackScriptedProvider
from slack_transport_dispatch_helpers import _CapturingCtxBuilder, _CapturingSessions, make_event

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
)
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
from kiro_crew.slack import transport_dispatch as slack_transport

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


class _StoppableSlackSessions(_CapturingSessions):
    """Slack's sessions stand-in with a Stop count, a new-session claim and a release log."""

    stop_gen = 0

    def __init__(self, provider: Any, *, is_new: bool = False) -> None:
        super().__init__(provider)
        self.is_new = is_new
        self.calls: list[Any] = []

    async def get_or_create(self, session_key, agent=None, channel_id=None, start_priority=None):
        client, _new, _resumed = await super().get_or_create(
            session_key, agent=agent, channel_id=channel_id, start_priority=start_priority
        )
        return client, self.is_new, self.is_new

    def stop_generation(self, key: str) -> int:
        return self.stop_gen

    def rearm_first_turn(self, key: str, provider: Any, *, resumed: bool) -> None:
        self.calls.append(("rearm_first_turn", key, provider, resumed))

    def release(self, session_key: str) -> None:
        self.calls.append(("release", session_key))


class _SlackStoppedDuringBuild(_CapturingCtxBuilder):
    """Slack's context builder during whose build the person's Stop is recorded."""

    def __init__(self, sessions: _StoppableSlackSessions) -> None:
        super().__init__()
        self._sessions = sessions

    def build_message(self, text, is_new, session_key, **kw):
        self._sessions.stop_gen += 1
        return super().build_message(text, is_new, session_key, **kw)


async def _run_slack_turn_stopped_during_the_build(
    monkeypatch, *, is_new: bool
) -> tuple[_StoppableSlackSessions, Any, RecordingSlackClient]:
    """One Slack transport turn from a sender without script hooks, stopped mid-build."""

    async def _no_override(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(slack_transport, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(slack_transport, "_hydrate_thread_overrides", _no_override)
    monkeypatch.setattr(slack_transport, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(slack_transport, "_thread_agents", {})
    monkeypatch.setattr(slack_transport, "runs_script_hooks", lambda *_a: False)
    slack = RecordingSlackClient()
    provider = SlackScriptedProvider(
        [
            make_event(EVENT_TEXT_CHUNK, text="must not run"),
            make_event(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    sessions = _StoppableSlackSessions(provider, is_new=is_new)

    await slack_transport.handle_message_transport(
        slack=slack,
        sessions=sessions,
        channel="C1",
        text="hi",
        thread_ts=None,
        msg_ts=_MSG_TS,
        user_id="U_OWNER",
        context_builder=_SlackStoppedDuringBuild(sessions),
        conversation_log=None,
    )
    return sessions, provider, slack


@pytest.mark.asyncio
async def test_a_slack_transport_turn_stopped_during_the_build_sends_no_prompt(
    monkeypatch,
) -> None:
    """A Slack transport sender without script hooks is stopped the same way."""
    sessions, provider, slack = await _run_slack_turn_stopped_during_the_build(
        monkeypatch, is_new=False
    )

    assert sessions.stop_gen == 1, "the prompt build ran and recorded the Stop"
    assert provider.stream_calls == 0, "the stopped message was sent to the model"
    posted = " ".join(str(kw.get("text") or "") for (_m, kw) in slack.transcript)
    assert "must not run" not in posted
    assert slack_transport._TRANSPORT_ERROR_TEXT not in posted, "ended on the stop, not an error"
    assert not [c for c in sessions.calls if c[0] == "rearm_first_turn"]


@pytest.mark.asyncio
async def test_a_stopped_slack_first_turn_hands_the_new_session_back(monkeypatch) -> None:
    """The claim took a new session's first turn; the Slack Stop exit gives it back, then releases."""
    sessions, provider, _slack = await _run_slack_turn_stopped_during_the_build(
        monkeypatch, is_new=True
    )

    assert provider.stream_calls == 0
    names = [c[0] for c in sessions.calls]
    assert names.count("rearm_first_turn") == 1
    rearm = names.index("rearm_first_turn")
    assert sessions.calls[rearm][2:] == (provider, True)
    assert "release" in names[rearm + 1 :], "handed back while the turn still held the session"

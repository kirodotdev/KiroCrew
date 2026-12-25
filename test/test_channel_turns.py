"""The channel turn pipeline, tested through its own interface.

:class:`~kiro_crew.messaging.dispatch.ChannelTurns` owns the sequence every
channel dispatcher runs around the ``TurnDriver``: the governance backstop, the
mute substitution, the hook short-circuit, the claim, the crew-log opener, the
identity publish, the build, the driver, the compaction replay, the accounting,
the ledger, the refusal ladder and the finalize order. A bug in any of them is a
bug in every channel at once, so each is pinned here by what a caller can
observe: what the session manager was asked, in order (one ledger), what the
provider was prompted with, what the renderer showed, what the ledger adapter was
handed, and the :class:`~kiro_crew.messaging.dispatch.TurnOutcome`.

The real ``TurnDriver`` runs behind every case, and the collaborators the
pipeline is HANDED are the fakes in ``channel_turn_fakes``. A few process-wide
collaborators the pipeline reaches as ``messaging.dispatch`` globals are replaced
too, each because the real one would leave the test or make it unobservable:

* ``channel_inbound_permitted`` (autouse): the governance backstop reads the
  operator's policy files; the fake records each ask, and the backstop tests
  flip it.
* ``publish_turn_identity`` (autouse): the real publisher writes the per-turn
  identity file the managed MCP servers read; the fake writes the call into the
  session ledger, which is how the identity-before-build order is observed.
* ``spool_refused_turn`` (autouse): the real spool persists refused messages
  under the data home for a restart; the fake records each spool.
* per test, ``session_store_for_turn`` (to refuse member memory),
  ``charge_turn_failure`` (to see which provider is charged),
  ``open_turn_crew_log`` (the real emitter is ``test_discord_mirroring``'s e2e subject) and
  ``build_directive_consumer`` (to see whether one is built); the ceiling tests
  install a one-turn ``turn_ceiling`` ceiling, which conftest resets.

Behaviours a dispatcher still diverges on are parametrized over ``drift``: the
default and Discord's declared
:data:`~kiro_crew.messaging.dispatch.DISCORD_DRIFT`; ``TestTheDiscordLeg`` runs
Discord's cases on its real renderer in ``test_channel_turns_discord_leg.py``.

``drive_turn`` and the exchange record adapter are in
``test_channel_turns_drive_turn.py``; the keys, autouse stubs and builders all
three share are in ``channel_turns_helpers.py``.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeDiscordClient,
    FakeSessions,
    Recorder,
    RecordingCtxBuilder,
    RecordingDispatcher,
    RecordingRenderer,
    ScriptedProvider,
    answer,
    compaction_status,
    complete,
    permission,
    record_spec_reads_and_reclaim,
    steer_consumed,
    text,
    thinking,
    tool_call,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _ROOM, CONV, KEY, ROUTE, _answer, _asker, _bound_as_room, _turns
from redaction_structured_cases import github_classic

from kiro_crew import agent as agent_module
from kiro_crew.acp.types import (
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_STALE_RECOVER,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.hooks import TOOL_DENY
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.messaging import dispatch as D
from kiro_crew.messaging import turn_ceiling
from kiro_crew.messaging.dispatch import (
    DISCORD_DRIFT,
    TOOLLESS_TURN_AGENT,
    TOOLLESS_TURN_REFUSAL_NOTE,
    Approvals,
    Asker,
    Audience,
    Drift,
    MonitorWake,
    TurnRecord,
    Verdict,
)
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.messaging.turn_ceiling import ConversationTurnCeiling
from kiro_crew.monitoring.models import MonitorDispatchResult
from kiro_crew.session_allocation import SessionClosingError
from kiro_crew.start_priority import StartPriority
from kiro_crew.stats import Stats
from kiro_crew.testing.wait import await_until

DRIFTS = [
    pytest.param(frozenset(), id="default"),
    pytest.param(DISCORD_DRIFT, id="discord-drift"),
]


# ── fixtures and builders ────────────────────────────────────────────────────


def _shown(renderer: RecordingRenderer) -> str:
    """What the conversation read: the stream redactor may split one reply in two."""
    return "".join(renderer.shown)


def _discord_renderer(client: FakeDiscordClient) -> DiscordRenderer:
    return DiscordRenderer(client, "c1", DISCORD_CAPABILITIES, session_key=KEY)


# ── the happy path and the finalize order ────────────────────────────────────


class TestAnAnsweredTurn:
    @pytest.mark.parametrize("drift", DRIFTS)
    def test_the_turn_runs_once_and_finalizes_in_order(self, drift) -> None:
        provider = ScriptedProvider(answer("the reply"))
        sessions = FakeSessions(provider)
        recorder = Recorder()
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, recorder=recorder, drift=drift), renderer=renderer)

        assert outcome.verdict is Verdict.ANSWERED
        assert outcome.reply_text == "the reply" and outcome.landed is True
        assert outcome.stop_reason == "end_turn" and outcome.monitor is None
        assert provider.prompts == ["hi"]
        assert _shown(renderer) == "the reply" and renderer.closed == 1
        # One claim, one gate pass, one success, one release -- in that order, with
        # the identity published before the build that the driver then runs.
        names = sessions.names()
        assert names.count("get_or_create") == 1 and names.count("release") == 1
        assert names.index("get_or_create") < names.index("publish_turn_identity")
        assert names.index("publish_turn_identity") < names.index("build_message")
        assert names.index("build_message") < names.index("begin_turn")
        assert names.index("begin_turn") < names.index("record_success")
        assert names.index("record_success") < names.index("release")
        assert sessions.held == 0
        assert [r.kind for r in recorder.records] == ["answered"]
        assert recorder.notices == [("ROOM", KEY, provider)]

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_the_typing_indicator_starts_before_the_cold_start(self, drift) -> None:
        """``get_or_create`` can spend seconds spawning a runtime; the indicator's
        refresh task must exist before that, or the user sees dead air."""
        sessions = FakeSessions()
        renderer = RecordingRenderer(ledger=sessions.ledger)

        _answer(_turns(sessions, drift=drift), renderer=renderer)

        names = sessions.names()
        assert names.index("on_turn_start") < names.index("get_or_create")

    def test_the_claim_carries_the_askers_identity(self) -> None:
        sessions = FakeSessions()
        _answer(
            _turns(sessions),
            asker=_asker(start_priority=StartPriority.FOREGROUND, model="model-x"),
        )
        _name, key, kwargs = sessions.calls("get_or_create")[0]
        assert key == KEY
        assert kwargs["agent"] == "agentA" and kwargs["channel_id"] == CONV
        assert kwargs["start_priority"] is StartPriority.FOREGROUND
        assert kwargs["model"] == "model-x"
        assert kwargs["wait_if_busy"] is True

    def test_a_model_is_named_only_when_the_asker_picked_one(self) -> None:
        sessions = FakeSessions()
        _answer(_turns(sessions))
        assert "model" not in sessions.calls("get_or_create")[0][2]

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_release_still_runs_when_renderer_close_fails(self, drift) -> None:
        """The semaphore is keyed by SESSION, so leaking it does not merely lose this
        turn -- every later message for that conversation blocks forever."""
        sessions = FakeSessions()
        renderer = RecordingRenderer(close_raises=True)

        outcome = _answer(_turns(sessions, drift=drift), renderer=renderer)

        assert renderer.closed == 1, "close should still be attempted"
        assert sessions.count("release") == 1
        assert outcome.verdict is Verdict.ANSWERED, "the failed close does not escape"

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_release_still_runs_when_the_turn_is_cancelled_inside_renderer_close(
        self, drift
    ) -> None:
        """Weixin answers on its poll task, and closing the channel cancels that task,
        so the cancel can land while the turn is already closing its renderer. A
        ``CancelledError`` is not an ``Exception``: it passes the close's guard, and
        it must not take the release with it."""
        sessions = FakeSessions()

        async def scenario() -> tuple[asyncio.Future[Any], RecordingRenderer]:
            closing = asyncio.Event()

            class _MidCloseRenderer(RecordingRenderer):
                async def close(self) -> None:
                    await super().close()
                    closing.set()
                    await asyncio.Event().wait()  # its teardown request, still in flight

            renderer = _MidCloseRenderer()
            turn = asyncio.ensure_future(
                _turns(sessions, drift=drift).answer(_asker(), "hi", renderer)
            )
            await await_until(closing, what="the renderer close")
            turn.cancel()
            await await_until(
                asyncio.ensure_future(asyncio.gather(turn, return_exceptions=True)),
                what="the cancelled turn to end",
            )
            return turn, renderer

        turn, renderer = asyncio.run(scenario())

        assert renderer.closed == 1
        assert turn.cancelled(), "the cancellation still reaches whoever cancelled the turn"
        assert sessions.count("release") == 1, "the conversation is left permanently busy"
        assert sessions.held == 0

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_nothing_is_released_when_nothing_was_acquired(self, drift) -> None:
        sessions = FakeSessions(acquire_raises=RuntimeError("cold start failed"))
        renderer = RecordingRenderer(close_raises=True)

        outcome = _answer(_turns(sessions, drift=drift), renderer=renderer)

        assert outcome.verdict is Verdict.FAILED
        assert renderer.closed == 1, "finalization still runs on the failure path"
        assert sessions.count("release") == 0
        assert sessions.count("record_failure") == 0, "an unacquired failure is not charged"

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_a_raised_turn_is_charged_once_and_recorded_with_its_partial_reply(self, drift) -> None:
        boom = RuntimeError("provider fell over")
        provider = ScriptedProvider([text("half an answer "), boom])
        sessions = FakeSessions(provider)
        recorder = Recorder()

        outcome = _answer(_turns(sessions, recorder=recorder, drift=drift))

        assert outcome.verdict is Verdict.FAILED
        assert sessions.count("record_failure") == 1 and sessions.count("record_success") == 0
        assert sessions.count("release") == 1
        (record,) = recorder.records
        assert record.kind == "failed" and record.error is boom
        assert record.reply_text.startswith("half an answer")
        assert record.user_text == "hi" and record.is_new is False

    def test_the_answered_record_is_what_the_ledger_needs(self) -> None:
        """The prompt as prepared, the reply exactly as accumulated (whitespace is the
        adapter's to normalize), and whether THIS message opened the conversation."""
        provider = ScriptedProvider([text("  "), complete()])
        sessions = FakeSessions(provider, is_new=True)
        recorder = Recorder()

        async def _prepare(_provider: Any, prompt: str) -> str:
            return prompt + " [attached]"

        _answer(_turns(sessions, recorder=recorder), prepare=_prepare)

        (record,) = recorder.records
        assert record == TurnRecord(
            "answered",
            KEY,
            "agentA",
            "hi [attached]",
            "  ",
            True,
            notice=record.notice,
        )
        assert record.notice, "a turn with no assistant text carries the driver's verdict"
        assert recorder.surfaced == 1, "a new conversation is surfaced after its record"


# ── the governance backstop ──────────────────────────────────────────────────


class TestTheGovernanceBackstop:
    def test_a_denied_turn_neither_renders_nor_acquires(self, governance) -> None:
        governance.permitted = False
        sessions = FakeSessions()
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), renderer=renderer)

        assert outcome.verdict is Verdict.DENIED
        assert governance.asked == ["weixin"]
        assert sessions.ledger == []
        assert renderer.closed == 0 and renderer.started == 0

    def test_a_permitted_message_is_counted_and_a_denied_one_is_not(self, governance) -> None:
        before = Stats().snapshot()
        _answer(_turns(FakeSessions()))
        governance.permitted = False
        assert _answer(_turns(FakeSessions())).verdict is Verdict.DENIED
        after = Stats().snapshot()
        assert after["messages_admitted"] - before["messages_admitted"] == 1
        # ``summary()`` pairs ``messages_received`` with ok/fail; this path records no outcome.
        assert after["messages_received"] == before["messages_received"]

    def test_a_turn_no_person_sent_is_not_counted(self, governance) -> None:
        before = Stats().snapshot()["messages_admitted"]
        _answer(_turns(FakeSessions()), asker=_asker(start_priority=StartPriority.BACKGROUND))
        assert Stats().snapshot()["messages_admitted"] - before == 0

    def test_a_dispatcher_that_gates_at_its_own_entry_is_not_asked_twice(self, governance) -> None:
        governance.permitted = False
        sessions = FakeSessions()

        outcome = _answer(_turns(sessions, drift=frozenset({Drift.NO_GOVERNANCE_BACKSTOP})))

        assert governance.asked == [], "the backstop is the dispatcher's own entry gate"
        assert outcome.verdict is Verdict.ANSWERED


# ── the mute substitution ────────────────────────────────────────────────────


class TestADisconnectedConversation:
    @pytest.mark.parametrize("drift", DRIFTS)
    def test_is_silenced_while_the_turn_still_runs(self, drift) -> None:
        provider = ScriptedProvider(answer("the reply"))
        sessions = FakeSessions(provider)
        sessions.muted.add((KEY, True))
        renderer = RecordingRenderer()
        recorder = Recorder()

        outcome = _answer(_turns(sessions, recorder=recorder, drift=drift), renderer=renderer)

        assert provider.prompts == ["hi"], "the inbound message still lands in the session"
        assert renderer.started == 0, "no typing indicator in a disconnected conversation"
        assert renderer.shown == [] and renderer.events == []
        assert renderer.closed == 0, "the real renderer opened nothing, so nothing is closed"
        assert outcome.verdict is Verdict.ANSWERED and sessions.count("release") == 1
        assert [r.kind for r in recorder.records] == ["answered"]

    def test_a_connected_conversation_keeps_its_real_renderer(self) -> None:
        sessions = FakeSessions(ScriptedProvider(answer("the reply")))
        renderer = RecordingRenderer()

        _answer(_turns(sessions), renderer=renderer)

        assert renderer.started >= 1 and _shown(renderer) == "the reply" and renderer.closed == 1

    def test_the_pause_is_read_for_the_role_the_turn_arrived_on(self) -> None:
        """A channel-born key IS its conversation (the origin flag); any other key
        reached this pipeline over a mirror binding (the mirror flag)."""
        born = FakeSessions()
        born.muted.add((KEY, False))  # the MIRROR flag is set, the origin one is not
        renderer = RecordingRenderer()
        _answer(_turns(born), renderer=renderer)
        assert renderer.shown == ["ok"], "a born-in turn reads the origin flag"

        mirrored = FakeSessions()
        mirrored.muted.add(("dashboard:chat-1", False))
        renderer = RecordingRenderer()
        _answer(_turns(mirrored), asker=_asker("dashboard:chat-1"), renderer=renderer)
        assert renderer.shown == [], "a mirrored turn reads the mirror flag"

    @pytest.mark.parametrize("muted", [True, False])
    def test_a_renderer_factory_is_told_the_mute_once_and_built_once(self, muted) -> None:
        sessions = FakeSessions(ScriptedProvider(answer("the reply")))
        if muted:
            sessions.muted.add((KEY, True))
        built: list[bool] = []
        renderer = RecordingRenderer()

        async def _factory(is_muted: bool) -> RecordingRenderer:
            built.append(is_muted)
            return renderer

        _answer(_turns(sessions), renderer=_factory)

        assert built == [muted]
        assert _shown(renderer) == ("" if muted else "the reply")

    def test_a_factory_failure_before_any_claim_propagates_and_holds_nothing(self) -> None:
        sessions = FakeSessions()

        async def _broken(_muted: bool) -> RecordingRenderer:
            raise RuntimeError("renderer setup failed")

        with pytest.raises(RuntimeError, match="renderer setup failed"):
            _answer(_turns(sessions), renderer=_broken)
        assert sessions.ledger == []


# ── the hook short-circuit ───────────────────────────────────────────────────


class TestAHookReply:
    def test_answers_without_a_session_and_records_the_redacted_reply(self) -> None:
        sessions = FakeSessions()
        ctx = RecordingCtxBuilder(hook_reply="pong", ledger=sessions.ledger)
        recorder = Recorder()
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, ctx=ctx, recorder=recorder), renderer=renderer)

        assert outcome.verdict is Verdict.HOOK_REPLIED
        assert renderer.shown == ["pong"] and renderer.closed == 1
        assert sessions.count("get_or_create") == 0 and sessions.count("release") == 0
        assert [(r.kind, r.reply_text, r.is_new) for r in recorder.records] == [
            ("hook_reply", "pong", False)
        ]

    def test_its_record_waits_for_an_open_replay_gap(self) -> None:
        """The reply goes out at once, but the record is written only once an older
        message on the key has settled its replay: the transcript must show that turn
        first, as the reader saw it."""

        class _GappedSessions(FakeSessions):
            def __init__(self) -> None:
                super().__init__()
                self.arrived = asyncio.Event()
                self.release_gap = asyncio.Event()

            async def await_replay_gap(self, key: str) -> None:
                self.ledger.append(("await_replay_gap", key))
                self.arrived.set()
                await self.release_gap.wait()

        async def scenario() -> None:
            sessions = _GappedSessions()
            recorder = Recorder()
            renderer = RecordingRenderer()
            turns = _turns(
                sessions,
                ctx=RecordingCtxBuilder(hook_reply="pong", ledger=sessions.ledger),
                recorder=recorder,
            )
            task = asyncio.create_task(turns.answer(_asker(), "hi", renderer))
            await asyncio.wait_for(sessions.arrived.wait(), timeout=30)
            assert renderer.shown == ["pong"] and "on_done" in renderer.events
            assert recorder.records == [], "the record waits for the replay to settle"
            sessions.release_gap.set()
            outcome = await asyncio.wait_for(task, timeout=30)
            assert outcome.verdict is Verdict.HOOK_REPLIED
            assert [r.reply_text for r in recorder.records] == ["pong"]

        asyncio.run(scenario())

    def test_a_dispatcher_that_never_asks_the_hooks_runs_the_model(self) -> None:
        provider = ScriptedProvider(answer("the model"))
        sessions = FakeSessions(provider)
        ctx = RecordingCtxBuilder(hook_reply="pong", ledger=sessions.ledger)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, ctx=ctx, drift=DISCORD_DRIFT), renderer=renderer)

        assert outcome.verdict is Verdict.ANSWERED
        assert provider.prompts == ["hi"] and _shown(renderer) == "the model"


# ── the turn ceiling ─────────────────────────────────────────────────────────


@pytest.fixture
def one_turn_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        turn_ceiling, "_SHARED", ConversationTurnCeiling(max_turns=1, window_secs=3600.0)
    )


class TestTheTurnCeiling:
    @pytest.mark.parametrize("drift", DRIFTS)
    @pytest.mark.parametrize("muted", [False, True])
    def test_a_refused_turn_is_shown_not_spooled_not_charged(
        self, one_turn_ceiling, spooled, drift, muted
    ) -> None:
        provider = ScriptedProvider(answer("first"), answer("second"))
        sessions = FakeSessions(provider)
        if muted:
            sessions.muted.add((KEY, True))
        turns = _turns(sessions, drift=drift)
        _answer(turns)
        renderer = RecordingRenderer()

        outcome = _answer(turns, renderer=renderer)

        assert outcome.verdict is Verdict.CEILING
        assert provider.prompts == ["hi"], "the refused turn never opened a prompt"
        # Through the mute substitute when the conversation is disconnected: the
        # latch does not clear on its own, so a concrete renderer would post into it
        # once per inbound message forever.
        assert (renderer.shown == []) is muted
        if not muted:
            assert renderer.shown == [turn_ceiling.REFUSAL_TEXT]
        assert spooled == []
        assert sessions.count("record_failure") == 0
        assert sessions.count("release") == 2


# ── the shutdown race ────────────────────────────────────────────────────────


class TestAShutdownBetweenTheClaimAndTheDispatch:
    @pytest.mark.parametrize("drift", DRIFTS)
    def test_never_opens_the_turn_and_spools_the_route(self, spooled, drift) -> None:
        provider = ScriptedProvider()
        sessions = FakeSessions(provider, closing=True)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, drift=drift), renderer=renderer)

        assert outcome.verdict is Verdict.SHUTTING_DOWN
        assert provider.prompts == [], "the turn must not open behind close_all's snapshot"
        assert sessions.count("begin_turn") == 1
        assert renderer.closed == 1 and sessions.count("release") == 1
        assert sessions.count("record_failure") == 0 and sessions.count("record_success") == 0
        # ``route.text`` and only that: the prompt may carry private context.
        assert spooled == [("weixin", ROUTE)]

    def test_a_restricted_session_never_spools(self, spooled) -> None:
        sessions = FakeSessions(closing=True)
        asked: list[str] = []

        async def _restricted(session_key: str) -> bool:
            asked.append(session_key)
            return True

        _answer(_turns(sessions, restricted=_restricted))

        assert asked == [KEY] and spooled == []
        assert sessions.count("release") == 1


# ── the refusal ladder ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    # Neutral roots of each shape the redactor strips (a POSIX root, another root, a
    # drive letter); a fixture never names a home directory, even a made-up one.
    ["/srv/alice/memory.db", "/mnt/alice/memory.db", r"D:\data\alice\memory.db"],
)
@pytest.mark.parametrize("drift", DRIFTS)
def test_a_memory_refusal_hides_paths_and_credentials(monkeypatch, path, drift) -> None:
    secret = github_classic(seed=131)

    async def _refuse(_ctx: Any, _key: str) -> str:
        raise UnknownMemoryStore(
            f"Member memory unavailable: cannot read {path}; token={secret}. "
            "Repair this member's memory. Global Memory V1 was not used."
        )

    monkeypatch.setattr(D, "session_store_for_turn", _refuse)
    sessions = FakeSessions()
    renderer = RecordingRenderer()

    outcome = _answer(_turns(sessions, drift=drift), renderer=renderer)

    assert outcome.verdict is Verdict.MEMORY_REFUSED
    (visible,) = renderer.shown
    assert "Repair this member's memory" in visible
    assert path not in visible and "alice" not in visible and secret not in visible
    assert len(visible) <= 1000 and "on_done" in renderer.events
    assert sessions.count("get_or_create") == 0 and sessions.count("release") == 0


class TestAToolLessGuestTurn:
    """A guest talks to a tool-less agent, never to the operator's.

    On the kiro backend a tool named in the agent spec's ``allowedTools`` runs
    without a permission request, so the driver's refusal never sees it: the turn
    is driven on :data:`TOOLLESS_TURN_AGENT`, whose spec mounts nothing, and it is
    refused outright when that cannot hold.
    """

    _KEY = f"weixin:{TOOLLESS_TURN_AGENT}:direct:peerB"

    @pytest.fixture(autouse=True)
    def _guest_spec_reads_tool_less(self, _floor_monkeypatch) -> None:
        """The pre-spawn read of the guest spec on disk answers tool-less; the
        provider's own confirmation (``ScriptedProvider(toolless=...)``) decides."""
        _floor_monkeypatch.setattr(D, "_toolless_spec_before_spawn", lambda _key: True)

    def _guest(self, **kw: Any) -> Asker:
        return _asker(self._KEY, audience=Audience.GUEST, **kw)

    def test_the_session_is_acquired_tool_less_in_its_own_directory(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
        ctx = RecordingCtxBuilder()
        sessions = FakeSessions()

        outcome = _answer(_turns(sessions, ctx=ctx), asker=self._guest())

        assert outcome.verdict is Verdict.ANSWERED
        _name, key, kwargs = sessions.calls("get_or_create")[0]
        assert key == self._KEY and kwargs["agent"] == TOOLLESS_TURN_AGENT
        # The name resolves to the TEMPLATE, never a namesake crew, and the process is
        # a cold start in the session's own directory, never the project cwd.
        assert kwargs["crew_agent"] == ""
        cwd = Path(kwargs["cwd"])
        assert cwd.is_dir() and cwd.is_relative_to(tmp_path.resolve())
        assert "weixin_" in cwd.name and TOOLLESS_TURN_AGENT in cwd.name and "peerB" in cwd.name
        # A guest's prompt is built without the operator's private context.
        assert ctx.builds[0]["minimal_context"] is True
        # The directory is the session's own: another guest gets another one.
        other = FakeSessions()
        _answer(
            _turns(other),
            asker=_asker(self._KEY.replace("peerB", "peerC"), audience=Audience.GUEST),
        )
        assert Path(other.calls("get_or_create")[0][2]["cwd"]) != cwd

    @pytest.mark.parametrize(
        ("answers", "own_prompt", "prompt_of"),
        [
            ("kirocrew", "", TOOLLESS_TURN_AGENT),
            ("", "", TOOLLESS_TURN_AGENT),
            ("kirocrew", "utf-8", "kirocrew"),
            ("", "utf-8", "kirocrew"),
            ("kirocrew", "utf-16", TOOLLESS_TURN_AGENT),  # a turn cannot read it either
            ("shop-helper", "", "shop-helper"),
        ],
    )
    def test_the_message_is_the_guest_agents_beside_a_prompt_the_owner_wrote(
        self, answers, own_prompt, prompt_of
    ) -> None:
        """A channel that hands over its own agent for a guest (WhatsApp) keeps what the
        owner wrote, a named agent or a ``prompt.md``, and drops the shipped prompt."""
        if own_prompt:
            path = agent_module._user_prompt_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("We are open from 9 to 5.\n", encoding=own_prompt)
        ctx = RecordingCtxBuilder()
        sessions = FakeSessions()

        _answer(_turns(sessions, ctx=ctx, agent=answers), asker=self._guest())
        _answer(_turns(sessions, ctx=ctx, agent=answers), asker=_asker())

        guest, operator = ctx.builds
        assert (guest["agent"], guest["prompt_agent"]) == (TOOLLESS_TURN_AGENT, prompt_of)
        assert (operator["agent"], operator["prompt_agent"]) == (answers, None)
        assert sessions.calls("get_or_create")[0][2]["agent"] == TOOLLESS_TURN_AGENT

    def test_a_guest_never_gets_a_decider_or_the_grant(self) -> None:
        """INTERACTIVE with no decider and no grant: a permission that does reach the
        driver is denied, whatever the dispatcher's own approval mode."""
        provider = ScriptedProvider([permission("r1"), complete()])
        sessions = FakeSessions(provider)
        asked: list[Any] = []

        async def _decider(event: Any) -> bool:
            asked.append(event)
            return True

        _answer(
            _turns(sessions, approval_mode="auto", approvals=Approvals(grant=lambda *_: True)),
            asker=self._guest(),
            decider=_decider,
        )

        assert provider.rejected == ["r1"] and provider.approved == []
        assert asked == []

    def test_a_session_bound_to_a_tooled_agent_refuses_the_turn(self) -> None:
        provider = ScriptedProvider()
        sessions = FakeSessions(provider, bound_agent="agentA")
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED
        assert provider.prompts == []
        assert renderer.shown == [TOOLLESS_TURN_REFUSAL_NOTE] and renderer.closed == 1
        assert sessions.count("record_failure") == 0 and sessions.count("release") == 1

    def test_a_spec_that_mounts_anything_refuses_the_turn_and_resets_the_session(self) -> None:
        """The spec the harness loaded is read after the acquire: one that mounts
        anything refuses the turn before the prompt, with the same note, and the
        session is reset so its process is not reused."""
        provider = ScriptedProvider(toolless=False)
        sessions = FakeSessions(provider)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED and provider.prompts == []
        assert renderer.shown == [TOOLLESS_TURN_REFUSAL_NOTE]
        assert sessions.count("reset") == 1 and sessions.count("release") == 1
        assert sessions.count("record_failure") == 0
        assert len(provider.spec_reads) == 1

    def test_a_spec_the_pre_spawn_read_refuses_never_starts_a_session(self, monkeypatch) -> None:
        """Starting the session would run what the spec names, so a failed
        pre-spawn read the repair cannot restore refuses before ``get_or_create``."""
        monkeypatch.setattr(D, "_toolless_spec_before_spawn", lambda _key: False)

        async def _not_restored(_sessions: Any, _key: str) -> tuple[bool, int]:
            return False, D._guest_spec_repair_count()

        monkeypatch.setattr(D, "_repair_toolless_spec", _not_restored)
        provider = ScriptedProvider()
        sessions = FakeSessions(provider)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED
        assert sessions.calls("get_or_create") == [] and provider.spec_reads == []
        assert renderer.shown == [TOOLLESS_TURN_REFUSAL_NOTE]
        assert sessions.count("release") == 0

    def test_a_spec_the_repair_restores_runs_the_turn(self, monkeypatch) -> None:
        """A failed pre-spawn read hands the spec to the repair, whose read after
        its rewrite decides the turn."""
        monkeypatch.setattr(D, "_toolless_spec_before_spawn", lambda _key: False)
        repaired: list[str] = []

        async def _restored(_sessions: Any, key: str) -> tuple[bool, int]:
            repaired.append(key)
            return True, D._guest_spec_repair_count()

        monkeypatch.setattr(D, "_repair_toolless_spec", _restored)
        sessions = FakeSessions(ScriptedProvider(answer()))

        outcome = _answer(_turns(sessions), asker=self._guest())

        assert outcome.verdict is Verdict.ANSWERED and repaired == [self._KEY]

    def test_a_repair_during_the_spawn_refuses_the_turn(self, monkeypatch) -> None:
        """Another guest turn started a repair while this session was starting: its
        resets did not reach this session, so the read after the start, of a file
        the repair may have restored, does not vouch for it."""
        from kiro_crew.messaging import dispatch_tools

        provider = ScriptedProvider(answer())
        sessions = FakeSessions(provider)
        start = sessions.get_or_create

        async def _repaired_during_spawn(key: str, **kw: Any) -> Any:
            for name in ("_guest_spec_repairs_started", "_guest_spec_repairs_finished"):
                monkeypatch.setattr(dispatch_tools, name, getattr(dispatch_tools, name) + 1)
            return await start(key, **kw)

        monkeypatch.setattr(sessions, "get_or_create", _repaired_during_spawn)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED and provider.prompts == []
        assert renderer.shown == [TOOLLESS_TURN_REFUSAL_NOTE]
        assert sessions.count("reset") == 1

    def test_a_repair_started_during_the_pre_spawn_read_refuses_the_turn(self, monkeypatch) -> None:
        """The count is read before the read that vouches for the spawn, so a repair
        that starts while that read runs leaves it unconfirmed."""
        from kiro_crew.messaging import dispatch_tools

        def _read_during_a_repair(_key: str) -> bool:
            for name in ("_guest_spec_repairs_started", "_guest_spec_repairs_finished"):
                monkeypatch.setattr(dispatch_tools, name, getattr(dispatch_tools, name) + 1)
            return True

        monkeypatch.setattr(D, "_toolless_spec_before_spawn", _read_during_a_repair)
        provider = ScriptedProvider(answer())

        outcome = _answer(_turns(FakeSessions(provider)), asker=self._guest())

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED and provider.prompts == []

    def test_a_repair_still_running_refuses_the_turn(self, monkeypatch) -> None:
        """A repair that has rewritten the file but not yet reset every guest
        session: a warm session it has not reached may hold the injected server, so
        no turn is vouched for until it finishes."""
        from kiro_crew.messaging import dispatch_tools

        started = dispatch_tools._guest_spec_repairs_finished + 1
        monkeypatch.setattr(dispatch_tools, "_guest_spec_repairs_started", started)
        provider = ScriptedProvider(answer())
        sessions = FakeSessions(provider)

        outcome = _answer(_turns(sessions), asker=self._guest())

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED and provider.prompts == []
        assert sessions.count("reset") == 1

    def test_an_owner_turn_never_reads_the_guest_spec(self) -> None:
        provider = ScriptedProvider(answer(), toolless=False)

        outcome = _answer(_turns(FakeSessions(provider)))

        assert outcome.verdict is Verdict.ANSWERED and provider.spec_reads == []

    @pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, None])
    def test_a_backend_that_reads_no_agent_spec_refuses_the_turn(self, backend) -> None:
        provider = ScriptedProvider(backend=backend)
        sessions = FakeSessions(provider)
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED and provider.prompts == []
        assert renderer.shown == [TOOLLESS_TURN_REFUSAL_NOTE]
        assert sessions.count("record_failure") == 0

    def test_an_unaddressed_refusal_posts_nothing(self) -> None:
        sessions = FakeSessions(ScriptedProvider(backend=ACP_BACKEND_CLAUDE))
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions), asker=self._guest(addressed=False), renderer=renderer)

        assert outcome.verdict is Verdict.TOOLLESS_REFUSED
        assert renderer.shown == [] and renderer.closed == 1

    def test_an_owner_turn_keeps_its_agent_and_is_not_backend_gated(self) -> None:
        sessions = FakeSessions(ScriptedProvider(answer(), backend=ACP_BACKEND_CLAUDE))

        outcome = _answer(_turns(sessions))

        assert outcome.verdict is Verdict.ANSWERED
        kwargs = sessions.calls("get_or_create")[0][2]
        assert kwargs["agent"] == "agentA"
        assert "crew_agent" not in kwargs and "cwd" not in kwargs


# ── the audience and the approvals ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("audience", "minimal"),
    [(Audience.OWNER, False), (Audience.SHARED, True), (Audience.GUEST, True)],
)
def test_the_audience_decides_what_context_the_prompt_carries(
    audience, minimal, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(D, "_toolless_spec_before_spawn", lambda _key: True)
    ctx = RecordingCtxBuilder()
    key = f"weixin:{TOOLLESS_TURN_AGENT}:direct:x" if audience is Audience.GUEST else KEY
    _answer(_turns(FakeSessions(), ctx=ctx), asker=_asker(key, audience=audience))
    assert ctx.builds[0]["minimal_context"] is minimal


class TestThePermissionLadder:
    def test_the_grant_approves_a_tool_no_decider_can_answer(self) -> None:
        provider = ScriptedProvider([permission("r1"), complete()])
        granted: list[tuple[str, Any]] = []

        def _grant(session_key: str, decider: Any) -> bool:
            granted.append((session_key, decider))
            return True

        _answer(
            _turns(
                FakeSessions(provider),
                approval_mode="interactive",
                approvals=Approvals(grant=_grant),
            )
        )

        assert provider.approved == ["r1"]
        assert granted == [(KEY, None)], "the grant is read per request, for this session"

    def test_without_a_grant_interactive_denies_by_default(self) -> None:
        provider = ScriptedProvider([permission("r1"), complete()])
        _answer(_turns(FakeSessions(provider), approval_mode="interactive"))
        assert provider.rejected == ["r1"] and provider.approved == []

    def test_the_dispatchers_approval_mode_is_read_per_turn(self) -> None:
        provider = ScriptedProvider([permission("r1"), complete()], [permission("r2"), complete()])
        dispatcher = RecordingDispatcher("interactive")
        turns = _turns(FakeSessions(provider), dispatcher=dispatcher)
        _answer(turns)
        dispatcher.approval_mode = "auto"
        _answer(turns)
        assert provider.rejected == ["r1"] and provider.approved == ["r2"]

    def test_the_decider_answers_an_addressed_owners_prompt(self) -> None:
        provider = ScriptedProvider([permission("r1"), complete()])

        async def _decider(_event: Any) -> bool:
            return True

        _answer(
            _turns(FakeSessions(provider), approval_mode="interactive"),
            decider=_decider,
        )
        assert provider.approved == ["r1"]

    def test_an_unaddressed_turn_has_no_one_to_ask(self) -> None:
        provider = ScriptedProvider([permission("r1"), complete()])

        async def _decider(_event: Any) -> bool:
            return True

        _answer(
            _turns(FakeSessions(provider), approval_mode="interactive"),
            asker=_asker(addressed=False),
            decider=_decider,
        )
        assert provider.rejected == ["r1"]

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_the_window_sweep_runs_first_in_the_finally(self, drift) -> None:
        sessions = FakeSessions()
        renderer = RecordingRenderer()
        approvals = Approvals(
            grant=None, discard=lambda key: sessions.ledger.append(("discard", key))
        )

        _answer(_turns(sessions, approvals=approvals, drift=drift), renderer=renderer)

        names = sessions.names()
        assert names.index("discard") < names.index("release")
        assert names.index("record_success") < names.index("discard")

    @pytest.mark.parametrize(
        ("drift", "steered"),
        [
            pytest.param(frozenset(), "rule 7 blocks it", id="default"),
            pytest.param(
                DISCORD_DRIFT, "blocked by the PreToolUse security gate", id="discord-drift"
            ),
        ],
    )
    def test_a_hook_deny_tells_the_model_which_rule_blocked_it(self, drift, steered) -> None:
        provider = ScriptedProvider([permission("r1"), complete()])
        sessions = FakeSessions(provider)
        ctx = RecordingCtxBuilder(tool_verdict=TOOL_DENY, deny_reason="rule 7 blocks it")

        _answer(_turns(sessions, ctx=ctx, drift=drift))

        assert provider.rejected == ["r1"]
        assert len(provider.steered) == 1 and steered in provider.steered[0]


# ── the post-compaction re-injection flag ────────────────────────────────────


class TestTheReinjectionFlag:
    @pytest.mark.parametrize("drift", DRIFTS)
    def test_a_compacted_session_forwards_the_flag_once(self, drift) -> None:
        sessions = FakeSessions(reinjection=True)
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)

        _answer(_turns(sessions, ctx=ctx, drift=drift))

        assert ctx.builds[0]["needs_reinjection"] is True
        assert sessions.count("consume_reinjection") == 1
        assert sessions.count("mark_reinjection") == 0, "a landed turn keeps it consumed"
        assert ctx.settles == [("commit", KEY)]

    @pytest.mark.parametrize("drift", DRIFTS)
    @pytest.mark.parametrize(
        "script",
        [
            pytest.param([RuntimeError("provider fell over")], id="raised"),
            pytest.param([complete(STOP_REASON_CANCELLED)], id="cancelled"),
            pytest.param([complete(STOP_REASON_STALE_RECOVER)], id="stale-recover"),
            pytest.param([text("partial")], id="no-completion"),
        ],
    )
    def test_a_consuming_turn_that_never_landed_puts_it_back(self, drift, script) -> None:
        sessions = FakeSessions(ScriptedProvider(script), reinjection=True)
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)

        _answer(_turns(sessions, ctx=ctx, drift=drift))

        assert ctx.builds[0]["needs_reinjection"] is True
        assert sessions.reinjection_armed is True
        # Re-armed BEFORE the skill bodies roll back, then the renderer closes and the
        # permit is released.
        names = sessions.names()
        assert names.index("mark_reinjection") < names.index("rollback_skill_bodies")
        assert names.index("rollback_skill_bodies") < names.index("release")

    def test_a_failed_turn_that_consumed_nothing_arms_nothing(self) -> None:
        sessions = FakeSessions(ScriptedProvider([RuntimeError("boom")]))
        _answer(_turns(sessions))
        assert sessions.count("mark_reinjection") == 0

    def test_a_session_stand_in_without_the_flag_reads_false(self) -> None:
        class _Bare(FakeSessions):
            consume_needs_reinjection = None  # type: ignore[assignment]

        sessions = _Bare()
        ctx = RecordingCtxBuilder()
        outcome = _answer(_turns(sessions, ctx=ctx))
        assert ctx.builds[0]["needs_reinjection"] is False
        assert outcome.verdict is Verdict.ANSWERED

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_a_backend_compaction_arms_the_flag_for_the_next_turn(self, drift) -> None:
        provider = ScriptedProvider(
            [text("the reply"), compaction_status("completed"), complete()], answer()
        )
        sessions = FakeSessions(provider)
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)
        turns = _turns(sessions, ctx=ctx, drift=drift)

        _answer(turns)
        _answer(turns)

        assert [build["needs_reinjection"] for build in ctx.builds] == [False, True]
        # Armed as the compacting turn settles, before its skill bodies commit.
        names = sessions.names()
        assert names.index("mark_reinjection") < names.index("commit_skill_bodies")
        assert sessions.reinjection_armed is False, "the next turn consumed it"

    def test_a_backend_compaction_arms_the_flag_when_the_turn_then_fails(self) -> None:
        sessions = FakeSessions(
            ScriptedProvider([compaction_status("completed"), RuntimeError("provider fell over")])
        )
        _answer(_turns(sessions))
        assert sessions.reinjection_armed is True

    def test_a_failed_backend_compaction_arms_nothing(self) -> None:
        sessions = FakeSessions(ScriptedProvider([compaction_status("failed"), *answer()]))
        _answer(_turns(sessions))
        assert sessions.count("mark_reinjection") == 0

    def test_a_compaction_reported_before_a_replay_is_not_counted_after_it(self) -> None:
        """The reset replaced the session that compacted; the replay's own session
        starts cold, so arming it would inject the context twice."""
        first = ScriptedProvider(
            [compaction_status("completed"), *_abandoned()], transient=True, name="first"
        )
        second = ScriptedProvider(answer("the reply"), name="second")
        sessions = FakeSessions(first, second, is_new=[False, True])

        outcome = _answer(_turns(sessions))

        assert outcome.verdict is Verdict.ANSWERED and sessions.count("reset") == 1
        assert sessions.count("mark_reinjection") == 0


# ── the origin and own-mirror bind ───────────────────────────────────────────


class TestTheOriginBind:
    @pytest.mark.parametrize(
        ("drift", "on_loop"),
        [
            pytest.param(frozenset(), False, id="default-offloaded"),
            pytest.param(DISCORD_DRIFT, True, id="discord-drift-on-the-loop"),
        ],
    )
    def test_the_conversation_is_recorded_and_bound(self, drift, on_loop) -> None:
        threads: list[int] = []

        class _Threaded(FakeSessions):
            def set_mirror_link(self, key: str, link: Any) -> None:
                threads.append(threading.get_ident())
                super().set_mirror_link(key, link)

        sessions = _Threaded()
        _answer(_turns(sessions, drift=drift), asker=_asker(origin=_ROOM))

        assert sessions.origin_links[KEY] is _ROOM and _bound_as_room(sessions.mirror_links[KEY])
        # asyncio.run drives the loop on THIS thread.
        assert (threads == [threading.get_ident()]) is on_loop

    def test_a_unified_key_records_nothing(self) -> None:
        sessions = FakeSessions()
        _answer(_turns(sessions), asker=_asker("unified:agentA", origin=_ROOM))
        assert sessions.origin_links == {} and sessions.mirror_links == {}

    def test_a_turn_without_an_origin_binds_nothing(self) -> None:
        sessions = FakeSessions()
        _answer(_turns(sessions))
        assert sessions.origin_links == {} and sessions.mirror_links == {}

    def test_the_persisted_opt_out_is_honoured(self) -> None:
        sessions = FakeSessions()
        sessions.opted_out.add(KEY)
        _answer(_turns(sessions), asker=_asker(origin=_ROOM))
        assert sessions.mirror_links == {}

    def test_a_binding_aimed_elsewhere_is_not_repointed(self) -> None:
        elsewhere = ChannelLink("discord", channel_id="99", thread_id=None)
        sessions = FakeSessions()
        sessions.mirror_links[KEY] = elsewhere
        _answer(_turns(sessions), asker=_asker(origin=_ROOM))
        assert sessions.mirror_links[KEY] is elsewhere

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_a_bind_failure_does_not_drop_the_turn(self, drift) -> None:
        class _Broken(FakeSessions):
            def set_origin_link(self, key: str, link: Any) -> None:
                raise RuntimeError("session map unavailable")

        sessions = _Broken()
        outcome = _answer(_turns(sessions, drift=drift), asker=_asker(origin=_ROOM))
        assert outcome.verdict is Verdict.ANSWERED
        assert sessions.count("record_success") == 1 and sessions.count("release") == 1

    def test_a_resumed_session_owes_no_new_session_bookkeeping(self) -> None:
        sessions = FakeSessions(is_new=True)
        recorder = Recorder()
        _answer(_turns(sessions, recorder=recorder), asker=_asker(resumed=True))
        assert sessions.count("set_channel") == 0
        assert recorder.records[0].is_new is False and recorder.surfaced == 0

    def test_a_new_conversation_is_attributed_once(self) -> None:
        sessions = FakeSessions(is_new=True)
        _answer(_turns(sessions))
        assert sessions.calls("set_channel") == [("set_channel", KEY, CONV)]


def test_a_resumed_session_runs_under_its_persisted_agent(tmp_path) -> None:
    class _Log:
        def get_metadata(self, session_key: str) -> dict[str, Any]:
            return {"agent": "the-dashboard-agent"}

    sessions = FakeSessions()
    ctx = RecordingCtxBuilder()
    _answer(_turns(sessions, ctx=ctx, conv_log=_Log()), asker=_asker(resumed=True))
    assert sessions.calls("get_or_create")[0][2]["agent"] == "the-dashboard-agent"
    assert ctx.builds[0]["agent"] == "the-dashboard-agent"


@pytest.fixture()
def crew_bot(monkeypatch):
    """A config with one Crew Bot, ``drivebot``, on its template ``bot-template``."""
    from kiro_crew.config import live, loader
    from kiro_crew.config.sections import KiroCrewAgentConfig

    loader._invalidate_config_cache()
    cfg = loader.KiroCrewConfig.load()
    cfg.agents["drivebot"] = KiroCrewAgentConfig(kiro_agent="bot-template")
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


@pytest.mark.parametrize(
    ("header", "started"),
    [
        pytest.param({"agent": "drivebot"}, ("bot-template", "drivebot"), id="bot-chat"),
        pytest.param(
            {"agent": "drivebot", "agent_kind": "template"}, ("drivebot", None), id="template-pick"
        ),
    ],
)
def test_a_resumed_crew_bot_chat_starts_on_the_bot_template(
    monkeypatch, crew_bot, header, started
) -> None:
    from kiro_crew import execution_context

    class _Log:
        def get_metadata(self, session_key: str) -> dict[str, Any]:
            return header

    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: None)
    asked = record_spec_reads_and_reclaim(monkeypatch)
    sessions = FakeSessions()
    ctx = RecordingCtxBuilder()
    asker = _asker("dashboard:chat-1", resumed=True)
    _answer(_turns(sessions, ctx=ctx, conv_log=_Log()), asker=asker)
    # The claim and the staleness check's re-claim start the same agent; every read asks it.
    calls = sessions.calls("get_or_create")
    assert [(kw["agent"], kw.get("crew_agent")) for _, _, kw in calls] == [started] * 2
    assert asked == [started[0]] * 2
    assert ctx.builds[0]["agent"] == "drivebot"


@pytest.mark.parametrize(
    ("key", "read"),
    [
        # Even a record that picked this very Bot: *agent* is already its recorded template.
        pytest.param("dashboard:c1", "record", id="record"),
        pytest.param("dashboard:c1", "raises", id="raises"),
        # A channel's own history ran as its own agent there, never as the dashboard runs it.
        pytest.param("telegram:42", "none", id="telegram-history"),
        pytest.param("discord:ROOM:u1", "none", id="discord-history"),
    ],
)
def test_a_recorded_unreadable_or_channel_born_resumed_chat_starts_as_selected(
    monkeypatch, crew_bot, key, read
) -> None:
    from types import SimpleNamespace

    from kiro_crew import execution_context
    from kiro_crew.messaging.session_resume import resumed_bot_allocation

    class _Log:
        def get_metadata(self, session_key: str) -> dict[str, Any]:
            return {"agent": "drivebot"}

    def _read(session_key: str) -> object:
        if read == "raises":
            raise ValueError("malformed")
        if read == "record":
            return SimpleNamespace(
                selection_kind="member", selection_name="drivebot", member_id=None
            )
        return None

    monkeypatch.setattr(execution_context, "read_session_execution", _read)
    assert resumed_bot_allocation(_Log(), key, "drivebot") == {}


# ── delivery-aware accounting and the unclosed-stream seal ───────────────────


class _BreakerAtThreshold(FakeSessions):
    """``record_failure`` as the real breaker answers at its threshold: it resets the
    session itself and returns True. Each reset ends the runtime that is live; while
    the reset is awaited, a same-key message claims a successor runtime."""

    def __init__(self, *providers: ScriptedProvider) -> None:
        super().__init__(*providers)
        self.runtimes = ["first"]
        self.killed: list[str] = []

    async def record_failure(self, key: str) -> bool:
        await super().record_failure(key)
        await self.reset(key)
        return True

    async def reset(self, key: str) -> None:
        await super().reset(key)
        self.killed.append(self.runtimes[-1])
        self.runtimes.append(f"successor {len(self.runtimes)}")


class TestDeliveryAwareAccounting:
    @pytest.mark.parametrize("stop_reason", ["timeout", STOP_REASON_STALE_RECOVER])
    def test_an_unfinished_turn_is_a_failure_and_resets_the_session(self, stop_reason) -> None:
        """The handle ended a turn the backend never finished. The runtime still
        reads alive, so the turn is booked a failure, not an answer, and the
        session is reset so the next message starts the agent again."""
        sessions = FakeSessions(ScriptedProvider([text("half an answer"), complete(stop_reason)]))

        outcome = _answer(_turns(sessions))

        assert outcome.verdict is Verdict.FAILED
        assert sessions.count("record_failure") == 1 and sessions.count("record_success") == 0
        assert sessions.count("reset") == 1

    @pytest.mark.parametrize("stop_reason", ["timeout", STOP_REASON_STALE_RECOVER])
    def test_at_the_breaker_threshold_an_unfinished_turn_resets_once(self, stop_reason) -> None:
        """The failure that trips the breaker resets the session inside
        ``record_failure``. A successor a same-key message started during that reset
        is the live runtime afterwards, so the turn must not reset it again."""
        sessions = _BreakerAtThreshold(
            ScriptedProvider([text("half an answer"), complete(stop_reason)])
        )

        outcome = _answer(_turns(sessions))

        assert outcome.verdict is Verdict.FAILED
        killed = sessions.killed
        assert killed == ["first"], f"the dispatcher reset again after the breaker did: {killed}"
        assert sessions.count("record_failure") == 1 and sessions.count("reset") == 1

    @pytest.mark.parametrize(
        "script",
        [
            pytest.param(answer("the reply"), id="end-turn"),
            pytest.param([text("partial"), complete(STOP_REASON_CANCELLED)], id="cancelled"),
        ],
    )
    def test_a_finished_or_cancelled_turn_keeps_the_session(self, script) -> None:
        sessions = FakeSessions(ScriptedProvider(script))

        outcome = _answer(_turns(sessions))

        assert outcome.verdict is not Verdict.FAILED
        assert sessions.count("reset") == 0 and sessions.count("record_failure") == 0

    @pytest.mark.parametrize("drift", DRIFTS)
    def test_a_reply_that_reached_nobody_is_a_failure(self, drift) -> None:
        sessions = FakeSessions(ScriptedProvider(answer("the reply")))
        renderer = RecordingRenderer(delivery_failed=True)
        recorder = Recorder()

        outcome = _answer(_turns(sessions, recorder=recorder, drift=drift), renderer=renderer)

        assert outcome.verdict is Verdict.UNDELIVERED and outcome.landed is True
        assert sessions.count("record_failure") == 1 and sessions.count("record_success") == 0
        assert [r.kind for r in recorder.records] == ["answered"], "still recorded as said"

    def test_an_undelivered_turn_that_landed_keeps_the_flag_consumed(self) -> None:
        """The provider took the re-injected context; a failed send is a delivery
        failure, not a lost prompt, so the flag is not put back."""
        sessions = FakeSessions(ScriptedProvider(answer("the reply")), reinjection=True)
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)

        outcome = _answer(
            _turns(sessions, ctx=ctx, drift=DISCORD_DRIFT),
            renderer=RecordingRenderer(delivery_failed=True),
        )

        assert outcome.verdict is Verdict.UNDELIVERED
        assert ctx.builds[0]["needs_reinjection"] is True
        assert sessions.count("record_failure") == 1
        assert sessions.count("mark_reinjection") == 0
        assert ctx.settles == [("commit", KEY)]

    def test_only_a_literal_true_reports_an_undelivered_turn(self) -> None:
        sessions = FakeSessions(ScriptedProvider(answer("the reply")))
        outcome = _answer(_turns(sessions), renderer=RecordingRenderer(delivery_failed="yes"))
        assert outcome.verdict is Verdict.ANSWERED and sessions.count("record_success") == 1

    @pytest.mark.parametrize("stop_reason", ["timeout", STOP_REASON_STALE_RECOVER])
    def test_the_real_discord_renderer_shows_the_timeout_after_the_partial_text(
        self, stop_reason
    ) -> None:
        client = FakeDiscordClient()
        sessions = FakeSessions(ScriptedProvider([text("half an answer"), complete(stop_reason)]))

        outcome = _answer(_turns(sessions, drift=DISCORD_DRIFT), renderer=_discord_renderer(client))

        shown = client.shown()
        assert "half an answer" in shown and "did not finish its answer" in shown, shown
        assert shown.index("half an answer") < shown.index("did not finish its answer")
        assert outcome.verdict is Verdict.FAILED and sessions.count("reset") == 1

    @pytest.mark.parametrize("fail_sends", [False, True])
    def test_the_real_discord_renderer_reports_its_own_delivery(self, fail_sends) -> None:
        client = FakeDiscordClient(fail_sends=fail_sends)
        sessions = FakeSessions(ScriptedProvider(answer("the reply")))

        outcome = _answer(_turns(sessions, drift=DISCORD_DRIFT), renderer=_discord_renderer(client))

        assert (outcome.verdict is Verdict.UNDELIVERED) is fail_sends
        assert "the reply" in client.shown()

    @pytest.mark.parametrize(
        ("drift", "sealed"),
        [
            pytest.param(frozenset(), False, id="default"),
            pytest.param(DISCORD_DRIFT, True, id="discord-drift"),
        ],
    )
    def test_an_unclosed_stream_is_sealed_with_the_drivers_verdict(self, drift, sealed) -> None:
        sessions = FakeSessions(ScriptedProvider([text("half")]))
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, drift=drift), renderer=renderer)

        assert outcome.landed is False and outcome.stop_reason is None
        assert (len(renderer.done) == 1) is sealed
        if sealed:
            assert renderer.done[0].stop_reason == "error"


# ── prepare ──────────────────────────────────────────────────────────────────


class TestPrepare:
    def test_runs_after_the_claim_and_feeds_the_build(self) -> None:
        provider = ScriptedProvider(answer())
        sessions = FakeSessions(provider)
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)
        seen: list[Any] = []

        async def _prepare(p: Any, prompt: str) -> str:
            seen.append(p)
            sessions.ledger.append(("prepare", prompt))
            return prompt + "!"

        _answer(_turns(sessions, ctx=ctx), prepare=_prepare)

        assert seen == [provider]
        names = sessions.names()
        assert names.index("get_or_create") < names.index("prepare") < names.index("build_message")
        assert ctx.builds[0]["text"] == "hi!"

    def test_an_empty_prompt_ends_the_turn_with_nothing_recorded(self) -> None:
        provider = ScriptedProvider()
        sessions = FakeSessions(provider, is_new=True)
        recorder = Recorder()

        async def _nothing(_p: Any, _prompt: str) -> str:
            return ""

        outcome = _answer(_turns(sessions, recorder=recorder), prepare=_nothing)

        assert outcome.verdict is Verdict.EMPTY and provider.prompts == []
        assert recorder.records == [] and sessions.count("set_channel") == 0
        assert sessions.count("record_success") == 0 and sessions.count("release") == 1

    def test_a_failing_prepare_is_a_charged_failure(self) -> None:
        sessions = FakeSessions()

        async def _fails(_p: Any, _prompt: str) -> str:
            raise RuntimeError("attachment fetch failed")

        outcome = _answer(_turns(sessions), prepare=_fails)

        assert outcome.verdict is Verdict.FAILED
        assert sessions.count("record_failure") == 1 and sessions.count("release") == 1


# ── the transient compaction replay ──────────────────────────────────────────


def _abandoned() -> list[Any]:
    return [complete(STOP_REASON_COMPACTION_FAILED)]


class TestCompactionRecovery:
    def test_a_compaction_failed_terminal_resets_the_session(self) -> None:
        sessions = FakeSessions(ScriptedProvider(_abandoned()))
        _answer(_turns(sessions))
        assert sessions.count("reset") == 1 and sessions.count("release") == 1

    def test_an_ordinary_terminal_does_not_reset(self) -> None:
        sessions = FakeSessions()
        _answer(_turns(sessions))
        assert sessions.count("reset") == 0

    def test_a_dispatcher_without_recovery_never_resets_or_replays(self) -> None:
        provider = ScriptedProvider(_abandoned(), transient=True)
        sessions = FakeSessions(provider)
        renderer = RecordingRenderer()

        _answer(_turns(sessions, drift=DISCORD_DRIFT), renderer=renderer)

        assert provider.prompts == ["hi"] and sessions.count("reset") == 0
        assert [e.stop_reason for e in renderer.done] == [STOP_REASON_COMPACTION_FAILED]
        assert "open_replay_gap" not in sessions.names()
        assert "close_replay_gap" not in sessions.names()

    def test_a_transient_failure_replays_the_message_once(self) -> None:
        first = ScriptedProvider(_abandoned(), transient=True, name="first")
        second = ScriptedProvider(answer("the reply"), name="second")
        # The reacquire after a reset cold-starts a runtime and reports it new, the
        # way the real manager does for a conversation that has existed for hours.
        sessions = FakeSessions(first, second, is_new=[False, True])
        recorder = Recorder()
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, recorder=recorder), renderer=renderer)

        assert first.prompts == ["hi"] and second.prompts == ["hi"], "replayed verbatim"
        assert outcome.verdict is Verdict.ANSWERED
        assert [e.stop_reason for e in renderer.done] == ["end_turn"], "one completion shown"
        assert _shown(renderer) == "the reply"
        names = sessions.names()
        assert names.count("get_or_create") == 2 and names.count("release") == 1
        # One gap spans the replay, opened before the reset and closed only once the
        # whole turn settled and gave its permit back.
        assert names.index("open_replay_gap") < names.index("reset")
        assert names.index("release") < names.index("close_replay_gap")
        assert sessions.gap_open is False
        # Post-turn bookkeeping uses THIS message's newness, from the first acquire:
        # the replay's fresh runtime must not re-run the new-conversation work.
        assert [(r.reply_text, r.is_new) for r in recorder.records] == [("the reply", False)]
        assert recorder.surfaced == 0 and sessions.count("set_channel") == 1
        assert outcome.is_new is False

    def test_a_replay_ends_the_abandoned_attempt_before_its_reset(self) -> None:
        """The abandoned turn never landed, so its attempt ends before the reset
        and what it received inline is revoked before the replay runs."""

        class _Settling(FakeSessions):
            def settle_turn(self, key: str) -> None:
                self.ledger.append(("settle_turn", key))

        first = ScriptedProvider(_abandoned(), transient=True, name="first")
        sessions = _Settling(first, ScriptedProvider(answer("the reply"), name="second"))

        _answer(_turns(sessions))

        names = sessions.names()
        assert names.count("settle_turn") == 1
        assert names.index("settle_turn") < names.index("reset")

    def test_identity_is_published_before_every_attempts_build(self) -> None:
        sessions = FakeSessions(
            ScriptedProvider(_abandoned(), transient=True), ScriptedProvider(answer())
        )
        ctx = RecordingCtxBuilder(ledger=sessions.ledger)
        _answer(_turns(sessions, ctx=ctx))
        attempts = [n for n in sessions.names() if n in ("publish_turn_identity", "build_message")]
        assert attempts == ["publish_turn_identity", "build_message"] * 2

    def test_the_charge_names_the_attempt_that_failed(self, monkeypatch) -> None:
        """A death after a replay re-claim belongs to the successor's runtime, never
        to the one the reset already discarded."""
        charged: list[Any] = []

        async def _charge(sessions: Any, key: str, *, exc: Any, provider: Any, channel_type: str):
            charged.append(provider)

        monkeypatch.setattr(D, "charge_turn_failure", _charge)
        first = ScriptedProvider(_abandoned(), transient=True, name="first")
        second = ScriptedProvider([RuntimeError("runtime died")], name="second")

        outcome = _answer(_turns(FakeSessions(first, second)))

        assert outcome.verdict is Verdict.FAILED and charged == [second]

    def test_a_permanent_failure_keeps_the_give_up_behaviour(self) -> None:
        provider = ScriptedProvider(_abandoned(), transient=False)
        sessions = FakeSessions(provider)
        renderer = RecordingRenderer()

        _answer(_turns(sessions), renderer=renderer)

        assert provider.prompts == ["hi"] and sessions.count("get_or_create") == 1
        assert [e.stop_reason for e in renderer.done] == [STOP_REASON_COMPACTION_FAILED]
        assert "open_replay_gap" not in sessions.names()

    @pytest.mark.parametrize("transient", [None, "yes"])
    def test_only_a_literal_true_verdict_is_transient(self, transient) -> None:
        provider = ScriptedProvider(_abandoned(), transient=transient)
        _answer(_turns(FakeSessions(provider)))
        assert provider.prompts == ["hi"]

    @pytest.mark.parametrize(
        ("before", "replayed"),
        [
            pytest.param(text("part"), False, id="text-landed"),
            pytest.param(tool_call(), False, id="tool-call-landed"),
            pytest.param(steer_consumed(), False, id="steer-folded"),
            pytest.param(thinking("hmm"), True, id="only-reasoning"),
            pytest.param(compaction_status("failed"), True, id="only-the-compaction-notice"),
        ],
    )
    def test_a_turn_is_replayed_only_while_nothing_landed(self, before, replayed) -> None:
        """Verbatim replay is safe only before text, a tool call, a prompt or a folded
        steer reached the chat; reasoning renders, but replaying after it repeats
        nothing."""
        first = ScriptedProvider([before, complete(STOP_REASON_COMPACTION_FAILED)], transient=True)
        second = ScriptedProvider(answer())
        sessions = FakeSessions(first, second)

        _answer(_turns(sessions))

        assert (second.prompts == ["hi"]) is replayed
        assert sessions.count("reset") == 1

    def test_a_turn_that_showed_an_approval_prompt_is_never_replayed(self) -> None:
        first = ScriptedProvider(
            [permission("r1"), complete(STOP_REASON_COMPACTION_FAILED)], transient=True
        )
        second = ScriptedProvider(answer())

        async def _decider(_event: Any) -> bool:
            return True

        _answer(_turns(FakeSessions(first, second), approval_mode="interactive"), decider=_decider)

        assert first.approved == ["r1"] and second.prompts == []

    def test_the_replay_budget_is_bounded_per_turn(self) -> None:
        budget = D._COMPACTION_FAILED_RETRIES
        providers = [ScriptedProvider(_abandoned(), transient=True) for _ in range(budget + 3)]
        sessions = FakeSessions(*providers)
        renderer = RecordingRenderer()

        _answer(_turns(sessions), renderer=renderer)

        assert sessions.count("get_or_create") == budget + 1
        assert sessions.count("reset") == budget + 1
        assert [e.stop_reason for e in renderer.done] == [STOP_REASON_COMPACTION_FAILED]
        assert sessions.count("release") == 1 and renderer.closed == 1
        # One gap spans every retry: opened before the first reset, closed once, last.
        names = sessions.names()
        assert names.index("open_replay_gap") < names.index("reset")
        assert names[-1] == "close_replay_gap" and names.count("close_replay_gap") == 1

    def test_a_failed_reset_delivers_the_held_completion_instead(self) -> None:
        provider = ScriptedProvider(_abandoned(), transient=True)
        sessions = FakeSessions(provider, reset_raises=True)
        renderer = RecordingRenderer()

        _answer(_turns(sessions), renderer=renderer)

        assert provider.prompts == ["hi"] and sessions.count("get_or_create") == 1
        assert [e.stop_reason for e in renderer.done] == [STOP_REASON_COMPACTION_FAILED]

    @pytest.mark.parametrize("what", ["stop", "new"])
    def test_a_stop_or_new_inside_the_reset_gap_drops_the_replay(self, what) -> None:
        def _in_gap(sessions: FakeSessions) -> None:
            if not sessions.gap_open:
                return
            if what == "stop":
                sessions.stop_gen += 1
            else:
                sessions.max_gen += 1

        first = ScriptedProvider(_abandoned(), transient=True)
        second = ScriptedProvider(answer("must not run"))
        sessions = FakeSessions(first, second, on_reset=_in_gap)
        recorder = Recorder()
        renderer = RecordingRenderer()

        outcome = _answer(_turns(sessions, recorder=recorder), renderer=renderer)

        assert outcome.verdict is Verdict.ABANDONED
        assert second.prompts == [], "the stopped (or retired) message must not run again"
        assert [e.stop_reason for e in renderer.done] == [STOP_REASON_COMPACTION_FAILED]
        assert recorder.records == [] and sessions.count("record_success") == 0
        assert sessions.count("release") == 1 and sessions.gap_open is False


# ── the crew-log opener ──────────────────────────────────────────────────────


class TestTheCrewLogOpener:
    @pytest.fixture
    def opened(self, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []

        def _open(provider: Any, **kw: Any) -> None:
            calls.append({"provider": provider, **kw})

        monkeypatch.setattr(D, "open_turn_crew_log", _open)
        return calls

    def test_the_default_opens_no_crew_log(self, opened) -> None:
        _answer(_turns(FakeSessions()))
        assert opened == []

    def test_an_opener_runs_at_the_allocation_before_any_further_call(self, monkeypatch) -> None:
        provider = ScriptedProvider(answer())
        sessions = FakeSessions(provider)
        opened: list[dict[str, Any]] = []

        def _open(p: Any, **kw: Any) -> None:
            opened.append({"provider": p, **kw})
            sessions.ledger.append(("open_turn_crew_log", kw["session_key"]))

        monkeypatch.setattr(D, "open_turn_crew_log", _open)
        dispatcher = RecordingDispatcher("auto", dashboard_state=object())

        _answer(_turns(sessions, dispatcher=dispatcher, drift=frozenset({Drift.OPENS_CREW_LOG})))

        (call,) = opened
        assert call["provider"] is provider and call["session_key"] == KEY
        assert call["agent"] == "agentA" and call["resumed"] is False
        names = sessions.names()
        assert names.index("get_or_create") + 1 == names.index("open_turn_crew_log")

    @pytest.mark.parametrize(
        ("key", "opens"),
        [
            pytest.param("dashboard:chat-1", False, id="resumed-dashboard-session"),
            pytest.param("discord:agentA:direct:u1", True, id="resumed-channel-history"),
        ],
    )
    def test_a_resumed_dashboard_session_is_left_to_its_own_opener(self, opened, key, opens):
        _answer(
            _turns(FakeSessions(), drift=frozenset({Drift.OPENS_CREW_LOG})),
            asker=_asker(key, resumed=True),
        )
        assert bool(opened) is opens


# ── a monitor wake ───────────────────────────────────────────────────────────


class _Hook:
    """A monitor completion hook: authorizes, and records acceptance and completion."""

    def __init__(self, *, authorize: bool = True) -> None:
        self._authorize = authorize
        self.accepted = False
        self.completed: list[Any] = []

    async def authorize(self) -> bool:
        return self._authorize

    def mark_accepted(self) -> None:
        self.accepted = True

    async def complete(self, disposition: Any, usage: Any) -> None:
        self.completed.append(disposition)


class TestAMonitorWake:
    def _wake(self, hook: _Hook, *, current: bool = True) -> MonitorWake:
        return MonitorWake(hook, lambda: current)  # type: ignore[arg-type]

    def test_only_a_wake_builds_an_unattended_tool_gate(self, monkeypatch) -> None:
        from kiro_crew.messaging import dispatch

        built: list[bool] = []
        real = dispatch.build_tool_gate

        def _recording(*args: Any, unattended: bool = False, **kwargs: Any) -> Any:
            built.append(unattended)
            return real(*args, unattended=unattended, **kwargs)

        monkeypatch.setattr(dispatch, "build_tool_gate", _recording)
        sessions = FakeSessions(ScriptedProvider(answer(), answer()))
        turns = _turns(sessions, drift=DISCORD_DRIFT)
        _answer(turns, asker=_asker(route=None), monitor=self._wake(_Hook()))
        _answer(turns, asker=_asker(route=None))
        assert built == [True, False]

    def test_a_wake_claims_without_waiting_and_composes_no_ceiling(self, one_turn_ceiling):
        sessions = FakeSessions(ScriptedProvider(answer(), answer()))
        turns = _turns(sessions, drift=DISCORD_DRIFT)
        for _ in range(2):
            hook = _Hook()
            outcome = _answer(turns, asker=_asker(route=None), monitor=self._wake(hook))
            assert outcome.monitor is MonitorDispatchResult.DISPATCHED
        assert all(c[2]["wait_if_busy"] is False for c in sessions.calls("get_or_create"))

    def test_a_busy_conversation_answers_busy_before_anything_is_built(self) -> None:
        sessions = FakeSessions(busy=True)
        built: list[bool] = []

        async def _factory(muted: bool) -> RecordingRenderer:
            built.append(muted)
            return RecordingRenderer()

        outcome = _answer(
            _turns(sessions, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            renderer=_factory,
            monitor=self._wake(_Hook()),
        )

        assert outcome.verdict is Verdict.BUSY and outcome.monitor is MonitorDispatchResult.BUSY
        assert built == [] and sessions.count("release") == 0

    @pytest.mark.parametrize(
        ("raises", "verdict", "result"),
        [
            (SessionClosingError("closing"), Verdict.SHUTTING_DOWN, MonitorDispatchResult.BUSY),
            (RuntimeError("claim failed"), Verdict.FAILED, MonitorDispatchResult.UNAVAILABLE),
        ],
    )
    def test_a_failed_claim_holds_nothing(self, spooled, raises, verdict, result) -> None:
        sessions = FakeSessions(acquire_raises=raises)
        outcome = _answer(
            _turns(sessions, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            monitor=self._wake(_Hook()),
        )
        assert outcome.verdict is verdict and outcome.monitor is result
        assert sessions.count("release") == 0 and spooled == []

    def test_a_renderer_that_fails_after_the_claim_gives_the_claim_back(self) -> None:
        sessions = FakeSessions()

        async def _broken(_muted: bool) -> RecordingRenderer:
            raise RuntimeError("renderer setup failed")

        outcome = _answer(
            _turns(sessions, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            renderer=_broken,
            monitor=self._wake(_Hook()),
        )

        assert outcome.monitor is MonitorDispatchResult.BUSY
        assert sessions.count("release") == 1

    def test_a_refused_wake_counts_records_and_audits_nothing(self) -> None:
        provider = ScriptedProvider()
        sessions = FakeSessions(provider)
        recorder = Recorder()

        outcome = _answer(
            _turns(sessions, recorder=recorder, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            monitor=self._wake(_Hook(authorize=False)),
        )

        assert outcome.verdict is Verdict.STALE
        assert outcome.monitor is MonitorDispatchResult.UNAVAILABLE
        assert provider.prompts == [] and recorder.records == []
        assert sessions.count("record_success") == 0 and sessions.count("release") == 1

    def test_a_replaced_conversation_refuses_the_wake_at_its_gate(self) -> None:
        provider = ScriptedProvider()
        sessions = FakeSessions(provider)

        outcome = _answer(
            _turns(sessions, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            monitor=self._wake(_Hook(), current=False),
        )

        assert outcome.verdict is Verdict.STALE and provider.prompts == []
        assert sessions.count("begin_turn") == 0 and sessions.count("release") == 1

    @pytest.mark.parametrize(
        ("fails_in", "result"),
        [
            pytest.param("stream", MonitorDispatchResult.DISPATCHED, id="after-acceptance"),
            pytest.param("build", MonitorDispatchResult.BUSY, id="before-acceptance"),
        ],
    )
    def test_a_failure_after_the_claim_reports_whether_the_wake_ran(self, fails_in, result):
        """A wake that failed after its provider turn opened has spent its claim; one
        that failed before it was accepted leaves the claim retryable."""
        if fails_in == "stream":
            sessions = FakeSessions(ScriptedProvider([RuntimeError("provider fell over")]))
            ctx = RecordingCtxBuilder()
        else:
            sessions = FakeSessions()
            ctx = RecordingCtxBuilder(build_raises=RuntimeError("build failed"))

        outcome = _answer(
            _turns(sessions, ctx=ctx, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            monitor=self._wake(_Hook()),
        )

        assert outcome.verdict is Verdict.FAILED and outcome.monitor is result
        assert sessions.count("record_failure") == 1 and sessions.count("release") == 1

    def test_a_shutdown_at_the_wakes_gate_answers_busy_and_spools_nothing(self, spooled):
        sessions = FakeSessions(closing=True)
        outcome = _answer(
            _turns(sessions, drift=DISCORD_DRIFT),
            asker=_asker(route=None),
            monitor=self._wake(_Hook()),
        )
        assert outcome.monitor is MonitorDispatchResult.BUSY and spooled == []


# ── the session-directive consumer ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("drift", "consumes"),
    [
        pytest.param(DISCORD_DRIFT, True, id="discord-drift"),
        pytest.param(frozenset({Drift.NO_DIRECTIVES}), False, id="no-directives"),
    ],
)
def test_a_dispatcher_without_directives_builds_no_consumer(monkeypatch, drift, consumes) -> None:
    built: list[dict[str, Any]] = []
    real = D.build_directive_consumer

    def _build(**kw: Any) -> Any:
        built.append(kw)
        return real(**kw)

    monkeypatch.setattr(D, "build_directive_consumer", _build)
    dispatcher = RecordingDispatcher("auto")

    _answer(_turns(FakeSessions(), dispatcher=dispatcher, drift=drift))

    assert built == (
        [{"session_key": KEY, "sessions": built[0]["sessions"], "dispatcher": dispatcher}]
        if consumes
        else []
    )


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_channel_persons_window_closes_before_the_stream(monkeypatch) -> None:
    """The person waits on the claim and the prompt build; the background work the
    turn itself starts while it streams (its sub-agents, its steps) is not held."""
    from kiro_crew import cpu_lane

    seen: dict[str, int] = {}

    class _Watching(RecordingRenderer):
        async def on_turn_start(self) -> None:
            seen.setdefault("start", cpu_lane._background_gate().people)
            await super().on_turn_start()

        async def dispatch(self, event: Any) -> None:
            seen.setdefault("stream", cpu_lane._background_gate().people)
            await super().dispatch(event)

    _answer(_turns(FakeSessions()), renderer=_Watching())
    # The gate is per loop, and this turn's loop counts nobody else.
    assert seen == {"start": 1, "stream": 0}

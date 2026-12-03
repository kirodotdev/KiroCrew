"""The engine's refusal fallback answers only the turn it ran in (bug row 593).

kiro-cli answers a refused prompt on the next model of its chain and keeps the
session on that model. Crew puts the session back on the chat's own model once the
prompt ends, through the restore probe its own fallback uses, and never stores the
fallback as a pick. These drive a real ``AcpProvider`` over a real
``AcpSessionProvider`` and ``AcpSessionHandle``; the engine's notices reach the
handle's real tracker the way the handle's dispatch delivers them, and the switch
back goes out on each engine's own model wire.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.engine_fallback import (
    EngineFallbackTracker,
    EngineFallbackWalk,
    ModelFallbackNotice,
    normalize_kas,
    normalize_kiro_v2,
)
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    METHOD_SET_MODEL,
    MODEL_CONFIG_ID,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.handlers.usage import read_turn_model
from kiro_crew.llm_helpers import (
    TURN_FALLBACK_ATTR,
    annotate_model_fallback,
    engine_attributed_model,
    probe_fallback_restore,
)
from kiro_crew.providers.acp import AcpProvider

A, B, C, P = "model-a", "model-b", "model-c", "model-p"
ENGINES = ["kas", "v2"]


def _moved(frm: str = A, to: str = B, *, engine: str = "kas") -> list[ModelFallbackNotice]:
    """A refusal that the engine answered on *to* and made the session's model."""
    if engine == "kas":
        return normalize_kas({"from": frm, "to": to, "trigger": "refusal", "scope": "session"})
    hop = {"sessionUpdate": "model_fallback", "from": frm, "to": to, "cause": "refused"}
    return normalize_kiro_v2({**hop, "promoted": False}) + normalize_kiro_v2(
        {**hop, "promoted": True}
    )


def _hop(frm: str = A, to: str = B, *, engine: str = "kas") -> list[ModelFallbackNotice]:
    """An availability move the engine makes for this prompt only."""
    if engine == "kas":
        return normalize_kas({"from": frm, "to": to, "trigger": "availability", "scope": "turn"})
    return normalize_kiro_v2(
        {"sessionUpdate": "model_fallback", "from": frm, "to": to, "cause": "unavailable"}
    )


class _Chat:
    """One chat's provider stack, its prompts scripted by the test."""

    def __init__(
        self, *, engine: str = "kas", model: str = "", served: str = A, inherited: str = ""
    ) -> None:
        runtime = MagicMock()
        runtime.acp_backend = ACP_BACKEND_KAS if engine == "kas" else ACP_BACKEND_KIRO
        runtime.pid = None
        runtime.is_alive = MagicMock(return_value=True)
        runtime.send_notification = AsyncMock()
        self.handle = handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
        handle._model, handle._resolved_model_id = model, served
        handle.inherited_model = inherited
        handle._advertised_model_ids = lambda: ["auto", A, B, C, P]  # type: ignore[method-assign]
        # Each engine's own model wire: a KAS config option, a V2 session/set_model.
        handle.set_config_option = AsyncMock()  # type: ignore[method-assign]
        handle._send_awaited = AsyncMock(return_value=7)  # type: ignore[method-assign]
        handle._wait_for_response = AsyncMock()  # type: ignore[method-assign]
        self.session = AcpSessionProvider(handle, runtime)
        self.session.stream_events = self._stream_events  # type: ignore[method-assign]
        with patch("kiro_crew.providers.acp.AcpClient"):
            self.provider = AcpProvider(acp_backend="")
        self.provider._client = self.session
        self.prompts: list[list[ModelFallbackNotice]] = []
        #: The model each prompt started on, as the handle serves it.
        self.started_on: list[str] = []
        #: Runs inside the prompt, after its notices (a pick made during the turn).
        self.during_prompt: AsyncMock | None = None
        #: The terminal the next prompt ends with.
        self.stop_reason = STOP_REASON_END_TURN
        #: kiro-cli's ``agent/switched`` model per session, as the runtime's reader records it.
        self.switched: dict[str, str] = {}
        runtime.take_switched_model = lambda sid: self.switched.pop(sid, "")
        runtime.send_request = AsyncMock(return_value=11)

    def _stream_events(self, _message: str, **_kwargs: object) -> AsyncIterator[AcpEvent]:
        notices = self.prompts.pop(0) if self.prompts else []

        async def _events() -> AsyncIterator[AcpEvent]:
            if self.handle._mode_model_unjudged:
                # The handle adopts an agent switch's model before its turn starts.
                await self.handle._served_default_after_set_mode()
            tracker = self.handle._engine_fallback
            tracker.begin_prompt(self.handle)  # as the handle's own turn does
            self.started_on.append(self.handle.served_model)
            for event in tracker.events(self.handle, notices):
                yield event
            if self.during_prompt is not None:
                await self.during_prompt()
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=self.stop_reason)

        return _events()

    async def turn(self, *notices: ModelFallbackNotice) -> None:
        self.prompts.append(list(notices))
        async for _ in self.provider.stream("hi"):
            pass

    async def switch_agent(self, agent: str, agent_model: str) -> None:
        """Switch agents with the real ``set_mode``; kiro-cli moves to *agent_model*."""
        with patch(
            "kiro_crew.acp.skill_projection.resolve_source_agent",
            AsyncMock(side_effect=lambda name: name),
        ):
            await self.session.set_mode(agent)
        self.switched[self.handle._session_id] = agent_model

    async def send(self, entry: str) -> None:
        """One prompt through the provider's *entry* point."""
        if entry == "compact":
            await self.provider.compact()
        elif entry == "stream_command":
            async for _ in self.provider.stream_command("/help"):
                pass
        else:
            async for _ in self.provider.stream("hi"):
                pass

    def switches(self) -> list[str]:
        """Every model the session was switched to, on either engine's wire."""
        kas = [
            c.args[1]
            for c in self.handle.set_config_option.await_args_list
            if c.args[0] == MODEL_CONFIG_ID
        ]
        v2 = [
            c.args[1]["modelId"]
            for c in self.handle._send_awaited.await_args_list
            if c.args[0] == METHOD_SET_MODEL
        ]
        return kas + v2


# ── the session goes back to the chat's own model ───────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_pinned_chat_starts_its_next_turn_on_its_own_model(engine: str) -> None:
    chat = _Chat(engine=engine, model=A)
    await chat.turn(*_moved(engine=engine))
    # Switched back as the prompt ended, before any later prompt or restart.
    assert chat.switches() == [A]
    assert (chat.handle._model, chat.handle.served_model) == (A, A)
    # The usage row of the refused turn still names the model that answered it.
    assert engine_attributed_model(A, chat.provider) == B
    await chat.turn()
    assert chat.started_on == [A, A]
    assert engine_attributed_model(A, chat.provider) == A


@pytest.mark.asyncio
async def test_a_bot_chat_goes_back_to_the_model_its_profile_started_it_on() -> None:
    from kiro_crew.agent_sdk.drivers.acp import apply_configured_model

    # A Bot thread's slot has no pick: its start applies the Bot's model.
    chat = _Chat(model="", served="auto")
    await apply_configured_model(chat.handle, A, backend=ACP_BACKEND_KAS)
    chat.handle.set_config_option.reset_mock()
    await chat.turn(*_moved())
    assert chat.switches() == [A]
    await chat.turn()
    assert chat.started_on[-1] == A


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_an_unpinned_chat_on_its_inherited_default_stays_unpinned(engine: str) -> None:
    # A KAS start applies kiro-cli's chat.defaultModel as an inherited model.
    chat = _Chat(engine=engine, model="", served=A, inherited=A)
    await chat.turn(*_moved(engine=engine))
    assert chat.switches() == [A]
    assert (chat.handle._model, chat.handle.inherited_model) == ("", A)
    assert chat.handle.served_model == A


@pytest.mark.asyncio
async def test_an_unpinned_chat_on_the_engine_default_stays_unpinned() -> None:
    chat = _Chat(model="", served=A)
    await chat.turn(*_moved())
    assert chat.switches() == [A]
    assert (chat.handle._model, chat.handle.inherited_model) == ("", "")
    assert chat.handle.served_model == A


@pytest.mark.asyncio
async def test_an_auto_chat_goes_back_to_auto() -> None:
    # An account chain for auto can walk a refused auto turn onto a concrete model.
    chat = _Chat(engine="v2", model="auto", served="auto")
    await chat.turn(*_moved("auto", B, engine="v2"))
    assert chat.switches() == ["auto"]
    assert chat.handle._model == "auto"


@pytest.mark.asyncio
async def test_an_auto_chat_goes_back_to_auto_from_the_model_auto_routed_to() -> None:
    # The session reports the concrete model Auto routed the refused prompt to.
    chat = _Chat(engine="v2", model="auto", served=C)
    await chat.turn(*_moved(C, B, engine="v2"))
    assert chat.switches() == ["auto"]
    assert chat.handle._model == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_chat_on_the_default_auto_goes_back_to_auto_and_stays_unpinned(
    engine: str,
) -> None:
    from kiro_crew.agent_sdk.drivers.acp import apply_configured_model

    # A start on the default Auto sends no pick, so only the session names auto; the
    # engine names the concrete model Auto routed the refused prompt to.
    chat = _Chat(engine=engine, model="", served="auto")
    await apply_configured_model(
        chat.handle, "auto", backend=ACP_BACKEND_KAS if engine == "kas" else ACP_BACKEND_KIRO
    )
    assert (chat.switches(), chat.handle._model) == ([], "")
    await chat.turn(*_moved(C, B, engine=engine))
    assert chat.switches() == ["auto"]
    await chat.turn()
    assert chat.started_on == ["auto", "auto"]
    assert (chat.handle._model, chat.handle.inherited_model) == ("", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_promotion_with_no_hop_before_it_takes_a_default_auto_chat_back_to_auto(
    engine: str,
) -> None:
    # No hop in the prompt recorded where it started, and the promotion names the
    # concrete model Auto routed the refused prompt to.
    chat = _Chat(engine=engine, model="", served="auto")
    promotion = ModelFallbackNotice(C, B, "refused", promoted=True, engine=engine)  # type: ignore[arg-type]
    await chat.turn(promotion)
    assert chat.switches() == ["auto"]
    await chat.turn()
    assert chat.started_on == ["auto", "auto"]
    assert (chat.handle._model, chat.handle.inherited_model) == ("", "")


@pytest.mark.parametrize("served", ["", B], ids=["unknown", "already-the-target"])
def test_a_promotion_with_no_hop_keeps_the_engines_from_when_the_served_model_cannot_be_the_start(
    served: str,
) -> None:
    owner = SimpleNamespace(_model="", _resolved_model_id=served)
    tracker = EngineFallbackTracker()
    tracker.apply(owner, [ModelFallbackNotice(A, B, "refused", promoted=True)])
    assert tracker.promotion == (A, B)


@pytest.mark.asyncio
async def test_a_failed_switch_back_leaves_the_owners_fields_as_they_were() -> None:
    chat = _Chat(model="", served=A, inherited=A)
    busy = RuntimeError("process busy")
    chat.handle.set_config_option.side_effect = [busy, busy, None]
    await chat.turn(*_moved())
    # Still on B, and the inherited default the failed set_model cleared is back.
    assert (chat.handle._model, chat.handle.inherited_model) == (B, A)
    await chat.turn()
    assert (chat.handle._model, chat.handle.inherited_model) == ("", A)
    assert chat.started_on == [A, A]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_turn_scoped_hop_needs_no_switch(engine: str) -> None:
    # Control: an availability move ends with the prompt on the engine's side.
    chat = _Chat(engine=engine, model=A)
    await chat.turn(*_hop(engine=engine))
    await chat.turn()
    assert chat.switches() == []
    assert chat.started_on == [A, A]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_hop_before_the_refusal_goes_back_to_the_model_the_prompt_started_on(
    engine: str,
) -> None:
    chat = _Chat(engine=engine, model=A)
    await chat.turn(*_hop(A, C, engine=engine), *_moved(C, B, engine=engine))
    assert chat.switches() == [A]
    await chat.turn()
    assert chat.started_on == [A, A]


@pytest.mark.asyncio
async def test_a_move_back_onto_the_chats_model_keeps_an_unpinned_chat_unpinned() -> None:
    chat = _Chat(model="", served=A, inherited=A)
    await chat.turn(*_moved(A, B), *_moved(B, A))
    # kiro-cli is on A already, so nothing is switched.
    assert chat.switches() == []
    assert (chat.handle._model, chat.handle.inherited_model) == ("", A)
    assert chat.handle.served_model == A


# ── picks ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_pick_made_during_the_refused_turn_wins() -> None:
    chat = _Chat(model=A)

    async def _pick() -> None:
        await chat.provider.set_model(C)

    chat.during_prompt = AsyncMock(side_effect=_pick)
    await chat.turn(*_moved())
    assert chat.switches() == [C]
    assert chat.handle._model == C


@pytest.mark.asyncio
async def test_a_pick_made_between_the_refused_turn_and_the_next_wins() -> None:
    chat = _Chat(model=A)
    await chat.turn(*_moved())
    await chat.provider.set_model(C)
    await chat.turn()
    assert chat.switches() == [A, C]
    assert chat.started_on == [A, C]


# ── the next turns ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_chats_model_refusing_again_falls_back_for_that_turn_only() -> None:
    chat = _Chat(model=A)
    await chat.turn(*_moved())
    await chat.turn(*_moved())
    await chat.turn()
    assert chat.started_on == [A, A, A]
    assert chat.switches() == [A, A]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_chained_move_goes_back_to_the_first_model(engine: str) -> None:
    chat = _Chat(engine=engine, model=A)
    await chat.turn(*_moved(A, B, engine=engine), *_moved(B, C, engine=engine))
    assert chat.switches() == [A]
    assert engine_attributed_model(A, chat.provider) == C


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["stream", "stream_command", "compact"])
async def test_a_failed_switch_back_is_tried_again_before_the_next_prompt(entry: str) -> None:
    chat = _Chat(model=A)
    # The prompt's terminal and its stream's close both try, and both fail.
    busy = RuntimeError("process busy")
    chat.handle.set_config_option.side_effect = [busy, busy, None]
    await chat.turn(*_moved())
    # Still on B, and saying so; nothing was dropped.
    assert chat.handle.served_model == B
    await chat.send(entry)
    assert chat.started_on == [A, A]
    assert chat.switches() == [A, A, A]
    assert chat.handle._model == A


@pytest.mark.asyncio
async def test_a_switch_back_that_keeps_failing_chains_to_the_first_model() -> None:
    chat = _Chat(model=A)
    # The terminal, the stream's close and the next prompt's start all fail.
    busy = RuntimeError("process busy")
    chat.handle.set_config_option.side_effect = [busy, busy, busy, None]
    await chat.turn(*_moved())
    await chat.turn(*_moved(B, C))
    assert chat.started_on == [A, B]
    assert chat.switches() == [A, A, A, A]
    assert chat.handle._model == A


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("pick", [A, ""], ids=["pinned", "unpinned"])
async def test_an_agent_switch_after_a_failed_switch_back_keeps_the_agents_model(
    engine: str, pick: str
) -> None:
    chat = _Chat(engine=engine, model=pick)
    busy = RuntimeError("process busy")
    if engine == "kas":
        chat.handle.set_config_option.side_effect = [busy, busy]
    else:
        chat.handle._send_awaited.side_effect = [busy, busy]
    await chat.turn(*_moved(engine=engine))
    # The agent's spec pins C; the handle judges that as the next prompt starts.
    await chat.switch_agent("reviewer", C)
    await chat.turn()
    # Only the two failed attempts: nothing switched the agent's model away.
    assert chat.switches() == [A, A]
    assert chat.handle._model == pick
    assert chat.handle._engine_fallback.promotion is None


@pytest.mark.asyncio
async def test_an_agent_switch_that_names_no_model_still_goes_back() -> None:
    chat = _Chat(model=A)
    busy = RuntimeError("process busy")
    chat.handle.set_config_option.side_effect = [busy, busy, None]
    await chat.turn(*_moved())
    # kiro-cli's agent/switched frame names no model: the session stays on B.
    await chat.switch_agent("reviewer", "")
    await chat.turn()
    assert chat.switches() == [A, A, A]
    assert chat.handle._engine_fallback.promotion is None


@pytest.mark.asyncio
async def test_a_native_command_after_the_refused_turn_names_the_chats_model() -> None:
    chat = _Chat(engine="v2", model=A)
    await chat.turn(*_moved(engine="v2"))
    assert read_turn_model(chat.provider) == B

    # commands/execute sends no prompt, so the session's prompt path starts no walk.
    async def _native(_command: str, **_kwargs: object) -> AsyncIterator[AcpEvent]:
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    chat.session.stream_command = _native  # type: ignore[method-assign]
    async for _ in chat.provider.stream_command("/agent"):
        pass
    assert chat.handle.served_model == A
    assert read_turn_model(chat.provider) == A


@pytest.mark.asyncio
@pytest.mark.parametrize("pick", [A, ""], ids=["pinned", "unpinned"])
async def test_the_turns_footer_names_the_model_that_answered_it(pick: str) -> None:
    chat = _Chat(model=pick)
    await chat.turn(*_moved())
    # Switched back, yet the refused turn's footer names the model that answered it.
    assert chat.handle.served_model == A
    assert read_turn_model(chat.provider) == B
    await chat.turn()
    assert read_turn_model(chat.provider) == A


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.parametrize("fresh", [False, True], ids=["same-conversation", "fresh-conversation"])
async def test_a_background_turn_is_billed_to_the_model_that_answered_it(fresh: bool) -> None:
    from kiro_crew import llm_helpers
    from kiro_crew.dashboard.handlers import usage as usage_mod

    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    sessions = SimpleNamespace(
        get_or_create=AsyncMock(return_value=(chat.provider, False, False)),
        release=MagicMock(),
        recycle_background=AsyncMock(),
    )

    async def _fresh_conversation(*_args: object) -> None:
        # What new_conversation commits: a new session, on the chat's own model.
        fresh_handle = AcpSessionHandle("sB", asyncio.Queue(), chat.session._runtime)
        fresh_handle._model = fresh_handle._resolved_model_id = A
        chat.session._handle = fresh_handle

    crew_log, persist = MagicMock(), AsyncMock()
    with (
        patch.object(llm_helpers, "_record_background_crew_log", crew_log),
        patch.object(llm_helpers, "_start_fresh_conversation", _fresh_conversation),
        patch.object(llm_helpers, "usage_has_billing", return_value=True),
        patch.object(usage_mod, "persist_token_record_async", persist),
    ):
        async with llm_helpers.background_turn(
            sessions,
            task="consolidation",
            agent="test-agent",
            crew_log_kind="memory_consolidation",
            session_key="_consolidate",
            fresh_conversation=fresh,
        ) as client:
            async for _ in client.stream("consolidate"):
                pass
    assert chat.switches() == [A]
    row = usage_mod._resolve_model(
        persist.await_args.args[1], persist.await_args.kwargs["model_source"]
    )
    assert (crew_log.call_args.kwargs["model"], row) == (B, B)


@pytest.mark.asyncio
async def test_a_turn_stopped_while_the_fallback_answered_still_goes_back() -> None:
    chat = _Chat(model=A)
    chat.stop_reason = STOP_REASON_CANCELLED
    await chat.turn(*_moved())
    assert chat.switches() == [A]


@pytest.mark.asyncio
async def test_a_prompt_its_caller_stops_reading_still_goes_back() -> None:
    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    async with aclosing(chat.provider.stream("hi")) as events:
        async for event in events:
            if event.kind == EVENT_MODEL_FALLBACK:
                break
    assert chat.switches() == [A]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["stream_command", "compact"])
async def test_every_prompt_the_provider_sends_goes_back(entry: str) -> None:
    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    await chat.send(entry)
    assert chat.switches() == [A]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["stream", "stream_command"])
async def test_a_teardown_that_raises_still_goes_back(entry: str) -> None:
    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    if entry == "stream":
        events = chat.provider.stream("hi")
    else:
        events = chat.provider.stream_command("/help")
    cancelled = AsyncMock(side_effect=asyncio.CancelledError)
    with patch("kiro_crew.providers.acp_turns.record_live_children_after_turn", cancelled):
        with pytest.raises(asyncio.CancelledError):
            async with aclosing(events):
                async for event in events:
                    if event.kind == EVENT_MODEL_FALLBACK:
                        break
    assert chat.switches() == [A]


@pytest.mark.asyncio
async def test_a_cancel_after_the_switch_lands_still_puts_the_owner_back() -> None:
    chat = _Chat(model="", served=A, inherited=A)
    chat.prompts.append(_moved())
    # The switch back lands, then the effort re-apply after it is cancelled.
    chat.provider.reapply_live_effort = AsyncMock(  # type: ignore[method-assign]
        side_effect=asyncio.CancelledError
    )
    cancelled = False
    try:
        async for _ in chat.provider.stream("hi"):
            pass
    except asyncio.CancelledError:
        cancelled = True
    assert chat.switches() == [A]
    assert (chat.handle._model, chat.handle.inherited_model) == ("", A)
    assert chat.handle._engine_fallback.promotion is None
    assert cancelled


@pytest.mark.asyncio
async def test_a_compaction_its_caller_cancels_still_goes_back() -> None:
    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    chat.during_prompt = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await chat.provider.compact()
    assert chat.switches() == [A]


@pytest.mark.asyncio
async def test_crews_own_fallback_still_returns_the_session_to_the_pin() -> None:
    # Crew's throttle fallback moved P to A; the engine then moved A to B. The
    # session goes back to Crew's candidate A, so Crew's restore finds its own
    # record intact and returns the session to P.
    chat = _Chat(model=A)
    setattr(chat.provider, TURN_FALLBACK_ATTR, (P, A))
    await chat.turn(*_moved())
    assert chat.switches() == [A]
    assert getattr(chat.provider, TURN_FALLBACK_ATTR) == (P, A)
    await probe_fallback_restore(chat.provider)
    assert chat.switches() == [A, P]
    assert getattr(chat.provider, TURN_FALLBACK_ATTR) is None


@pytest.mark.asyncio
async def test_a_cron_run_says_the_fallback_answered_for_this_turn() -> None:
    from kiro_crew.llm_helpers import stream_and_collect

    chat = _Chat(model=A)
    chat.prompts.append(_moved())
    text = await stream_and_collect(chat.provider, "nightly digest")
    out = annotate_model_fallback(text, chat.provider, stop_reason=STOP_REASON_END_TURN)
    assert out.startswith("⚠ model-a refused; answered by model-b for this turn.")
    assert "conversation's model" not in out
    assert chat.switches() == [A]


# ── what the chat shows ──────────────────────────────────────────────────────


@pytest.mark.parametrize("engine", ENGINES)
def test_the_transcript_line_never_names_the_fallback_as_the_chats_model(engine: str) -> None:
    walk = EngineFallbackWalk()
    for notice in _moved(engine=engine):
        walk.record(notice)
    assert walk.line("answered") == "model-a refused; answered by model-b for this turn."
    assert walk.line("cancelled") == "model-a refused; cancelled."
    assert walk.line("faulted") == "model-a refused. No model answered."


def test_a_promotion_moves_no_stored_pick_on_the_dashboard() -> None:
    from kiro_crew.dashboard.chat_turn import session_events

    slot = SimpleNamespace(model=A, _model_pick_gen=0, purge_chunks=MagicMock())
    client = SimpleNamespace(served_model=B, _explicit_pick_epoch=0, model_pin_refused="")
    turn = SimpleNamespace(
        state=MagicMock(),
        slot=slot,
        client=client,
        _engine_fallback_walk=EngineFallbackWalk(),
        has_assistant_text=False,
    )
    for notice in _moved():
        session_events._on_model_fallback(
            turn, SimpleNamespace(kind=EVENT_MODEL_FALLBACK, model_fallback=notice)
        )
    assert (slot.model, slot._model_pick_gen, client._explicit_pick_epoch) == (A, 0, 0)
    assert turn._engine_fallback_walk.line("answered") == (
        "model-a refused; answered by model-b for this turn."
    )

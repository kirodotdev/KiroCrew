"""A switch back kiro-cli's refusal fallback is still waiting for, on the real provider stack.

kiro-cli answers a refused prompt on the next model of its chain and keeps the session
there; Crew switches the session back when the prompt ends. These cover the cells where
that switch back has not landed yet, alone and under Crew's own throttle or refusal
fallback: Crew's turn-start restore, Crew's own swaps, the next prompt's footer and
usage row, its ``[ACTIVE MODEL]`` line, a cancel during the switch back, the
``model.route`` baseline a routed turn or a sub-agent start is priced against, and a
sub-agent run's own session on its parent's runtime, which no ``AcpProvider`` sends for.
Crew's own fallbacks once the switch back has landed are here too: its refusal retry and
throttle walk skip the model the prompt failed on.

``_WiredChat`` is ``test_engine_fallback_turn_scoped._Chat`` (a real ``AcpProvider``
over a real ``AcpSessionProvider`` and ``AcpSessionHandle`` on KAS's model wire) that
also records the model kiro-cli runs: a promotion moves it, and a model switch moves it
only when the switch lands.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from test_engine_fallback import _crew_fallback_slot
from test_engine_fallback_turn_scoped import A, B, _Chat, _moved

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    MODEL_CONFIG_ID,
    STOP_REASON_REFUSAL,
    AcpEvent,
)
from kiro_crew.context_assembly.sections import active_model_block
from kiro_crew.dashboard.handlers.usage import read_turn_model
from kiro_crew.llm_helpers import (
    TURN_FALLBACK_ATTR,
    FallbackState,
    advance_fallback_candidate,
    engine_attributed_model,
    probe_fallback_restore,
)
from kiro_crew.testing.wait import async_wait_until, await_until

# P the chat's own model, F Crew's fallback candidate, G the engine's target, C another.
P, F, G, C = "model-p", "model-f", "model-g", "model-c"


class _WiredChat(_Chat):
    """A KAS chat whose model wire is recorded; the next switches can be made to fail."""

    def __init__(self, *, model: str, served: str) -> None:
        super().__init__(engine="kas", model=model, served=served)
        self.handle._advertised_model_ids = lambda: ["auto", P, F, G, C]  # type: ignore[method-assign]
        #: The model kiro-cli runs.
        self.wire = served
        #: How many of the next model switches raise.
        self.fail = 0
        #: Whether the next model switch is cancelled before it lands.
        self.cancel_next = False
        #: The model each prompt ran on, as kiro-cli runs it, and the text it was sent.
        self.ran_on: list[str] = []
        self.messages: list[str] = []
        self.handle.set_config_option.side_effect = self._config  # type: ignore[attr-defined]

    async def _config(self, config_id: str, value: str) -> None:
        if config_id != MODEL_CONFIG_ID:
            return
        if self.cancel_next:
            self.cancel_next = False
            raise asyncio.CancelledError
        if self.fail:
            self.fail -= 1
            raise RuntimeError("process busy")
        self.wire = value

    def _stream_events(self, message: str, **_kwargs: object) -> AsyncIterator[AcpEvent]:
        self.messages.append(str(message))
        notices = self.prompts.pop(0) if self.prompts else []

        async def _events() -> AsyncIterator[AcpEvent]:
            tracker = self.handle._engine_fallback
            tracker.begin_prompt(self.handle)  # as the handle's own turn does
            self.started_on.append(self.handle.served_model)
            self.ran_on.append(self.wire)
            for notice in notices:
                if notice.promoted and notice.to_model:
                    self.wire = notice.to_model  # kiro-cli keeps the session there
            for event in tracker.events(self.handle, notices):
                yield event
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=self.stop_reason)

        return _events()

    def fields(self) -> tuple[str, str, str]:
        """The session's pick, the model it serves and the model kiro-cli runs."""
        return self.handle._model, self.handle.served_model, self.wire


async def _crew_fell_back_and_the_engine_moved(kind: str, *, to: str = G) -> _WiredChat:
    """Crew's fallback moved P to F; F refused and kiro-cli kept the session on *to*.

    Crew's swap goes through the provider's own ``set_model``, as Crew's walk does, so
    the session's pick names F. Both switch backs of the refused prompt (its terminal
    and its close) fail, so the move from F to *to* is still pending.
    """
    chat = _WiredChat(model=P, served=P)
    await chat.provider.set_model(F)
    if kind != "refusal":
        setattr(chat.provider, TURN_FALLBACK_ATTR, (P, F))
    chat.fail = 2
    await chat.turn(*_moved(F, to))
    assert chat.handle._engine_fallback.promotion == (F, to)
    assert chat.wire == to
    return chat


async def _crews_restore(kind: str, chat: _WiredChat, slot: SimpleNamespace) -> None:
    """Crew's restore at the next turn's start: dashboard throttle, dashboard refusal, marker."""
    from kiro_crew.dashboard import chat_runner as crew

    if kind == "throttle":
        await crew._probe_fallback_restore_for_slot(slot, chat.provider)
    elif kind == "refusal":
        await crew._restore_refusal_fallback(slot, chat.provider)
    else:
        await probe_fallback_restore(chat.provider)


def _crews_record(kind: str, chat: _WiredChat, slot: SimpleNamespace) -> object:
    if kind == "throttle":
        return (slot._active_fallback_model, slot._fallback_primary_model)
    if kind == "refusal":
        return (slot._refusal_fallback_primary, slot._refusal_fallback_candidate)
    return getattr(chat.provider, TURN_FALLBACK_ATTR)


_KEPT = {"throttle": (F, P), "refusal": (P, F), "marker": (P, F)}
_ENDED = {"throttle": ("", ""), "refusal": ("", ""), "marker": None}
KINDS = ["throttle", "refusal", "marker"]


# ── Crew's restore while the switch back is pending ─────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_crews_restore_that_lands_leaves_the_session_on_the_primary(kind: str) -> None:
    chat = await _crew_fell_back_and_the_engine_moved(kind)
    slot = _crew_fallback_slot(kind)
    await _crews_restore(kind, chat, slot)
    assert chat.fields() == (P, P, P)
    assert chat.handle._engine_fallback.promotion is None
    assert _crews_record(kind, chat, slot) == _ENDED[kind]
    # The next prompt runs P, and its footer and usage row name P.
    await chat.turn()
    assert chat.ran_on[-1] == P
    assert read_turn_model(chat.provider) == P
    assert chat.provider._effort_model == P


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_crews_restore_finding_the_engine_on_the_primary_switches_nothing(kind: str) -> None:
    # kiro-cli moved Crew's candidate F back onto P itself.
    chat = await _crew_fell_back_and_the_engine_moved(kind, to=P)
    slot = _crew_fallback_slot(kind)
    sent = len(chat.switches())
    await _crews_restore(kind, chat, slot)
    assert len(chat.switches()) == sent
    assert chat.fields() == (P, P, P)
    assert chat.handle._engine_fallback.promotion is None
    assert _crews_record(kind, chat, slot) == _ENDED[kind]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raises", "refused", "cancelled"])
@pytest.mark.parametrize("kind", KINDS)
async def test_crews_restore_that_does_not_land_leaves_both_records_for_the_switch_back(
    kind: str, failure: str
) -> None:
    chat = await _crew_fell_back_and_the_engine_moved(kind)
    slot = _crew_fallback_slot(kind)
    if failure == "raises":
        chat.fail = 1
    elif failure == "refused":
        # KAS's own model select leaves P out: the handle refuses it and returns.
        chat.handle._kas_served_ids = [F, G]
    else:
        chat.cancel_next = True
    if failure == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await _crews_restore(kind, chat, slot)
    else:
        await _crews_restore(kind, chat, slot)
    chat.handle._kas_served_ids = []
    # The session still runs G, says so, and keeps both records as they were.
    assert chat.fields() == (G, G, G)
    assert chat.handle._engine_fallback.promotion == (F, G)
    assert _crews_record(kind, chat, slot) == _KEPT[kind]
    # The next prompt's switch back returns the session to Crew's candidate first.
    await chat.turn()
    assert chat.ran_on[-1] == F
    assert chat.fields() == (F, F, F)
    # Crew's next restore then lands on its primary.
    await _crews_restore(kind, chat, slot)
    assert chat.fields() == (P, P, P)
    assert _crews_record(kind, chat, slot) == _ENDED[kind]


# ── Crew's own swap while the switch back is pending ────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [P, "auto"], ids=["pinned", "auto"])
async def test_crews_throttle_walk_on_a_pending_switch_back_restores_the_chats_model(
    own: str,
) -> None:
    chat = _WiredChat(model=own, served=own)
    chat.fail = 2  # the refused prompt's terminal and close switch backs fail
    await chat.turn(*_moved(own, G))
    fb = FallbackState((C,))
    assert await advance_fallback_candidate(chat.provider, fb, surface="dashboard") == C
    # Crew's record restores the chat's own model, not the engine's fallback.
    assert getattr(chat.provider, TURN_FALLBACK_ATTR) == (own, C)


@pytest.mark.asyncio
async def test_crews_refusal_swap_on_a_pending_switch_back_records_the_chats_model() -> None:
    from kiro_crew.dashboard import chat_runner as crew

    chat = _WiredChat(model=P, served=P)
    chat.fail = 2
    await chat.turn(*_moved(P, G))
    slot = _crew_fallback_slot("refusal")
    slot._refusal_fallback_primary = slot._refusal_fallback_candidate = ""
    assert await crew._refusal_fallback_swap(slot, chat.provider, C) is not None
    assert (slot._refusal_fallback_primary, slot._refusal_fallback_candidate) == (P, C)


# ── Crew's own fallback once the switch back has landed ─────────────────────


@pytest.mark.asyncio
async def test_crews_refusal_retry_skips_the_model_kiro_cli_ran_the_refused_prompt_on() -> None:
    from kiro_crew.dashboard import chat_runner as crew

    chat = _WiredChat(model=P, served=P)
    chat.stop_reason = STOP_REASON_REFUSAL  # kiro-cli's fallback refused too
    await chat.turn(*_moved(P, G))
    assert chat.wire == P
    slot = _crew_fallback_slot("refusal")
    slot._refusal_fallback_primary = slot._refusal_fallback_candidate = ""
    assert await crew._refusal_fallback_swap(slot, chat.provider, G) is None
    assert chat.wire == P


@pytest.mark.asyncio
async def test_crews_throttle_walk_skips_the_model_kiro_cli_ran_the_failed_prompt_on() -> None:
    chat = _WiredChat(model=P, served=P)
    await chat.turn(*_moved(P, G))
    assert chat.wire == P
    fb = FallbackState((G, C))
    assert await advance_fallback_candidate(chat.provider, fb, surface="dashboard") == C
    assert chat.wire == C


@pytest.mark.asyncio
async def test_a_throttle_walk_that_landed_on_the_chats_model_in_a_refusal_retry_stays_there() -> (
    None
):
    from kiro_crew.dashboard import chat_runner as crew

    chat = _WiredChat(model=P, served=P)
    await chat.provider.set_model(F)  # Crew's refusal swap: the retry runs on F
    await chat.provider.set_model(P)  # F was throttled and Crew's walk from F landed on P
    setattr(chat.provider, TURN_FALLBACK_ATTR, (F, P))
    slot = _crew_fallback_slot("refusal")  # Crew's refusal record (P, F)
    slot._active_fallback_model, slot._fallback_primary_model = P, F
    slot._fallback_slot_model, slot._fallback_candidate_idx = P, 0
    # The next turn's start runs the refusal restore, then the throttle restore.
    await crew._restore_refusal_fallback(slot, chat.provider)
    await crew._probe_fallback_restore_for_slot(slot, chat.provider)
    assert chat.fields() == (P, P, P)


# ── the prompt that runs on a pending switch back ───────────────────────────


@pytest.mark.asyncio
async def test_a_prompt_that_ran_on_a_pending_switch_back_names_the_model_that_answered() -> None:
    chat = _WiredChat(model=P, served=P)
    chat.fail = 3  # the terminal, the close and the next prompt's start all fail
    await chat.turn(*_moved(P, G))
    await chat.turn()  # no notice: kiro-cli runs the model it kept
    assert chat.ran_on == [P, G]
    assert chat.wire == P  # that prompt's own end switched back
    assert read_turn_model(chat.provider) == G
    assert engine_attributed_model(P, chat.provider) == G
    await chat.turn()
    assert read_turn_model(chat.provider) == P


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["throttle", "marker"])
async def test_a_prompt_on_a_pending_switch_back_under_crews_fallback_names_the_engines_model(
    kind: str,
) -> None:
    chat = await _crew_fell_back_and_the_engine_moved(kind)
    slot = _crew_fallback_slot(kind)
    chat.fail = 1  # Crew's primary is still unavailable
    await _crews_restore(kind, chat, slot)
    chat.fail = 1  # and the next prompt's switch back to Crew's candidate fails
    await chat.turn()
    assert chat.ran_on[-1] == G
    assert chat.wire == F  # that prompt's own end switched back to Crew's candidate
    assert chat.handle._engine_fallback.promotion is None
    assert _crews_record(kind, chat, slot) == _KEPT[kind]
    assert read_turn_model(chat.provider) == G
    assert engine_attributed_model(F, chat.provider) == G


# ── the prompt's [ACTIVE MODEL] line ────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_active_model_line_names_the_model_the_switch_back_put_the_prompt_on() -> None:
    from kiro_crew.llm_helpers import stream_and_collect

    chat = _WiredChat(model=P, served=P)
    chat.fail = 2  # the refused prompt's terminal and close switch backs fail
    await chat.turn(*_moved(P, G))
    # A cron run builds its prompt on the model the session reports serving now.
    assert chat.provider.served_model == G
    await stream_and_collect(chat.provider, active_model_block(G) + "nightly digest")
    # The switch back before the prompt put the session on P, and the prompt says so.
    assert chat.ran_on[-1] == P
    assert active_model_block(P) in chat.messages[-1]
    assert active_model_block(G) not in chat.messages[-1]


# ── a cancel during the switch back ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_cancel_during_the_switch_backs_effort_write_lets_it_finish() -> None:
    chat = _WiredChat(model=P, served=P)
    chat.provider._effort_per_model = {P: "max"}
    entered, release = asyncio.Event(), asyncio.Event()
    applied: list[str] = []

    async def _reapply(level: str) -> bool:
        entered.set()
        await await_until(release, what="the test's release of the effort write")
        applied.append(level)
        return True

    chat.provider.reapply_live_effort = _reapply  # type: ignore[method-assign]
    turn = asyncio.ensure_future(chat.turn(*_moved(P, G)))
    await await_until(entered, what="the switch back's effort write")
    # The turn is cancelled while the switch back writes the chat's effort.
    turn.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await await_until(turn, what="the cancelled turn")
    assert applied == ["max"]
    assert chat.wire == P
    assert chat.handle._engine_fallback.promotion is None
    assert chat.handle._model == P


@pytest.mark.asyncio
async def test_a_switch_back_still_running_when_the_cancels_wait_ends_finishes_by_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import llm_helpers

    # No wait at all, so the switch back always outlasts it.
    monkeypatch.setattr(llm_helpers, "_SWITCH_BACK_CANCEL_WAIT_SECS", 0.0)
    chat = _WiredChat(model=P, served=P)
    # The terminal's switch back fails; the one at the stream's close is held.
    chat.fail = 1
    entered, release = asyncio.Event(), asyncio.Event()
    wire = chat._config

    async def _held(config_id: str, value: str) -> None:
        if config_id == MODEL_CONFIG_ID and not chat.fail:
            entered.set()
            await await_until(release, what="the test's release of the switch back")
        await wire(config_id, value)

    chat.handle.set_config_option.side_effect = _held  # type: ignore[attr-defined]
    running_before = set(llm_helpers._SWITCHES_BACK)
    turn = asyncio.ensure_future(chat.turn(*_moved(P, G)))
    await await_until(entered, what="the switch back at the stream's close")
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(turn, what="the cancelled turn")
    # The cancel went on without the switch back, so the record and the fallback stand.
    assert chat.handle._engine_fallback.promotion == (P, G)
    assert chat.fields() == (G, G, G)
    running = set(llm_helpers._SWITCHES_BACK) - running_before
    assert len(running) == 1, "the cancel left no switch back running"
    (switch_back,) = running
    release.set()
    await await_until(switch_back, what="the switch back the cancel stopped waiting for")
    assert chat.fields() == (P, P, P)
    assert chat.handle._engine_fallback.promotion is None
    await async_wait_until(
        lambda: switch_back not in llm_helpers._SWITCHES_BACK,
        describe=lambda: "the finished switch back still held",
    )


@pytest.mark.asyncio
async def test_a_pick_of_the_model_kiro_cli_kept_ends_the_switch_back() -> None:
    from kiro_crew.acp.engine_fallback import keep_promotion_as_pick

    chat = _WiredChat(model=P, served=P)
    chat.fail = 2
    await chat.turn(*_moved(P, G))
    keep_promotion_as_pick(chat.provider, G)
    await chat.turn()
    assert chat.ran_on == [P, G]
    assert chat.fields() == (G, G, G)
    assert chat.handle._engine_fallback.promotion is None


def test_a_pick_of_another_model_leaves_the_switch_back_pending() -> None:
    from kiro_crew.acp.engine_fallback import EngineFallbackTracker, keep_promotion_as_pick

    owner = SimpleNamespace(_model=P, _resolved_model_id=P, inherited_model="")
    owner._engine_fallback = EngineFallbackTracker()
    owner._engine_fallback.apply(owner, [ModelFallbackNotice(P, G, "refused", promoted=True)])
    keep_promotion_as_pick(owner, C)
    assert owner._engine_fallback.promotion == (P, G)


# ── the dashboard turn and the dashboard pick ───────────────────────────────


@pytest.mark.asyncio
async def test_a_dashboard_turn_switches_back_before_it_routes_and_prompts(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chat_runner_coverage_helpers import _complete, _drive, _runner_state, _set_stream
    from chat_runner_coverage_helpers import _slot as _runner_slot

    from kiro_crew import llm_helpers
    from kiro_crew.dashboard import chat_runner

    state, client = _runner_state(tmp_path)
    slot = _runner_slot()
    order: list[object] = []

    async def _switch_back(_provider: object, *, surface: str, before_prompt: bool = False) -> None:
        order.append(("switch back", surface, before_prompt))

    async def _route(*_args: object, **_kwargs: object) -> None:
        order.append("route")

    monkeypatch.setattr(llm_helpers, "restore_engine_promotion", _switch_back)
    monkeypatch.setattr(chat_runner, "_jev_route_armed", lambda _slot: True)
    monkeypatch.setattr(chat_runner, "_route_model_for_turn", _route)
    _set_stream(client, [_complete()])
    stream = client.stream.side_effect

    def _prompt(*args: object, **kwargs: object) -> object:
        order.append("prompt")
        return stream(*args, **kwargs)

    client.stream.side_effect = _prompt
    await _drive(state, slot)
    # The route's baseline and the prompt's [ACTIVE MODEL] line read the model the
    # switch back put the session on.
    assert order[:3] == [("switch back", "dashboard", True), "route", "prompt"]


@pytest.mark.asyncio
async def test_a_dashboard_pick_of_the_model_kiro_cli_kept_ends_its_switch_back() -> None:
    from unittest.mock import MagicMock

    from aiohttp.test_utils import TestClient, TestServer
    from chat_slot_switch_atomicity_helpers import _MODEL_A, _MODEL_B, _make_app, _mock_state

    from kiro_crew import model_registry
    from kiro_crew.acp.engine_fallback import EngineFallbackTracker
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.providers.acp import AcpProvider

    own, kept = model_registry.to_acp_id(_MODEL_A), model_registry.to_acp_id(_MODEL_B)
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    # kiro-cli kept the session on the person's pick after a refusal, and the switch
    # back has not landed.
    session = SimpleNamespace(_model=kept, _resolved_model_id=kept, inherited_model="")
    session._engine_fallback = EngineFallbackTracker()
    session._engine_fallback.promotion = (own, kept)
    session._engine_fallback.promoted_from_state = (own, "", "")
    # The live switch fails, as the switch back did.
    session.set_model = AsyncMock(side_effect=RuntimeError("process busy"))
    provider = MagicMock(spec=AcpProvider)
    provider.is_claude_backend = False
    provider.client = provider._client = session
    # Idle for the pre-check and the live switch; a turn then slips in before the
    # reset, on a session that already serves the pick.
    provider.has_active_turn.side_effect = [False, False, True]
    provider.served_model = kept
    state = _mock_state(slot, provider=provider)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/test/model", json={"model": _MODEL_B})
        assert resp.status == 200
    assert slot.model == _MODEL_B
    # The pick ended the move, so no switch back undoes it.
    assert session._engine_fallback.promotion is None
    assert session._model == kept


# ── the model.route baseline while the switch back is pending ───────────────

# (the chat's pick, the model it serves, the model it goes back to, the route baseline)
OWNERS = [("", P, P, P), (P, P, P, P), ("auto", "auto", "auto", "")]
OWNER_IDS = ["unpinned", "pinned", "auto"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "served", "back", "baseline"), OWNERS, ids=OWNER_IDS)
async def test_routed_turns_after_a_failed_pre_route_retry_stay_on_the_chats_model(
    model: str, served: str, back: str, baseline: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.decisions.points import model_route
    from kiro_crew.llm_helpers import restore_engine_promotion

    chat = _WiredChat(model=model, served=served)
    slot = _ChatSlot("test")
    slot.jev_route = True
    # Every tier is unpinned, as shipped, so a routed turn goes back to its baseline.
    routed = AsyncMock(side_effect=lambda *_a, **_k: {"model_chosen": "", "tier": "simple"})
    monkeypatch.setattr(model_route, "routed_model", routed)
    monkeypatch.setattr(model_route, "rate_lookup", lambda _client: None)
    monkeypatch.setattr(model_route, "note_applied", lambda *_a: None)
    monkeypatch.setattr(model_route, "record_outcome", lambda *_a: None)

    async def _routed_turn() -> None:
        state = SimpleNamespace(conversation_log=None)
        await chat_runner._route_model_for_turn(state, slot, chat.provider, "q", "test", prompt="q")
        await chat.turn()

    # The refused prompt's terminal and close switch backs fail, then the next turn's
    # own retry before it routes.
    chat.fail = 3
    await chat.turn(*_moved(served, G))
    await restore_engine_promotion(chat.provider, surface="dashboard", before_prompt=True)
    assert chat.wire == G
    await _routed_turn()
    await _routed_turn()
    assert chat.ran_on[-2:] == [back, back]
    # Both turns were priced against the chat's own model, never the fallback.
    assert [c.kwargs["current_model"] for c in routed.await_args_list] == [baseline, baseline]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "served", "baseline"), [(m, s, b) for m, s, _, b in OWNERS], ids=OWNER_IDS
)
async def test_a_sub_agent_start_is_priced_against_the_model_the_switch_back_returns_to(
    model: str, served: str, baseline: str
) -> None:
    from kiro_crew.decisions.points import model_route

    chat = _WiredChat(model=model, served=served)
    chat.fail = 2
    await chat.turn(*_moved(served, G))
    assert chat.provider.served_model == G
    assert model_route.inherited_baseline(chat.provider) == baseline


# ── a run's own session on its parent's runtime ────────────────────────────────

ENGINES = ["kas", "v2"]


def _shared_run(engine: str) -> tuple[_Chat, list[str]]:
    """A sub-agent run's session on its parent's runtime, and the prompts it writes.

    Its provider is the ``AcpSessionProvider`` itself
    (``subagent_manager/run_start.py``), and the run sends every prompt through its
    ``stream``: the task, a stall nudge, a Stop hook's reason, a continue. The real
    ``stream`` and ``stream_events`` run over the handle's turn as ``_Chat`` scripts it.
    """
    chat = _Chat(engine=engine, model=A, served=A)
    del chat.session.stream_events
    written: list[str] = []

    def _turn(message: object, timeout: object = None, **_kwargs: object) -> AsyncIterator:
        written.append(str(message))
        return chat._stream_events(str(message))

    chat.session._stream_turn = _turn  # type: ignore[method-assign]
    return chat, written


async def _send(chat: _Chat, message: str) -> None:
    async for _ in chat.session.stream(message):
        pass


def _fail_next_switches(chat: _Chat, engine: str, count: int) -> None:
    busy = RuntimeError("process busy")
    if engine == "kas":
        chat.handle.set_config_option.side_effect = [busy] * count + [None]
    else:
        chat.handle._send_awaited.side_effect = [busy] * count + [7]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_shared_runs_next_prompt_starts_on_its_own_model(engine: str) -> None:
    chat, _written = _shared_run(engine)
    chat.prompts.append(_moved(A, B, engine=engine))
    await _send(chat, "the run's task")
    # Switched back as the prompt ended, before the run's next prompt.
    assert chat.switches() == [A]
    await _send(chat, "continue")
    assert chat.started_on == [A, A]
    assert chat.switches() == [A]
    # The refused prompt's usage row still names the model that answered it.
    chat.prompts.append(_moved(A, B, engine=engine))
    await _send(chat, "the next task")
    assert engine_attributed_model(A, chat.session) == B


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["stops-reading", "cancelled", "close-raises"])
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_shared_run_prompt_that_ends_early_still_goes_back(
    engine: str, ending: str
) -> None:
    chat, _written = _shared_run(engine)
    chat.prompts.append(_moved(A, B, engine=engine))
    if ending == "cancelled":
        chat.during_prompt = AsyncMock(side_effect=asyncio.CancelledError)
        with pytest.raises(asyncio.CancelledError):
            await _send(chat, "the run's task")
    else:
        if ending == "close-raises":
            turn = chat.session._stream_turn

            async def _teardown_raises(*args: object, **kwargs: object) -> AsyncIterator:
                try:
                    async for event in turn(*args, **kwargs):
                        yield event
                finally:
                    raise RuntimeError("teardown failed")

            chat.session._stream_turn = _teardown_raises  # type: ignore[method-assign]
        with pytest.raises(RuntimeError) if ending == "close-raises" else nullcontext():
            async with aclosing(chat.session.stream("the run's task")) as events:
                async for event in events:
                    if event.kind == EVENT_MODEL_FALLBACK:
                        break
    assert chat.switches() == [A]
    assert chat.handle._engine_fallback.promotion is None


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_shared_runs_failed_switch_back_is_tried_again_before_its_next_prompt(
    engine: str,
) -> None:
    chat, written = _shared_run(engine)
    _fail_next_switches(chat, engine, 2)  # the prompt's terminal and its close
    chat.prompts.append(_moved(A, B, engine=engine))
    await _send(chat, "the run's task")
    assert chat.handle.served_model == B
    # The run builds its next prompt on the model the session reports serving.
    await _send(chat, active_model_block(B) + "continue")
    assert chat.started_on == [A, A]
    assert chat.switches() == [A, A, A]
    assert active_model_block(A) in written[-1]
    assert active_model_block(B) not in written[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("gated", [False, True], ids=["stream_events", "prompt_gate"])
async def test_a_provider_above_the_session_switches_back_once_with_the_chats_effort(
    gated: bool,
) -> None:
    # An AcpProvider sends through the session's stream_events, which sends the prompt
    # and nothing else, so the switch back is the provider's own, effort included.
    chat, _written = _shared_run("kas")
    chat.provider._effort_per_model = {A: "max"}
    applied: list[str] = []

    async def _reapply(level: str) -> bool:
        applied.append(level)
        return True

    chat.provider.reapply_live_effort = _reapply  # type: ignore[method-assign]
    chat.prompts.append(_moved(A, B))
    kwargs = {"prompt_gate": lambda: None} if gated else {}
    async for _ in chat.provider.stream("hi", **kwargs):
        pass
    assert chat.switches() == [A]
    assert applied == ["max"]


# ── the session that replaces one whose switch back is pending ──────────────

# (the chat's pick, the model it serves, its inherited default, the model switches a
# fresh conversation sends its new session, and those a reload for an MCP change sends)
REPLACED = [
    ("", A, "", [], []),
    ("", A, A, [call(A, inherit=True)], []),
    ("auto", "auto", "", [], []),
    (A, A, "", [call(A)], [call(A)]),
]
REPLACED_IDS = ["unpinned", "inherited", "auto", "pinned"]
REPLACED_ARGS = ("model", "served", "inherited", "fresh_sends", "reload_sends")


async def _kept_on_the_fallback(engine: str, model: str, served: str, inherited: str) -> _Chat:
    """kiro-cli kept the chat on B, and both switch backs of the refused prompt failed."""
    chat = _Chat(engine=engine, model=model, served=served, inherited=inherited)
    _fail_next_switches(chat, engine, 2)
    await chat.turn(*_moved(served, B, engine=engine))
    assert (chat.handle._model, chat.handle.served_model) == (B, B)
    chat.session.reclaim = lambda: None  # type: ignore[method-assign]
    chat.session._rewatch_agent_turns = lambda: None  # type: ignore[method-assign]
    return chat


@pytest.mark.asyncio
@pytest.mark.parametrize(REPLACED_ARGS, REPLACED, ids=REPLACED_IDS)
@pytest.mark.parametrize("engine", ENGINES)
async def test_a_fresh_conversation_starts_on_the_chats_own_model_not_the_fallback(
    engine: str,
    model: str,
    served: str,
    inherited: str,
    fresh_sends: list[object],
    reload_sends: list[object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.acp import session_provider_new_conversation as fresh_conversation

    chat = await _kept_on_the_fallback(engine, model, served, inherited)
    fresh = MagicMock(session_id="sB", set_model=AsyncMock())
    chat.session._runtime.create_session = AsyncMock(return_value=fresh)
    chat.handle.destroy = AsyncMock()  # type: ignore[method-assign]
    monkeypatch.setattr(fresh_conversation, "teardown_confirmed", lambda *_a, **_k: True)
    await chat.session.new_conversation()
    assert chat.session._handle is fresh
    assert fresh.set_model.await_args_list == fresh_sends


@pytest.mark.asyncio
@pytest.mark.parametrize(REPLACED_ARGS, REPLACED, ids=REPLACED_IDS)
async def test_a_reload_for_an_mcp_change_re_applies_the_chats_own_pick_not_the_fallback(
    model: str,
    served: str,
    inherited: str,
    fresh_sends: list[object],
    reload_sends: list[object],
) -> None:
    chat = await _kept_on_the_fallback("kas", model, served, inherited)
    reloaded = SimpleNamespace(model="", set_model=AsyncMock(), mcp_session_report=MagicMock())
    runtime = chat.session._runtime
    runtime.evict_session = AsyncMock()
    runtime.load_session = AsyncMock(return_value=reloaded)
    runtime.keep_record_on_teardown = lambda _sid: nullcontext()
    chat.session.mark_mcp_config_changed()
    await chat.session.apply_pending_mcp_reinjection()
    assert chat.session._handle is reloaded
    assert reloaded.set_model.await_args_list == reload_sends


@pytest.mark.asyncio
@pytest.mark.parametrize(REPLACED_ARGS, REPLACED, ids=REPLACED_IDS)
async def test_a_reload_for_an_mcp_change_keeps_the_switch_back_for_the_next_prompt(
    model: str,
    served: str,
    inherited: str,
    fresh_sends: list[object],
    reload_sends: list[object],
) -> None:
    from kiro_crew.acp.session_handle import AcpSessionHandle

    chat = await _kept_on_the_fallback("kas", model, served, inherited)
    runtime = chat.session._runtime
    # The load reads kiro-cli's own record of the session, which names the fallback.
    reloaded = AcpSessionHandle(chat.handle.session_id, asyncio.Queue(), runtime)
    reloaded._resolved_model_id = B
    reloaded._advertised_model_ids = chat.handle._advertised_model_ids  # type: ignore[method-assign]
    reloaded.set_config_option = AsyncMock()  # type: ignore[method-assign]
    reloaded._send_awaited = AsyncMock(return_value=7)  # type: ignore[method-assign]
    reloaded._wait_for_response = AsyncMock()  # type: ignore[method-assign]
    runtime.evict_session = AsyncMock()
    runtime.load_session = AsyncMock(return_value=reloaded)
    runtime.keep_record_on_teardown = lambda _sid: nullcontext()
    chat.session.mark_mcp_config_changed()
    await chat.session.apply_pending_mcp_reinjection()
    chat.handle = reloaded
    await chat.turn()
    # The reloaded session goes back to the chat's own model, with the chat's own fields.
    assert chat.switches() == [served]
    assert reloaded._engine_fallback.promotion is None
    assert (reloaded._model, reloaded.inherited_model) == (model, inherited)

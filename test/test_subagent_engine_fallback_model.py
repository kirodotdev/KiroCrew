"""A sub-agent run that kiro-cli moved onto another model, end to end.

The run path is the real one (``SubagentManager.spawn`` -> ``_run`` ->
``_run_inner_impl``) with only the ACP session provider faked, as in
``test_subagent_stop_reason_consistency.py``. These pin that the run is
classified by its terminal, not by the promotion, and that the model the engine
ran is what the panel shows and what ``state.json`` keeps, on every ending.
The model is persisted when the engine's notice arrives, while the run is live.
A refusal hop's refused text leaves the delivered result unless nothing answered.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_stop_reason_helpers import (
    _complete,
    _done_event,
    _manager,
    _mock_sessions,
    _single_turn,
    _spawn_and_wait,
    _spy_events,
    _text,
    _wait_writers_landed,
)

import kiro_crew.subagent_persistence as sp
from kiro_crew.acp.types import (
    EVENT_MODEL_FALLBACK,
    EVENT_TOOL_CALL,
    STOP_CLASS_FAILED,
    STOP_CLASS_SUCCEEDED,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
)
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")


def _with_engine_walk(sessions: MagicMock, engine: str) -> None:
    """Give the fake session the walk an engine leaves after refusing model-a.

    The engine moved to model-b and promoted it. The provider is the object
    ``tracker_of`` finds the tracker on, exactly as on a real session handle.
    """
    from kiro_crew.acp.engine_fallback import (
        TRACKER_ATTR,
        EngineFallbackTracker,
        ModelFallbackNotice,
    )

    tracker = EngineFallbackTracker()
    owner = SimpleNamespace(_resolved_model_id="model-a", _model="model-a")
    tracker.apply(
        owner,
        [
            ModelFallbackNotice("model-a", "model-b", "refused", engine=engine),  # type: ignore[arg-type]
            ModelFallbackNotice(
                "model-a", "model-b", "refused", promoted=True, engine=engine  # type: ignore[arg-type]
            ),
        ],
    )
    setattr(sessions._provider, TRACKER_ATTR, tracker)


@pytest.mark.asyncio
async def test_a_v2_recovery_is_a_completed_run_served_by_the_target():
    # The ACP layer delivers a recovered V2 turn as end_turn (a V2 refusal hop
    # unfolds the refusal it moved off). The run completes, and the panel names
    # the model that answered rather than the one that refused.
    factory, _calls = _single_turn(STOP_REASON_END_TURN, chunks=("the answer",))
    sessions = _mock_sessions(factory)
    _with_engine_walk(sessions, "v2")
    mgr = _manager(sessions)
    events = _spy_events(mgr)
    info = await _spawn_and_wait(mgr)
    assert info.outcome == "completed" and info.error == ""
    assert info.stop_class == STOP_CLASS_SUCCEEDED and info.partial is False
    assert info.resolved_model == "model-b"
    done = _done_event(events)
    assert done["outcome"] == "completed" and done["model"] == "model-b"


@pytest.mark.asyncio
async def test_a_promotion_with_a_refusal_terminal_is_still_a_refused_run():
    # The promoted target refused too, so the terminal is refusal. A promotion is
    # not an answer (KAS pins at move time), and the chip still names the model
    # that ran last.
    factory, _calls = _single_turn(STOP_REASON_REFUSAL, chunks=("I can't help with that.",))
    sessions = _mock_sessions(factory)
    _with_engine_walk(sessions, "kas")
    mgr = _manager(sessions)
    events = _spy_events(mgr)
    info = await _spawn_and_wait(mgr)
    assert info.outcome != "completed"
    assert info.stop_class == STOP_CLASS_FAILED and info.partial is True
    assert info.resolved_model == "model-b"
    assert _done_event(events)["model"] == "model-b"


@pytest.mark.asyncio
async def test_a_runs_ending_and_last_usage_row_come_before_the_switch_back():
    # The switch back is the session's (AcpProvider's stream per prompt, a shared
    # run's teardown), never the run body's: the run claims its ending with no
    # await after the complete event, and its last row bills the model that ran
    # its last prompt, here the engine's fallback for both prompts of the run.
    from kiro_crew.acp.engine_fallback import (
        TRACKER_ATTR,
        EngineFallbackTracker,
        ModelFallbackNotice,
    )
    from kiro_crew.dashboard.handlers import usage as usage_mod

    notices = [
        ModelFallbackNotice("model-a", "model-b", "refused", engine="kas"),
        ModelFallbackNotice("model-a", "model-b", "refused", promoted=True, engine="kas"),
    ]
    calls: list[str] = []
    started_on: list[str] = []
    tracker = EngineFallbackTracker()

    def stream_factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            # Every prompt starts a new walk, as the session handle's prompt does.
            tracker.begin_prompt(provider)
            started_on.append(provider._resolved_model_id)
            if len(calls) == 1:
                for notice in tracker.apply(provider, list(notices)):
                    yield SimpleNamespace(
                        kind=EVENT_MODEL_FALLBACK, model_fallback=notice, runtime_global=False
                    )
                yield _text("Partial answer. ")
                raise _TransientError("backend hiccup")
            yield _text("the rest.")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    sessions = _mock_sessions(stream_factory)
    provider = sessions._provider
    provider._model = provider._resolved_model_id = "model-a"
    setattr(provider, TRACKER_ATTR, tracker)
    provider.set_model = AsyncMock()
    record = AsyncMock()
    with (
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
        patch.object(usage_mod, "persist_token_record_async", record),
    ):
        info = await _spawn_and_wait(_manager(sessions))
    assert calls[1] == _TRANSIENT_CONTINUE_MSG
    assert started_on == ["model-a", "model-b"]
    provider.set_model.assert_not_awaited()
    assert info.resolved_model == "model-b"
    billed = [c.args[1] for c in record.call_args_list]
    assert billed and billed[-1] == "model-b", billed


def _moved_then_switched_back(own: str, later: Callable[[Any], AsyncIterator[Any]]):
    """A run whose first prompt kiro-cli moves from model-a to model-b, then a transient
    error ends; *later* streams each prompt after it.

    The provider switches back as AcpProvider.stream does: before each prompt, at its
    terminal (*later*'s to make) and when its stream closes. Returns the sessions, the
    prompts sent and the model each one started on.
    """
    from kiro_crew.acp.engine_fallback import (
        TRACKER_ATTR,
        EngineFallbackTracker,
        ModelFallbackNotice,
    )
    from kiro_crew.llm_helpers import restore_engine_promotion, switch_back_before_prompt

    notices = [
        ModelFallbackNotice("model-a", "model-b", "refused", engine="kas"),
        ModelFallbackNotice("model-a", "model-b", "refused", promoted=True, engine="kas"),
    ]
    calls: list[str] = []
    started_on: list[str] = []
    tracker = EngineFallbackTracker()

    def stream_factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            await switch_back_before_prompt(provider, msg, surface="provider")
            try:
                tracker.begin_prompt(provider)
                started_on.append(provider._resolved_model_id)
                if len(calls) == 1:
                    for notice in tracker.apply(provider, list(notices)):
                        yield SimpleNamespace(
                            kind=EVENT_MODEL_FALLBACK, model_fallback=notice, runtime_global=False
                        )
                    yield _text("Partial answer. ")
                    raise _TransientError("backend hiccup")
                async for event in later(provider):
                    yield event
            finally:
                await restore_engine_promotion(provider, surface="provider")

        return _gen()

    sessions = _mock_sessions(stream_factory)
    provider = sessions._provider
    provider._model, provider._resolved_model_id = own, "model-a"
    type(provider).served_model = property(lambda self: self._model or self._resolved_model_id)
    setattr(provider, TRACKER_ATTR, tracker)

    async def _switch(model: str) -> None:
        provider._model = provider._resolved_model_id = model
        tracker.note_model_set()

    provider.set_model = AsyncMock(side_effect=_switch)
    return sessions, calls, started_on


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("own", "named"), [("model-a", "model-a"), ("auto", "")], ids=["pinned", "auto"]
)
async def test_a_runs_later_prompt_after_the_switch_back_names_the_runs_own_model(
    own: str, named: str
):
    # The run's second prompt runs on the run's own model, and the chip, the done
    # frame and the state record name it (an Auto run names no model, as its
    # session reads none).
    from kiro_crew.llm_helpers import restore_engine_promotion

    async def _answered(provider):
        yield _text("the rest.")
        await restore_engine_promotion(provider, surface="provider")
        yield _complete(STOP_REASON_END_TURN)

    sessions, calls, started_on = _moved_then_switched_back(own, _answered)
    mgr = _manager(sessions)
    events = _spy_events(mgr)
    with patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0):
        info = await _spawn_and_wait(mgr)
    assert calls[1] == _TRANSIENT_CONTINUE_MSG
    assert started_on == ["model-a", own]
    assert info.resolved_model == named
    assert _done_event(events)["model"] == named
    assert (sp.read_state(info.id) or {}).get("resolved_model") == named


class _BackendFailure(Exception):
    """An error no adapter calls transient: the run fails on it, with no retry."""


_LATER_TEXT = "Working on it. "


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ending", ["stopped_mid_prompt", "stopped_mid_frame", "failed", "turn_limit"]
)
async def test_a_run_that_ends_on_a_later_prompt_names_the_model_that_prompt_ran_on(
    ending: str,
):
    # None of these exits reaches the run's ending: a Stop while the later prompt
    # streams, a Stop while the run hands that prompt's text to its card, an error
    # the run does not retry, and its turn limit. The later prompt ran on model-a, so
    # the record and the done frame name it, not the first prompt's fallback.
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    started = asyncio.Event()
    hold = asyncio.Event()

    async def _later(provider):
        if ending == "failed":
            raise _BackendFailure("backend broke")
        if ending == "turn_limit":
            yield LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="echo 1",
                request_id=1,
                tool_name="execute_bash",
                is_shell=True,
                shell_classified=True,
                raw_params_trusted=True,
                raw_tool_params={"command": "echo 1"},
            )
        elif ending == "stopped_mid_frame":
            yield _text(_LATER_TEXT)
        else:
            started.set()
        await await_until(hold, what="the Stop that ends the later prompt")

    sessions, calls, started_on = _moved_then_switched_back("model-a", _later)
    mgr = _manager(sessions)
    events = _spy_events(mgr)
    if ending == "turn_limit":
        mgr._effective_turn_limit = MagicMock(return_value=0)  # type: ignore[method-assign]
    if ending == "stopped_mid_frame":
        spied = mgr._fire_event

        async def _held_frame(etype, info, extra=None):
            if etype == "subagent_chunk" and "Working" in str((extra or {}).get("text", "")):
                started.set()
                await await_until(hold, what="the Stop that ends the later prompt")
            await spied(etype, info, extra)

        mgr._fire_event = _held_frame  # type: ignore[method-assign]
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
    ):
        info = mgr.spawn("do work")
        assert info is not None
        run = mgr._tasks[info.id]
        if ending.startswith("stopped"):
            await await_until(started, what="the later prompt starting")
            assert await mgr.cancel(info.id) is True
        await await_until(
            asyncio.gather(run, return_exceptions=True), what=f"run {info.id} finishing"
        )
    hold.set()
    await _wait_writers_landed(mgr, info)
    assert calls[1] == _TRANSIENT_CONTINUE_MSG
    assert started_on == ["model-a", "model-a"]
    assert info.resolved_model == "model-a"
    assert (sp.read_state(info.id) or {}).get("resolved_model") == "model-a"
    assert _done_event(events)["model"] == "model-a"


@pytest.mark.asyncio
async def test_a_shared_run_goes_back_before_its_transcript_is_kept():
    # Every ending of a shared-runtime run (a turn limit, a cancel, an error)
    # passes through its teardown, and the transcript kept there is what a
    # continue loads, so it must not name the engine's fallback.
    from kiro_crew.acp.engine_fallback import (
        TRACKER_ATTR,
        EngineFallbackTracker,
        ModelFallbackNotice,
    )
    from kiro_crew.subagent import SubagentInfo

    steps: list[str] = []
    provider = SimpleNamespace(_model="model-a", _resolved_model_id="model-a")
    tracker = EngineFallbackTracker()
    notice = ModelFallbackNotice("model-a", "model-b", "refused", promoted=True, engine="kas")
    tracker.apply(provider, [notice])
    setattr(provider, TRACKER_ATTR, tracker)

    async def _switch(model: str) -> None:
        steps.append(f"switch {model}")
        provider._model = provider._resolved_model_id = model
        tracker.note_model_set()

    provider.set_model = AsyncMock(side_effect=_switch)
    provider.set_keep_transcript = MagicMock(side_effect=lambda keep: steps.append("keep"))
    provider.shutdown = AsyncMock(side_effect=lambda: steps.append("close"))
    info = SubagentInfo(id="shared-run", task="t", parent_session_key="dashboard:parent")
    info._session_sharing = True
    info._shared_provider = provider
    mgr = _manager(_mock_sessions(_single_turn(STOP_REASON_END_TURN)[0]))
    await mgr._teardown_run_session(info, "subagent:shared-run")
    assert steps == ["switch model-a", "keep", "close"]
    assert tracker.promotion is None


def _moved_turn(stop_reason: str):
    """A stream on which the engine's promotion notice arrives mid-run."""
    from kiro_crew.acp.engine_fallback import ModelFallbackNotice

    notice = ModelFallbackNotice("model-a", "model-b", "refused", promoted=True)

    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("the answer")
            yield SimpleNamespace(
                kind=EVENT_MODEL_FALLBACK, model_fallback=notice, runtime_global=False
            )
            yield _complete(stop_reason)

        return _gen()

    return stream_factory


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason, completed",
    [(STOP_REASON_END_TURN, True), (STOP_REASON_REFUSAL, False)],
    ids=["answered", "refused"],
)
async def test_the_engine_model_is_persisted_while_the_run_is_live(
    stop_reason: str, completed: bool
):
    # Written when the notice arrives, before any ending: a live run holds its
    # conversation, so no continue or release can land a `keep` that a later
    # whole-file write would roll back. Every ending, answered or not, has it.
    sessions = _mock_sessions(_moved_turn(stop_reason))
    _with_engine_walk(sessions, "kas")
    mgr = _manager(sessions)
    real_write = mgr._write_state_off_loop
    seen: list[tuple[bool, dict]] = []

    async def _spy(info, what, **fields):
        if what == "engine fallback model":
            seen.append((info.done or info._ending_claimed, fields))
        return await real_write(info, what, **fields)

    mgr._write_state_off_loop = _spy  # type: ignore[method-assign]
    info = await _spawn_and_wait(mgr)
    assert (info.outcome == "completed") is completed
    assert info.resolved_model == "model-b"
    assert seen == [(False, {"resolved_model": "model-b"})]


_REFUSED = "I can't help with that."


def _refusal_hop_turn(*after):
    """The refused model's text, the V2 refusal hop, then *after* (the wire order of
    ``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``)."""
    from kiro_crew.acp.engine_fallback import ModelFallbackNotice

    hop = ModelFallbackNotice("model-a", "model-b", "refused", engine="v2")

    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            yield _text(_REFUSED)
            yield SimpleNamespace(
                kind=EVENT_MODEL_FALLBACK, model_fallback=hop, runtime_global=False
            )
            for event in after:
                yield event

        return _gen()

    return stream_factory


@pytest.mark.asyncio
async def test_a_refusal_hop_drops_the_refused_text_from_the_result():
    # The text before the hop is the refused model's, not the run's answer: the
    # parent receives the fallback's answer alone, as the dashboard and Slack show.
    sessions = _mock_sessions(
        _refusal_hop_turn(_text("Here is the answer."), _complete(STOP_REASON_END_TURN))
    )
    info = await _spawn_and_wait(_manager(sessions))
    assert info.outcome == "completed"
    assert "Here is the answer." in info.result
    assert _REFUSED not in info.result


@pytest.mark.asyncio
async def test_a_refusal_the_fallback_did_not_recover_keeps_the_providers_words():
    sessions = _mock_sessions(_refusal_hop_turn(_complete(STOP_REASON_REFUSAL)))
    info = await _spawn_and_wait(_manager(sessions))
    assert info.outcome != "completed"
    assert _REFUSED in info.result
    # What spawn_status reads for a done run, which the hop had cut.
    assert (sp._agent_dir(info.id) / "result.txt").read_text(encoding="utf-8") == _REFUSED


class _TransientError(Exception):
    """Duck-typed AcpError carrying the structured transient verdict. No adapter
    classifies it as a dependency condition, so it takes the in-turn continue."""

    transient = True


@pytest.mark.asyncio
async def test_a_refusal_hop_on_a_continue_prompt_keeps_the_preserved_partial():
    # The continue after a post-token transient error is refused, then the hop: only
    # the continue's refused text leaves, never the partial the continue preserved.
    from kiro_crew.acp.engine_fallback import ModelFallbackNotice

    hop = ModelFallbackNotice("model-a", "model-b", "refused", engine="v2")
    calls: list[str] = []

    def stream_factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) == 1:
                yield _text("Partial answer. ")
                raise _TransientError("backend hiccup")
            yield _text(_REFUSED)
            yield SimpleNamespace(
                kind=EVENT_MODEL_FALLBACK, model_fallback=hop, runtime_global=False
            )
            yield _text("the rest.")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    mgr = _manager(_mock_sessions(stream_factory))
    with patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0):
        info = await _spawn_and_wait(mgr)
    assert calls[1] == _TRANSIENT_CONTINUE_MSG
    assert info.outcome == "completed"
    assert "Partial answer." in info.result and "the rest." in info.result
    assert _REFUSED not in info.result


def _tool_call() -> SimpleNamespace:
    return SimpleNamespace(
        kind=EVENT_TOOL_CALL,
        title="read",
        tool_kind="read",
        tool_call_id="t1",
        tool_input="{}",
        text="",
        runtime_global=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after_hop, stop_reason",
    [
        # The fallback wrote, called a tool, then its next call was refused bare.
        ((_text("Let me check the file."), _tool_call()), STOP_REASON_REFUSAL),
        # The fallback answered with tool work alone.
        ((_tool_call(),), STOP_REASON_END_TURN),
    ],
    ids=["answered_then_refused", "tool_only_answer"],
)
async def test_a_refusal_hop_the_fallback_answered_does_not_put_the_refused_text_back(
    after_hop: tuple, stop_reason: str
):
    sessions = _mock_sessions(_refusal_hop_turn(*after_hop, _complete(stop_reason)))
    info = await _spawn_and_wait(_manager(sessions))
    assert _REFUSED not in info.result

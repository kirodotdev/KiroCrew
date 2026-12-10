"""A sub-agent's continue that a throttle or capacity error refuses before any event.

The run streamed text and a tool call, a throttle ended that prompt, and the run
parked on its dependency scope. The continue sent after the wake is refused before
the stream delivers anything, so it waits on the scope again and is sent again
instead of ending the run. The errors come from the real frame-to-``AcpError`` path. Helpers
are the run-loop integration suite's: a real manager, store and coordinator, with a
millisecond backoff.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_runloop_integration import (
    _complete,
    _fast_coordinator,
    _mock_sessions,
    _ready_manager,
    _spy_events,
    _text,
)

from kiro_crew.acp.transport_errors import AcpError, _raise_acp_error
from kiro_crew.acp.types import EVENT_SUBAGENT_LIST, STOP_REASON_END_TURN
from kiro_crew.providers.base import EVENT_THINKING_CHUNK, EVENT_TOOL_CALL
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG, TRANSIENT_RETRIES
from kiro_crew.taskq import dependency as dep_mod
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")


@pytest.fixture(autouse=True)
def _no_registered_coordinator():
    """``_fast_coordinator`` registers its coordinator process-wide; no test keeps it."""
    dep_mod.register_coordinator(None)
    yield
    dep_mod.register_coordinator(None)


FRAMES = {
    # Kiro's per-user request limit, as KAS sends it.
    "kiro-user-limit": {
        "code": -32000,
        "message": "You're sending requests faster than your rate limit allows. Wait a "
        "moment before trying again, or run fewer sessions at the same time.",
        "data": {"errorType": "ClientThrottleError", "retryErrorType": "THROTTLING"},
    },
    "provider-throttle": {
        "code": -32603,
        "message": "Internal error",
        "data": "ThrottlingException: Too many requests, please wait before trying again.",
    },
    "model-unavailable": {
        "code": -32603,
        "message": "Internal error",
        "data": "The model you've selected is temporarily unavailable. Please use "
        "'/model' to select a different model and try again.",
    },
    "server-error": {
        "code": -32603,
        "message": "Internal error",
        "data": "HTTP 503 Service Unavailable",
    },
}


def _error(frame: str) -> AcpError:
    try:
        _raise_acp_error(FRAMES[frame], backend="kas")
    except AcpError as exc:
        return exc
    raise AssertionError("no error raised")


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


def _co_tenant_roster() -> SimpleNamespace:
    """A roster the shared runtime fanned out to every session on it."""
    return SimpleNamespace(kind=EVENT_SUBAGENT_LIST, subagents=[], text="", runtime_global=True)


def _thought() -> SimpleNamespace:
    return SimpleNamespace(kind=EVENT_THINKING_CHUNK, text="Planning.", runtime_global=False)


def _script(frame: str, refusals: int, *, continue_event=None, then_fails=False):
    """The task streams text and a tool call, then *frame* ends it; then *refusals*
    continues are refused the same way, each after *continue_event* when given. The
    next prompt finishes, or with *then_fails* streams text and hits *frame* again."""
    calls: list[str] = []

    def factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) == 1:
                yield _text("Reading the repository. ")
                yield _tool_call()
                raise _error(frame)
            if len(calls) <= 1 + refusals:
                if continue_event is not None:
                    yield continue_event()
                raise _error(frame)
            yield _text("Done.")
            if then_fails:
                raise _error(frame)
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    return calls, factory


async def _drive(
    factory,
    *,
    chain=(),
    advertised=None,
    max_attempts=None,
    unheld_later=False,
    stop_hook=None,
    **spawn_kw,
):
    """Run one sub-agent to its end; returns the run, its parks and whether a row exists.

    *advertised* is the model ids the provider lists, *max_attempts* the scope's
    attempts cap. With *unheld_later* the coordinator holds only the first park.
    *stop_hook* stands in for ``child_stop_continuation``.
    """
    sessions = _mock_sessions(factory)
    if advertised is not None:
        sessions._provider.available_models = MagicMock(
            return_value=[{"modelId": m} for m in advertised]
        )
    mgr = await _ready_manager(sessions)
    _fast_coordinator(mgr, **({} if max_attempts is None else {"max_attempts": max_attempts}))
    events = _spy_events(mgr)
    if unheld_later:
        real_yield = mgr._yield_for_dependency
        holds: list[object] = []

        async def _yield(info, signal):
            holds.append(signal)
            return await real_yield(info, signal) if len(holds) == 1 else None

        mgr._yield_for_dependency = _yield
    if stop_hook is not None:
        mgr.hook_store = MagicMock()
        mgr.hook_store.fire = AsyncMock()
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.configured_fallback_chain", return_value=chain),
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
        patch(
            "kiro_crew.subagent_manager.stop_hooks.child_stop_continuation",
            stop_hook or AsyncMock(return_value=None),
        ),
    ):
        info = mgr.spawn("review the repository", **spawn_kw)
        await await_until(mgr._tasks[info.id], what="the run ends")
    parks = [k for k, _ in events].count("subagent_waiting")
    return info, parks, mgr._admission.taskq_store().get(info.id) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["persistent", "temporary"])
@pytest.mark.parametrize(
    "frame, chain",
    [
        ("kiro-user-limit", ()),
        ("kiro-user-limit", ("auto",)),
        ("provider-throttle", ()),
        ("model-unavailable", ()),
    ],
    ids=["user-limit", "user-limit-default-chain", "provider-throttle", "model-unavailable"],
)
async def test_a_refused_continue_waits_on_the_scope_again(frame, chain, memory_mode):
    """No fallback takes the error, so the continue is sent again after a second park."""
    calls, factory = _script(frame, 1)
    kw = {} if memory_mode == "persistent" else {"_memory_mode": memory_mode}
    info, parks, has_row = await _drive(factory, chain=chain, **kw)

    assert (info.outcome, parks) == ("completed", 2), info.error
    assert has_row is (memory_mode == "persistent")
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG, _TRANSIENT_CONTINUE_MSG]
    assert "Reading the repository." in info.result and "Done." in info.result


@pytest.mark.asyncio
async def test_refused_continues_end_the_run_after_the_retry_budget():
    """A continue refused every time is sent at most TRANSIENT_RETRIES more times."""
    calls, factory = _script("kiro-user-limit", TRANSIENT_RETRIES + 1)
    info, parks, _ = await _drive(factory)

    assert (info.outcome, parks) == ("failed", 1 + TRANSIENT_RETRIES)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG] * (1 + TRANSIENT_RETRIES)
    assert "throttling requests" in info.error


@pytest.mark.asyncio
async def test_a_refused_continue_the_coordinator_cannot_hold_ends_the_run():
    """No second wait, so the spent continue stands: no retry inside the turn."""
    calls, factory = _script("kiro-user-limit", 1)
    info, parks, _ = await _drive(factory, unheld_later=True)

    assert (info.outcome, parks) == ("failed", 1)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [lambda: _text("Still reading. "), _tool_call, _thought, lambda: _text("(")],
    ids=["text", "tool", "thought", "text-drop-echo-holds"],
)
async def test_a_continue_that_streamed_before_the_throttle_still_ends_the_run(event):
    """The continue ran, so the one continue is spent and the throttle ends the run."""
    calls, factory = _script("kiro-user-limit", 1, continue_event=event)
    info, parks, _ = await _drive(factory)

    assert (info.outcome, parks) == ("failed", 1)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG]
    assert "throttling requests" in info.error


@pytest.mark.asyncio
async def test_a_co_tenant_frame_does_not_count_as_the_continues_output():
    """A frame another session's turn fanned out is not this continue's: it waits again."""
    calls, factory = _script("kiro-user-limit", 1, continue_event=_co_tenant_roster)
    info, parks, _ = await _drive(factory)

    assert (info.outcome, parks) == ("completed", 2), info.error
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG, _TRANSIENT_CONTINUE_MSG]


@pytest.mark.asyncio
async def test_a_continue_refused_by_a_server_error_still_ends_the_run():
    """A 5xx is neither a throttle nor a capacity refusal: the one continue is spent."""
    calls, factory = _script("server-error", 1)
    info, parks, _ = await _drive(factory)

    assert (info.outcome, parks) == ("failed", 1)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG]


@pytest.mark.asyncio
async def test_a_refused_stop_hook_prompt_after_the_continue_still_ends_the_run():
    """Only the continue is sent again: a Stop hook's prompt refused after the one
    continue ends the run."""
    calls: list[str] = []

    def factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) == 1:
                yield _text("Reading the repository. ")
                raise _error("kiro-user-limit")
            if len(calls) == 2:
                yield _text("Done.")
                yield _complete(STOP_REASON_END_TURN)
                return
            raise _error("kiro-user-limit")

        return _gen()

    hook = AsyncMock(side_effect=["Run the tests too.", None, None, None])
    info, parks, _ = await _drive(factory, stop_hook=hook)

    assert (info.outcome, parks) == ("failed", 1)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG, "Run the tests too."]


@pytest.mark.asyncio
async def test_a_re_sent_continue_that_streams_and_then_throttles_ends_the_run():
    """The re-sent continue ran, so its throttle keeps the one-shot rule."""
    calls, factory = _script("kiro-user-limit", 1, then_fails=True)
    info, parks, _ = await _drive(factory)

    assert (info.outcome, parks) == ("failed", 2)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG, _TRANSIENT_CONTINUE_MSG]


@pytest.mark.asyncio
async def test_a_chain_with_no_usable_candidate_still_waits_again():
    """No candidate in the chain is advertised, so none is applied: the refused
    continue waits on the scope again (a second park), as with no chain."""
    calls, factory = _script("provider-throttle", 1)
    info, parks, _ = await _drive(factory, chain=("fb-1",), advertised=["other-model"])

    assert (info.outcome, parks) == ("completed", 2), info.error
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG, _TRANSIENT_CONTINUE_MSG]


@pytest.mark.asyncio
async def test_a_wait_the_scope_gives_up_ends_the_run():
    """The second wait spends the scope's last attempt: the scope fails the run."""
    calls, factory = _script("kiro-user-limit", 1)
    info, parks, _ = await _drive(factory, max_attempts=1)

    assert (info.outcome, parks) == ("failed", 1)
    assert calls[1:] == [_TRANSIENT_CONTINUE_MSG]

"""A sub-agent whose session names its served model only after the spawn-time read.

A KAS start goes on when its pin's write is still unanswered at the start's
deadline (``kas_start_pin``), so the spawn-time read names the engine default
while the engine runs the pin once its late answer lands. The run path is the
real one (``SubagentManager.spawn`` -> ``_run`` -> ``_run_inner_impl``) with only
the session provider faked: the record, ``state.json`` and the completion must
name the model that answered, and the completion must not report a different
model for a run the pin served.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from subagent_stop_reason_helpers import (
    _await_run,
    _complete,
    _done_event,
    _manager,
    _mock_sessions,
    _spy_events,
    _text,
    _wait_writers_landed,
)

import kiro_crew.subagent_persistence as sp
from kiro_crew.acp.types import STOP_REASON_END_TURN

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_PIN = "gpt-5.6-sol"
_ENGINE_DEFAULT = "claude-opus-5.5"


def _late_pin_sessions(served_at_first_chunk: str):
    """A session that serves *served_at_first_chunk* by the time its first text arrives."""
    holder: dict = {}

    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            # The pin's late answer lands before the engine answers the prompt.
            holder["provider"].served_model = served_at_first_chunk
            yield _text("the answer")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    sessions = _mock_sessions(stream_factory)
    sessions._provider.served_model = _ENGINE_DEFAULT
    sessions._provider.context_used_tokens = lambda: 0
    sessions._provider.context_window_tokens = lambda: 0
    holder["provider"] = sessions._provider
    return sessions


async def _spawn_pinned(mgr):
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("review", model=_PIN)
        assert info is not None
        await _await_run(mgr, info)
    await _wait_writers_landed(mgr, info)
    return info


@pytest.mark.asyncio
async def test_a_pin_answered_after_the_spawn_read_is_the_recorded_model():
    mgr = _manager(_late_pin_sessions(_PIN))
    events = _spy_events(mgr)
    info = await _spawn_pinned(mgr)
    assert info.outcome == "completed"
    assert info.resolved_model == _PIN
    assert sp.read_state(info.id)["resolved_model"] == _PIN
    assert info.served_model_downgrade == ""
    assert _done_event(events)["model"] == _PIN


@pytest.mark.asyncio
async def test_a_served_model_still_unknown_at_the_first_chunk_is_read_again():
    holder: dict = {}

    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("first ")
            holder["provider"].served_model = _PIN
            yield _text("second")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    sessions = _mock_sessions(stream_factory)
    sessions._provider.served_model = ""
    sessions._provider.context_used_tokens = lambda: 0
    sessions._provider.context_window_tokens = lambda: 0
    holder["provider"] = sessions._provider
    info = await _spawn_pinned(_manager(sessions))
    assert info.resolved_model == _PIN
    assert sp.read_state(info.id)["resolved_model"] == _PIN


@pytest.mark.asyncio
async def test_a_pin_the_session_never_took_is_still_reported():
    mgr = _manager(_late_pin_sessions(_ENGINE_DEFAULT))
    info = await _spawn_pinned(mgr)
    assert info.resolved_model == _ENGINE_DEFAULT
    assert sp.read_state(info.id)["resolved_model"] == _ENGINE_DEFAULT
    assert info.served_model_downgrade == f"model {_ENGINE_DEFAULT} (asked for {_PIN})"

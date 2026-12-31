"""A sub-agent served by a fallback model says so wherever its result is read.

A run that a throttle moved onto ``agent.fallback_model`` (or that the engine
moved onto another model inside its prompt) prefixes its delivered result with
the fallback line (``annotate_model_fallback``): "⚠️ Model 'a' throttled; this
run was served by fallback 'b'." Two copies carry it: ``info.result``, which the
completion event delivers, and ``result.txt``, which a claimed completed ending
rewrites whole. ``result.txt`` is what ``GET /api/spawn/{id}`` returns for a done
run: the result ``spawn_status`` shows and the member text ``spawn_sub_agents``
inlines, after which that child's completion event is never injected. Without
the line there, a Bot that collects its children with ``spawn_sub_agents`` is
never told a fallback model wrote the answer.

The run tests drive the real ``SubagentManager`` path with only the ACP session
provider faked (the seam ``test_subagent_empty_turn_after_work`` uses), and
read the result back through the real ``api_spawn_status`` handler.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from idle_tab_drain_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _idle_tab_drains_head_as_turn,
)
from subagent_stop_reason_helpers import (
    _complete,
    _manager,
    _mock_sessions,
    _spawn_and_wait,
    _text,
)
from subagent_turn_resilience_helpers import _TransientError

import kiro_crew.subagent_persistence as sp
from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.context_management import COMPLETION_KEEP_DEFAULT_CHARS, RESULT_FILE_MAX_BYTES
from kiro_crew.llm_helpers import TURN_FALLBACK_ATTR
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_LINE = "⚠️ Model 'model-a' throttled; this run was served by fallback 'model-b'."


def _answer(*chunks: str):
    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            for chunk in chunks:
                yield _text(chunk)
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    return stream_factory


async def _run(*chunks: str, fallback: tuple[str, str] | None) -> SubagentInfo:
    sessions = _mock_sessions(_answer(*chunks))
    if fallback is not None:
        setattr(sessions._provider, TURN_FALLBACK_ATTR, fallback)
    return await _spawn_and_wait(_manager(sessions))


async def _status(info: SubagentInfo) -> dict[str, Any]:
    """``GET /api/spawn/{id}``: what ``spawn_status`` and ``spawn_sub_agents`` read."""
    from kiro_crew.dashboard.messaging_api.run_views import api_spawn_status

    state = MagicMock()
    state.subagents.get = MagicMock(return_value=info)
    request = MagicMock()
    request.app = {"state": state}
    request.match_info = {"agent_id": info.id}
    request.query = {}
    return json.loads((await api_spawn_status(request)).body)


def _result_file(info: SubagentInfo) -> str:
    return (sp._agent_dir(info.id) / "result.txt").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_the_status_read_of_a_fallback_run_names_the_fallback():
    info = await _run("The build passes.", fallback=("model-a", "model-b"))
    assert info.outcome == "completed"
    # The completion event's copy already says it.
    assert info.result == f"{_LINE}\n\nThe build passes."
    # The copy spawn_status and spawn_sub_agents read says it too.
    data = await _status(info)
    assert data["result"].count(_LINE) == 1
    assert data["result"] == f"{_LINE}\n\nThe build passes."
    assert _result_file(info).startswith(_LINE)


@pytest.mark.asyncio
async def test_a_long_fallback_answer_keeps_its_whole_text_under_the_line():
    """The file is the whole answer: the line goes on top, nothing is cut."""
    body = "x" * (2 * COMPLETION_KEEP_DEFAULT_CHARS)
    assert len(body) < RESULT_FILE_MAX_BYTES
    info = await _run(body, fallback=("model-a", "model-b"))
    assert info.result_truncated
    assert _result_file(info) == f"{_LINE}\n\n{body}"


@pytest.mark.asyncio
async def test_a_run_on_its_own_model_reads_back_unchanged():
    info = await _run("The build passes.", fallback=None)
    data = await _status(info)
    assert data["result"] == "The build passes."
    assert "fallback" not in _result_file(info)


@pytest.mark.asyncio
async def test_a_fallback_partial_kept_after_a_generate_failure_names_the_fallback():
    """That ending is not claimed, so result.txt keeps its stream and the line is appended."""

    def stream_factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("The build passes.")
            raise _TransientError("The model failed to generate a response (transient error).")

        return _gen()

    sessions = _mock_sessions(stream_factory)
    setattr(sessions._provider, TURN_FALLBACK_ATTR, ("model-a", "model-b"))
    with patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0):
        info = await _spawn_and_wait(_manager(sessions))
    assert info.outcome == "completed" and info.partial is True
    assert _LINE in info.result
    data = await _status(info)
    assert data["result"].count(_LINE) == 1
    assert data["result"].startswith("The build passes.")

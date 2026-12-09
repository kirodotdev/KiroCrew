"""Fuzz: wrong-typed fields in known methods must never mark the shared runtime dead."""

from __future__ import annotations

import itertools

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp import types as T

_METHODS = sorted(
    {v for k, v in vars(T).items() if k.startswith("METHOD_") and isinstance(v, str)}
    | {
        "_kiro/configuration/state",
        "_kiro/customAgent/config_error",
        "_kiro.dev/mcp/server_initialized",
    }
)
_KEYS = [
    "update",
    "options",
    "toolCall",
    "servers",
    "status",
    "summary",
    "agentName",
    "subagents",
    "sessions",
    "models",
    "name",
    "serverName",
    "url",
    "message",
    "mode",
    "model",
    "stopReason",
    "content",
    "title",
    "_meta",
    "agent",
    "configOptions",
    "availableModels",
    "parentSessionId",
    "sessionId",
    "childSessionId",
    "requestId",
    "meteringUsage",
    "contextUsagePercentage",
]
_WEIRD = [5, -1, 1.5, True, "x", [1], [[]], {"a": [1]}, [{"a": 1}], {"": None}, float("nan")]


def _frames(method: str):
    for key, weird in itertools.product(_KEYS, _WEIRD):
        for sid in ("sA", "unknown", None):
            params = {} if sid is None else {"sessionId": sid}
            params[key] = weird
            yield {"method": method, "params": params}
            yield {"method": method, "id": 5, "params": params}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["", "claude", "codex", "deepseek", "goose", "kas"])
@pytest.mark.parametrize("method", _METHODS)
async def test_wrong_typed_fields_do_not_kill_reader(method, backend):
    rt, reader, _ = _make_runtime()
    rt._acp_backend = backend
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        for i, frame in enumerate(_frames(method)):
            _feed(reader, frame)
            if rt._dead:
                pytest.fail(f"runtime dead after {frame!r}")
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA", "marker": 1}})
        for _ in range(100000):
            msg = await _next(q["sA"])
            if msg is None:
                break
            if isinstance(msg.params, dict) and msg.params.get("marker") == 1:
                break
        assert not rt._dead, getattr(rt, "_dead_reason", None) or rt.__dict__.get("_death_reason")
    finally:
        await _stop_reader(task)

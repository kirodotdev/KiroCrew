"""One malformed frame must not mark the shared runtime dead (the other sessions ride on it)."""

from __future__ import annotations

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

_FRAMES = [
    pytest.param({"method": "session/update", "params": {"sessionId": [1]}}, id="sid-list"),
    pytest.param({"method": "session/update", "params": {"sessionId": {"a": 1}}}, id="sid-dict"),
    pytest.param({"method": "session/update", "params": {"sessionId": 7}}, id="sid-int"),
    pytest.param({"method": ["x"], "params": {"sessionId": "sA"}}, id="method-list"),
    pytest.param({"method": {"a": 1}, "params": {}}, id="method-dict-nosid"),
    pytest.param({"method": 5, "params": {"sessionId": "sA"}}, id="method-int"),
    pytest.param({"id": [1], "result": {}}, id="resp-id-list"),
    pytest.param({"id": {"a": 1}, "result": {}}, id="resp-id-dict"),
    pytest.param(
        {"id": [1], "method": "session/request_permission", "params": {}}, id="req-id-list"
    ),
    pytest.param({"id": {"a": 1}, "method": "x", "params": {}}, id="req-id-dict"),
    pytest.param({"id": 1.5, "result": {}}, id="resp-id-float"),
    pytest.param({"id": 10**400, "result": {}}, id="resp-id-bignum"),
    pytest.param({"id": "x", "error": 5}, id="error-int"),
    pytest.param({"id": 3, "error": "boom"}, id="error-str"),
    pytest.param(
        {"method": "session/update", "params": {"sessionId": "sA", "update": 5}}, id="update-int"
    ),
    pytest.param(
        {"method": "session/update", "params": {"sessionId": "sA", "update": [1]}}, id="update-list"
    ),
    pytest.param(
        {
            "method": "session/update",
            "params": {"sessionId": "sA", "update": {"sessionUpdate": [1]}},
        },
        id="kind-list",
    ),
    pytest.param(
        {
            "method": "session/request_permission",
            "id": 9,
            "params": {"sessionId": "sA", "options": 5, "toolCall": 5},
        },
        id="perm-bad",
    ),
    pytest.param(
        {"method": "session/request_permission", "id": 9, "params": {"sessionId": [1]}},
        id="perm-sid-list",
    ),
    pytest.param(
        {"method": "_kiro.dev/metadata", "params": {"sessionId": "sA", "meteringUsage": 5}},
        id="metadata-bad",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", _FRAMES)
async def test_malformed_frame_does_not_crash_reader(frame):
    rt, reader, _ = _make_runtime()
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        _feed(reader, frame)
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA", "marker": 1}})
        while True:
            msg = await _next(q["sA"])
            if isinstance(msg.params, dict) and msg.params.get("marker") == 1:
                break
        assert not rt._dead, "one malformed frame marked the shared runtime dead"
    finally:
        await _stop_reader(task)

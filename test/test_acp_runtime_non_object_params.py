"""A frame whose ``params`` is not an object must not end every session on the shared runtime."""

from __future__ import annotations

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import (
    _feed,
    _make_runtime,
    _next,
    _register,
    _start_reader,
    _stop_reader,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [[1], "text", 5, True], ids=["list", "str", "int", "bool"])
async def test_non_object_params_frame_does_not_crash_reader(params):
    rt, reader, _ = _make_runtime()
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        _feed(reader, {"method": "session/update", "params": params})
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        while msg.params is None:  # the ownerless frame fans out; skip it
            msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not rt._dead, "one frame with non-object params marked the shared runtime dead"
    finally:
        await _stop_reader(task)

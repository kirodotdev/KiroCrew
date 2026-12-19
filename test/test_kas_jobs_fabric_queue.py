"""A KAS session's queue for each runtime fabric and background jobs setting.

With the fabric off, a KAS session gets main's queue whether its chat has jobs on
or off (``frame_queue_for``). With the fabric on and jobs off it gets the fabric's
``RequestsOnlyTurnQueue``. With both on it gets main's ``KasJobsFrameQueue``. On each,
the reader loop's ``opens_turn(msg)`` and main's ``opens_turn()`` both answer.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import (
    KasJobsFrameQueue,
    RequestsOnlyTurnQueue,
    frame_queue_for,
    new_session_queue,
    watch_agent_turns,
)
from kiro_crew.acp.types import METHOD_REQUEST_PERMISSION, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

_EXPECTED = {
    (False, False): SessionFrameQueue,
    (False, True): KasJobsFrameQueue,
    (True, False): RequestsOnlyTurnQueue,
    (True, True): KasJobsFrameQueue,
}


@pytest.mark.parametrize("kas_jobs", [False, True], ids=["jobs_off", "jobs_on"])
@pytest.mark.parametrize("fabric", [False, True], ids=["fabric_off", "fabric_on"])
def test_a_kas_session_gets_one_queue_per_setting(fabric, kas_jobs, monkeypatch):
    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    runtime = SimpleNamespace(
        _harness=SimpleNamespace(per_session_state=False), acp_backend=ACP_BACKEND_KAS
    )
    queue = new_session_queue(runtime, kas_jobs, frame_queue_for(False, kas_jobs))

    assert type(queue) is _EXPECTED[(fabric, kas_jobs)]
    handle = SimpleNamespace(
        _queue=queue,
        _abandoned_prompt_id=None,
        _agent_turn_start=None,
        _on_agent_turn=None,
        _note_queued_frame=lambda _msg: None,
    )
    watched = watch_agent_turns(handle, lambda: None)  # type: ignore[arg-type]
    assert watched is (type(queue) is not SessionFrameQueue)
    if not watched:
        return
    request = JsonRpcMessage(id=7, method=METHOD_REQUEST_PERMISSION, params={})
    # The reader loop's call (``runtime_reader_loop._route_owned_child_frame``) and
    # main's call with no frame: neither raises, and both answer a bool.
    assert isinstance(queue.opens_turn(request), bool)
    assert isinstance(queue.opens_turn(), bool)

"""A KAS workflow step's frames reach the session that started its run.

The engine opens each step's session itself, so Crew never registered it, and the
step's approval request names the step's own ``sessionId``. Unrouted, it is
auto-rejected (``_UNREGISTERED_REJECT_REASON``). ``_kiro/workflow/node_start`` names
the step and its ``parentSessionId``, so the reader records the step as the
parent's child and the request takes the owned-child route to the parent's queue.
That is with the runtime fabric on; with it off no step is learned and its frames take
main's path (the tests at the end, whose answers are a run of main).
Frame shapes are the ones KAS 0.66.117 sent in a parallel run.
"""

import asyncio

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import (
    _drain,
    _drain_audits,
    _feed,
    _last_written_frame,
    _make_runtime,
    _register,
    _start_reader,
    _stop_reader,
)

from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO

PARENT = "sess_parent"
STEP = "sess_step_1"


def _node_start(step: str = STEP, parent: str = PARENT) -> dict:
    return {
        "method": "_kiro/workflow/node_start",
        "params": {
            "workflowId": "wf-1",
            "nodeId": "a",
            "sessionId": step,
            "parentSessionId": parent,
        },
    }


def _step_permission(request_id: int) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "session/request_permission",
        "params": {
            "sessionId": STEP,
            "toolCall": {"toolCallId": "run_command_1", "status": "pending"},
            "options": [
                {"optionId": "allow_once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
            ],
        },
    }


async def _run(backend: str, frames: list[dict], *, parent_registered: bool = True):
    rt, reader, proc = _make_runtime()
    rt._acp_backend = backend
    queues = _register(rt, PARENT) if parent_registered else _register(rt, "someone-else")
    rt._turn_active_sessions.add(PARENT)
    task = await _start_reader(rt)
    try:
        for frame in frames:
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        queued = []
        queue = queues.get(PARENT)
        while queue is not None and not queue.empty():
            queued.append(queue.get_nowait())
        return rt, queued, proc
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_step_approval_reaches_the_run_s_parent():
    rt, queued, _proc = await _run(ACP_BACKEND_KAS, [_node_start(), _step_permission(41)])
    assert [m.id for m in queued if m.id is not None] == [41]
    assert rt._announced_children == {STEP: PARENT}
    assert rt._unrouted_child_frames == 0


@pytest.mark.asyncio
async def test_without_the_node_start_the_step_approval_is_auto_rejected():
    """The failure this route exists for: nothing names the step's owner."""
    rt, queued, proc = await _run(ACP_BACKEND_KAS, [_step_permission(42)])
    assert queued == []
    frame = _last_written_frame(proc)
    assert frame["id"] == 42
    assert frame["result"]["outcome"] == {"outcome": "selected", "optionId": "reject_once"}


@pytest.mark.asyncio
async def test_a_node_start_naming_an_unregistered_parent_routes_nothing():
    rt, _queued, _proc = await _run(
        ACP_BACKEND_KAS, [_node_start(), _step_permission(43)], parent_registered=False
    )
    assert rt._announced_children == {}


@pytest.mark.asyncio
async def test_a_host_without_its_own_workflow_engine_learns_no_step():
    rt, queued, _proc = await _run(ACP_BACKEND_KIRO, [_node_start(), _step_permission(44)])
    assert rt._announced_children == {} and queued == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_later_node_start_cannot_move_a_step_to_another_parent():
    rt, reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    _register(rt, PARENT, "sess_other")
    task = await _start_reader(rt)
    try:
        _feed(reader, _node_start())
        _feed(reader, _node_start(parent="sess_other"))
        await _drain(reader)
        assert rt._announced_children == {STEP: PARENT}
    finally:
        await _stop_reader(task)
        await asyncio.sleep(0)


def _workflow_end(method: str, status: str, node: str | None = "a") -> dict:
    params = {"workflowId": "wf-1", "status": status, "parentSessionId": PARENT}
    if node is not None:
        params["nodeId"] = node
    return {"method": f"_kiro/workflow/{method}", "params": params}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_finished_step_releases_its_route_and_a_paused_one_keeps_it():
    """A step's route is a slot of the per-runtime roster cap: one that ended frees it,
    so finished steps across the runtime's chats never fill the cap for new ones."""
    second = _node_start(step="sess_step_2")
    second["params"]["nodeId"] = "b"
    rt, _queued, _proc = await _run(
        ACP_BACKEND_KAS,
        [
            _node_start(),
            second,
            _workflow_end("node_complete", "paused", node="b"),
            _workflow_end("run_complete", "paused", node=None),
            _workflow_end("node_complete", "completed"),
        ],
    )
    assert rt._announced_children == {"sess_step_2": PARENT}
    assert rt._workflow_step_nodes == {"sess_step_2": ("wf-1", "b")}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_terminal_run_complete_releases_every_step_of_its_run():
    rt, _queued, _proc = await _run(
        ACP_BACKEND_KAS, [_node_start(), _workflow_end("run_complete", "aborted", node=None)]
    )
    assert rt._announced_children == {} and rt._workflow_step_nodes == {}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_leaving_parent_takes_its_steps_node_records_with_it():
    rt, _queued, _proc = await _run(ACP_BACKEND_KAS, [_node_start()])
    assert rt._announced_children and rt._workflow_step_nodes, "the start recorded no step"
    rt.unregister_session(PARENT)
    assert rt._announced_children == {} and rt._workflow_step_nodes == {}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_step_end_naming_another_parent_keeps_the_step_s_route():
    """The route goes only when the ending frame names the parent that owns it."""
    end = _workflow_end("run_complete", "aborted", node=None)
    end["params"]["parentSessionId"] = "sess_other"
    rt, _queued, _proc = await _run(ACP_BACKEND_KAS, [_node_start(), end])
    assert rt._announced_children == {STEP: PARENT}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", [None, 61], ids=["notification", "request"])
@pytest.mark.parametrize(
    "method",
    [[], {}, 7, None, [["a"], {"b": 1}]],
    ids=["empty-list", "object", "number", "null", "nested-list"],
)
async def test_a_frame_whose_method_is_not_a_string_leaves_the_reader_serving(method, request_id):
    """A peer's ``method`` is unvalidated; whatever it is, the next frame is still served."""
    odd: dict = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        odd["id"] = request_id
    rt, queued, _proc = await _run(ACP_BACKEND_KAS, [odd, _node_start(), _step_permission(62)])
    assert not rt._dead
    assert 62 in [m.id for m in queued]
    assert rt._announced_children == {STEP: PARENT}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("status", [[], {}, [["completed"]]], ids=["list", "object", "nested"])
async def test_a_run_end_whose_status_is_not_a_string_keeps_the_route_and_the_reader(status):
    end = _workflow_end("run_complete", "aborted", node=None)
    end["params"]["status"] = status
    rt, queued, _proc = await _run(ACP_BACKEND_KAS, [_node_start(), end, _step_permission(63)])
    assert not rt._dead
    assert [m.id for m in queued if m.id is not None] == [63]
    assert rt._announced_children == {STEP: PARENT}


# ── With the runtime fabric off: no step is learned, as on main ─────────────────────
# Each answer is a run of main at MAIN_BASE on
# the same frames, with PARENT's turn active unless the case says otherwise.
_MAIN_STEP_ANSWERS = {
    "between_turns_call_text_request": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 3, "written": [[51, "reject_once"]]}',
    "between_turns_call_finished": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 2, "written": []}',
    "between_turns_call_status_list": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 3, "written": [[52, "reject_once"]]}',
    "end_naming_other_parent": '{"announced": [], "dead": false, "queued": ["_kiro/workflow/run_complete"], "unrouted_child_frames": 1, "written": [[48, "reject_once"]]}',
    "finished_and_paused": '{"announced": [], "dead": false, "queued": ["_kiro/workflow/node_complete", "_kiro/workflow/run_complete", "_kiro/workflow/node_complete"], "unrouted_child_frames": 1, "written": [[46, "reject_once"]]}',
    "later_node_start_other_parent": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 1, "written": [[45, "reject_once"]]}',
    "odd_method_then_step": '{"announced": [], "dead": false, "queued": [[]], "unrouted_child_frames": 1, "written": [[62, "reject_once"]]}',
    "request_after_node_end": '{"announced": [], "dead": false, "queued": ["_kiro/workflow/node_complete"], "unrouted_child_frames": 1, "written": [[42, "reject_once"]]}',
    "request_in_turn": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 1, "written": [[41, "reject_once"]]}',
    "request_no_parent_turn": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 1, "written": [[43, "reject_once"]]}',
    "run_end_status_list": '{"announced": [], "dead": false, "queued": ["_kiro/workflow/run_complete"], "unrouted_child_frames": 1, "written": [[63, "reject_once"]]}',
    "terminal_run_complete": '{"announced": [], "dead": false, "queued": ["_kiro/workflow/run_complete"], "unrouted_child_frames": 1, "written": [[47, "reject_once"]]}',
    "update_in_turn": '{"announced": [], "dead": false, "queued": [], "unrouted_child_frames": 1, "written": []}',
}


def _off_end(method: str, status, node: str | None = "a", parent: str = PARENT) -> dict:
    end = _workflow_end(method, "x", node=node)
    end["params"]["status"] = status
    end["params"]["parentSessionId"] = parent
    return end


def _off_step(step: str, node: str, parent: str = PARENT) -> dict:
    frame = _node_start(step=step, parent=parent)
    frame["params"]["nodeId"] = node
    return frame


_OFF_UPDATE = {
    "jsonrpc": "2.0",
    "method": "session/update",
    "params": {
        "sessionId": STEP,
        "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "hi"},
        },
    },
}


def _off_tool_call(status=None) -> dict:
    update = {"sessionUpdate": "tool_call", "toolCallId": "run_command_1", "status": "pending"}
    update.update(title="echo hi", kind="execute", rawInput={"command": "echo hi"})
    if status is not None:
        update = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "run_command_1",
            "status": status,
        }
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": STEP, "update": update},
    }


_OFF_CASES = {
    # The inputs of test_kas_step_request_between_turns.py (the parent's turn over).
    "between_turns_call_text_request": (
        False,
        [_node_start(), _off_tool_call(), _OFF_UPDATE, _step_permission(51)],
    ),
    "between_turns_call_finished": (
        False,
        [_node_start(), _off_tool_call(), _off_tool_call("completed")],
    ),
    "between_turns_call_status_list": (
        False,
        [_node_start(), _off_tool_call(), _off_tool_call([]), _step_permission(52)],
    ),
    "request_in_turn": (True, [_node_start(), _step_permission(41)]),
    "update_in_turn": (True, [_node_start(), _OFF_UPDATE]),
    "request_after_node_end": (
        True,
        [_node_start(), _off_end("node_complete", "completed"), _step_permission(42)],
    ),
    "request_no_parent_turn": (False, [_node_start(), _step_permission(43)]),
    "later_node_start_other_parent": (
        True,
        [_node_start(), _node_start(parent="sess_other"), _step_permission(45)],
    ),
    "finished_and_paused": (
        True,
        [
            _node_start(),
            _off_step("sess_step_2", "b"),
            _off_end("node_complete", "paused", node="b"),
            _off_end("run_complete", "paused", node=None),
            _off_end("node_complete", "completed"),
            _step_permission(46),
        ],
    ),
    "terminal_run_complete": (
        True,
        [_node_start(), _off_end("run_complete", "aborted", node=None), _step_permission(47)],
    ),
    "end_naming_other_parent": (
        True,
        [
            _node_start(),
            _off_end("run_complete", "aborted", node=None, parent="sess_other"),
            _step_permission(48),
        ],
    ),
    "odd_method_then_step": (
        True,
        [{"jsonrpc": "2.0", "method": []}, _node_start(), _step_permission(62)],
    ),
    "run_end_status_list": (
        True,
        [_node_start(), _off_end("run_complete", [], node=None), _step_permission(63)],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_OFF_CASES))
async def test_with_the_fabric_off_a_step_takes_mains_path(case, monkeypatch):
    """Off, the reader learns no workflow step: the step's request is refused fail-closed,
    its updates are counted unrouted, and nothing reaches the parent's queue but what
    main queued there."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import json

    turn, frames = _OFF_CASES[case]
    rt, reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queues = _register(rt, PARENT, "sess_other")
    if turn:
        rt._turn_active_sessions.add(PARENT)
    task = await _start_reader(rt)
    try:
        for frame in frames:
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        queued = []
        queue = queues.get(PARENT)
        while queue is not None and not queue.empty():
            message = queue.get_nowait()
            queued.append(message.id if message.id is not None else message.method)
        written = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
        got = {
            "queued": queued,
            "written": [
                [w.get("id"), ((w.get("result") or {}).get("outcome") or {}).get("optionId")]
                for w in written
            ],
            "unrouted_child_frames": rt._unrouted_child_frames,
            "announced": [list(pair) for pair in sorted(rt._announced_children.items())],
            "dead": bool(rt._dead),
        }
        assert json.dumps(got, sort_keys=True) == _MAIN_STEP_ANSWERS[case]
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["workflowId", "nodeId"])
@pytest.mark.parametrize(
    "value", ["w" * 5_000, {"deep": ["x"]}, None], ids=["long", "object", "absent"]
)
async def test_a_step_named_past_the_id_bound_or_by_no_string_is_not_recorded(field, value):
    frame = _node_start()
    frame["params"][field] = value
    rt, _queued, _proc = await _run(ACP_BACKEND_KAS, [frame])
    assert rt._announced_children == {} and rt._workflow_step_nodes == {}


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_with_a_router_a_step_queues_nothing_on_its_parent():
    """Every Kiro Agent runtime has a sink, which binds a router on its first workflow
    frame. The router then owns the step, so an idle parent's queue takes none of its
    frames, however many a long call sends."""
    from kiro_crew.acp.workflow_sink import sink_for

    rt, reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._workflow_sink = sink_for(rt, ACP_BACKEND_KAS)
    queue = _register(rt, PARENT)[PARENT]
    task = await _start_reader(rt)
    try:
        _feed(reader, _node_start())
        for _ in range(5):
            _feed(reader, _off_tool_call("in_progress"))
        await _drain(reader)
        assert rt._announced_children == {} and queue.empty()
    finally:
        await _stop_reader(task)

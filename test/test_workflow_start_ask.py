"""A workflow the model starts asks a person first under the interactive and reads modes.

``dashboard/handlers/workflow_start_ask.model_start_refusal`` holds a start that
arrives with the internal secret (the ``workflow_run`` and ``workflow_rerun_subtree``
tools) to the spawn ladder (``admission/start_rungs.admitting_rung``), then to ONE
prompt through the manager's spawn approval callback. A start that has to wait for
the answer is parked and collected slice by slice from the tool's parked step. The
owner's own starts, and every start under ``auto`` or ``yolo``, never reach it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import threading
import urllib.error
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_workflow_start_ask_routes import SESSION, SOURCE, _manager, _state

from kiro_crew.dashboard.workflow_step_mode import RunLaunch
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.subagent import SpawnApprovalUnreachable
from kiro_crew.subagent_host_decision import HostSpawnDecision
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

# Skipped where these modules do not exist (the tree prove.py runs with the change's
# code reverted), so that run is judged by the launch-route tests' assertions.
ask_mod = pytest.importorskip("kiro_crew.dashboard.handlers.workflow_start_ask")
start_rungs = pytest.importorskip("kiro_crew.subagent_manager.admission.start_rungs")
model_start_refusal = ask_mod.model_start_refusal
admitting_rung = start_rungs.admitting_rung
lineage_root = start_rungs.lineage_root

BODY = {"source": SOURCE}


@pytest.fixture
def _parked():
    """Drops the starts a test left parked, with their prompts."""
    yield ask_mod._PARKED
    for parked in ask_mod._PARKED.values():
        parked.decision.cancel()
    ask_mod._PARKED.clear()


@pytest.fixture
def _no_slice(monkeypatch, _parked):
    """A collect answers at once: pending while the prompt is open."""
    monkeypatch.setattr(ask_mod, "ASK_WAIT_SLICE_SECS", 0)


pytestmark = pytest.mark.usefixtures("_parked")


class _Req(dict):
    """The request fields the gate reads: the caller class, the state, the session, the route."""

    def __init__(
        self,
        state,
        *,
        internal: bool = True,
        session: str = SESSION,
        path: str = "/api/workflows/run",
    ):
        super().__init__()
        if internal:
            self["internal_auth"] = True
        else:
            self["app"] = ""
        self.app = {"state": state}
        self.headers = {"X-Session-Key": session} if session else {}
        self.path = path


async def _start(req, body=BODY, tool="workflow_run"):
    launch = RunLaunch(req.app["state"], req.headers.get("X-Session-Key", ""))
    arrival = ask_mod.Arrival(launch, withheld=False)
    return await model_start_refusal(req, SOURCE, body, arrival, tool=tool)


def _pending_id(response) -> str:
    assert response is not None and response.status == 202
    assert b"workflow_start_pending" in response.body
    [request_id] = list(ask_mod._PARKED)
    return request_id


# --- the rungs ----------------------------------------------------------------


def test_rungs_first_match_wins_in_the_spawn_order():
    every = _manager(policy="auto", yolo=True, auto_spawn=True)
    assert admitting_rung(every, SESSION, approval_mode="auto") == "yolo"
    every._is_yolo = lambda: False
    assert admitting_rung(every, SESSION, approval_mode="auto") == "approval_mode_auto"
    assert admitting_rung(every, SESSION) == "parent_trusted"
    every._sessions.get_approval_policy.return_value = ""
    assert admitting_rung(every, SESSION) == "tool_calls_gated"
    assert admitting_rung(_manager(), SESSION) == ""


def test_a_trust_deny_refuses_the_requests_own_auto():
    with patch("kiro_crew.approval_mode_policy.session_mode_permitted", return_value=False):
        assert admitting_rung(_manager(), SESSION, approval_mode="auto") == ""


def test_no_hooks_and_no_yolo_callback_climb_no_rung():
    manager = _manager()
    manager._is_yolo = None
    manager._ctx_builder = None
    assert admitting_rung(manager, SESSION) == ""


def test_a_sub_agents_lineage_root_is_the_chat_its_line_started_from():
    manager = _manager()
    run = SimpleNamespace(
        id="r1",
        done=False,
        conversation_key="",
        root_session_key="dashboard:root",
        parent_session_key="subagent:r0",
    )
    manager._agents = {"r1": run}
    assert lineage_root(manager, "subagent:r1", "r1") == "dashboard:root"
    run.root_session_key = ""
    assert lineage_root(manager, "subagent:r1", "r1") == "subagent:r0"
    assert lineage_root(manager, "subagent:gone", "gone") == "subagent:gone"
    assert lineage_root(manager, SESSION, "") == SESSION


@pytest.mark.asyncio
async def test_a_sub_agents_start_reads_the_rungs_with_its_lineage_root():
    manager = _manager(answer=True)
    manager._admission = SimpleNamespace(taskq_parent_id_for=lambda key: key.split(":", 1)[1])
    manager._agents = {
        "r1": SimpleNamespace(
            id="r1",
            done=False,
            conversation_key="",
            root_session_key="dashboard:root",
            parent_session_key="dashboard:root",
        )
    }
    with patch(
        "kiro_crew.subagent_manager.admission.start_rungs.admitting_rung", return_value=""
    ) as rung:
        assert await _start(_Req(_state(manager=manager), session="subagent:r1")) is None
    assert rung.call_args.args == (manager, "subagent:r1", "dashboard:root")
    assert rung.call_args.kwargs["owner_grants"] is True


# --- who asks -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_owners_own_start_never_asks():
    manager = _manager(answer=False)
    assert await _start(_Req(_state(manager=manager), internal=False)) is None
    assert manager.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "yolo", ""])
async def test_auto_and_yolo_modes_never_ask(mode):
    manager = _manager(answer=False)
    assert await _start(_Req(_state(mode, manager))) is None
    assert manager.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["interactive", "reads"])
async def test_an_approved_start_runs_after_one_prompt(mode):
    manager = _manager(answer=True)
    assert await _start(_Req(_state(mode, manager))) is None
    [(request_id, description, parent)] = manager.asked
    assert request_id.startswith("workflow:")
    assert description.startswith('workflow_run(META = {"name": "probe"}')
    assert parent == SESSION
    assert ask_mod._PARKED == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [False, HostSpawnDecision(False, "approval_timeout")])
async def test_a_declined_start_is_refused_and_names_no_setting(answer):
    manager = _manager(answer=answer)
    response = await _start(_Req(_state("reads", manager)))
    assert response is not None and response.status == 403
    assert b"workflow_start_not_approved" in response.body
    assert b"hooks." not in response.body and b"config" not in response.body


@pytest.mark.asyncio
async def test_a_host_approval_runs():
    manager = _manager(answer=HostSpawnDecision(True, ""))
    assert await _start(_Req(_state(manager=manager))) is None


@pytest.mark.asyncio
async def test_no_surface_to_ask_refuses():
    manager = _manager(answer=SpawnApprovalUnreachable("no dashboard client"))
    response = await _start(_Req(_state(manager=manager)))
    assert response is not None and response.status == 403
    assert b"workflow_start_unanswerable" in response.body
    assert b"hooks." not in response.body


@pytest.mark.asyncio
async def test_no_manager_or_no_callback_refuses():
    response = await _start(_Req(_state(manager=None)))
    assert response is not None and response.status == 403
    manager = _manager()
    manager._on_spawn_approval = None
    response = await _start(_Req(_state(manager=manager)))
    assert response is not None and response.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("session", [SESSION, "cron:job1:run1", "cron:job1"])
async def test_a_trusted_session_starts_unasked_cron_included(session):
    manager = _manager(policy="auto", answer=False)
    assert await _start(_Req(_state(manager=manager), session=session)) is None
    assert manager.asked == []
    manager._sessions.get_approval_policy.assert_called_with(session)


@pytest.mark.asyncio
async def test_a_cron_job_not_set_to_auto_asks():
    manager = _manager(policy="", answer=True)
    assert await _start(_Req(_state(manager=manager), session="cron:job1:run1")) is None
    assert [parent for _, _, parent in manager.asked] == ["cron:job1:run1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["auto_spawn", "yolo"])
async def test_the_spawn_hook_and_yolo_rungs_start_unasked(field):
    manager = _manager(answer=False, **{field: True})
    assert await _start(_Req(_state(manager=manager))) is None
    assert manager.asked == []


@pytest.mark.asyncio
async def test_a_step_asks_in_the_chat_that_started_its_run():
    manager = _manager(answer=True)
    registry = MagicMock()
    registry.get.return_value = SimpleNamespace(session_key="dashboard:origin")
    state = _state(manager=manager, workflow_service=SimpleNamespace(registry=registry))
    # No Slack: only Slack's start-up installs the state ``slack.handler`` holds.
    with patch("kiro_crew.slack.handler.get_dashboard_state", return_value=None):
        assert await _start(_Req(state, session="wf:wf_7:3")) is None
    registry.get.assert_called_once_with("wf_7")
    assert [parent for _, _, parent in manager.asked] == ["dashboard:origin"]
    # The rungs are read on the step's own session, as a step's spawn reads them.
    manager._sessions.get_approval_policy.assert_called_with("wf:wf_7:3")


@pytest.mark.asyncio
async def test_each_decision_writes_one_audit_row():
    sel = MagicMock()
    # A warm log writes each row on the loop as its decision lands, so the rows keep
    # the starts' order; the cold log's thread hop is the test below.
    with (
        patch("kiro_crew.sel.sel_is_warm", return_value=True),
        patch("kiro_crew.dashboard.handlers.sel", return_value=sel),
    ):
        await _start(_Req(_state(manager=_manager(policy="auto"))))
        await _start(_Req(_state(manager=_manager(answer=True))))
        await _start(_Req(_state(manager=_manager(answer=False))))
        await _start(_Req(_state(manager=_manager(answer=HostSpawnDecision(False, "expired")))))
    rows = [call.kwargs for call in sel.log_tool_invocation.call_args_list]
    assert [(row["outcome"], row["metadata"]["reason"]) for row in rows] == [
        ("auto_approved_workflow_start", "parent_trusted"),
        ("approved_workflow_start", "approved"),
        ("rejected_workflow_start", "denied"),
        ("rejected_workflow_start", "host:expired"),
    ]
    assert {row["session_key"] for row in rows} == {SESSION}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "log", "row_on_loop", "first_decides"),
    [
        ("auto", "warm", True, True),
        ("auto", "cold", False, True),
        ("", "warm", True, True),
        ("", "cold", False, False),
        ("", "built_by_the_start", True, True),
    ],
    ids=["rung-warm", "rung-cold", "prompt-warm", "prompt-cold", "prompt-built"],
)
async def test_a_cold_log_is_never_built_or_written_on_the_loop(
    policy, log, row_on_loop, first_decides
):
    """A failed boot warm leaves ``sel()`` retrying the log's set-up on its caller's thread."""
    loop_thread = threading.get_ident()
    warm = {"now": log == "warm"}
    lookups: list[tuple[bool, bool]] = []
    writes: list[bool] = []
    sel = MagicMock()
    sel.log_tool_invocation.side_effect = lambda **_row: writes.append(
        threading.get_ident() == loop_thread
    )

    def lookup():
        lookups.append((threading.get_ident() == loop_thread, warm["now"]))
        warm["now"] = warm["now"] or log == "built_by_the_start"
        return sel

    req = _Req(_state(manager=_manager(policy=policy, answer=True)))
    with (
        patch("kiro_crew.sel.sel_is_warm", side_effect=lambda: warm["now"]),
        patch("kiro_crew.dashboard.handlers.sel", side_effect=lookup),
    ):
        first = response = await _start(req)
        while response is not None and response.status == 202:
            response = await _start(req, {**BODY, "approval": _pending_id(response)})
    assert response is None
    assert writes == [row_on_loop]
    assert all(was_warm for on_loop, was_warm in lookups if on_loop), lookups
    assert (first is None) is first_decides


# --- the parked start -------------------------------------------------------------


def _held_manager():
    """A manager whose prompt waits until the test answers it."""
    manager = _manager()
    answer: asyncio.Future = asyncio.get_running_loop().create_future()

    async def on_spawn_approval(request_id, description, parent):
        manager.asked.append((request_id, description, parent))
        return await answer

    manager._on_spawn_approval = on_spawn_approval
    return manager, answer


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
@pytest.mark.parametrize("approved", [True, False])
async def test_an_open_prompt_parks_and_its_collect_starts_on_a_yes(approved):
    manager, answer = _held_manager()
    req = _Req(_state(manager=manager))
    request_id = _pending_id(await _start(req))
    collect = {**BODY, "approval": request_id}
    assert (await _start(req, collect)).status == 202
    answer.set_result(approved)
    await async_wait_until(lambda: ask_mod._PARKED[request_id].decision.done() or None)
    response = await _start(req, collect)
    assert (response is None) is approved
    assert len(manager.asked) == 1
    # The approval is spent: collecting it again starts nothing.
    again = await _start(req, collect)
    assert again is not None and again.status == 403


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("session", "dashboard:chat-2"),
        ("path", "/api/workflows/run_intent"),
        ("body", {"source": SOURCE + "# more\n"}),
        ("tool", "workflow_rerun_subtree"),
    ],
)
async def test_a_parked_start_is_collected_only_by_the_call_that_asked(change, value):
    manager, answer = _held_manager()
    state = _state(manager=manager)
    request_id = _pending_id(await _start(_Req(state)))
    answer.set_result(True)
    await async_wait_until(lambda: ask_mod._PARKED[request_id].decision.done() or None)
    other = {"session": SESSION, "path": "/api/workflows/run", "body": BODY, "tool": "workflow_run"}
    other[change] = value
    req = _Req(state, session=other["session"], path=other["path"])
    stranger = await _start(req, {**other["body"], "approval": request_id}, tool=other["tool"])
    assert stranger is not None and stranger.status == 403
    assert await _start(_Req(state), {**BODY, "approval": request_id}) is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_withdraw_drops_the_parked_start_and_its_prompt():
    manager, _answer = _held_manager()
    req = _Req(_state(manager=manager))
    request_id = _pending_id(await _start(req))
    decision = ask_mod._PARKED[request_id].decision
    withdrawn = await _start(req, {**BODY, "approval": request_id, "withdraw": True})
    assert withdrawn is not None and withdrawn.status == 200
    await async_wait_until(lambda: decision.done() or None)
    assert decision.cancelled()
    late = await _start(req, {**BODY, "approval": request_id})
    assert late is not None and late.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "yolo", "", "interactive", "reads"])
@pytest.mark.parametrize(
    "extra",
    [
        {"approval": "workflow:gone"},
        {"approval": "workflow:gone", "withdraw": True},
        {"withdraw": True},
    ],
    ids=["collect", "withdraw", "withdraw-without-id"],
)
async def test_a_protocol_body_is_never_read_as_a_fresh_start(mode, extra):
    """A collect or a withdrawal the process holds no start for (a restart) starts nothing."""
    manager = _manager(answer=True)
    response = await _start(_Req(_state(mode, manager=manager)), {**BODY, **extra})
    assert response is not None and response.status == 403
    assert json.loads(response.body)["code"] == "workflow_start_not_approved"
    assert manager.asked == []
    assert ask_mod._PARKED == {}


@pytest.mark.asyncio
async def test_an_owners_start_ignores_the_protocol_fields():
    manager = _manager(answer=False)
    body = {**BODY, "approval": "workflow:gone", "withdraw": True}
    assert await _start(_Req(_state(manager=manager), internal=False), body) is None
    assert manager.asked == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_past_the_limit_a_start_is_refused_busy_and_the_parked_stay_collectable(
    monkeypatch,
):
    monkeypatch.setattr(ask_mod, "MAX_PARKED_STARTS", 2)
    manager = _manager()
    # One answer per prompt: a withdrawal cancels its own prompt's wait only.
    answers: dict[str, asyncio.Future] = {}

    async def on_spawn_approval(request_id, description, parent):
        manager.asked.append((request_id, description, parent))
        answers[request_id] = asyncio.get_running_loop().create_future()
        return await answers[request_id]

    manager._on_spawn_approval = on_spawn_approval
    req = _Req(_state(manager=manager))
    ids = [json.loads((await _start(req)).body)["approval"] for _ in range(2)]
    busy = await _start(req)
    assert busy is not None and busy.status == 429
    reply = json.loads(busy.body)
    assert reply["code"] == "workflow_start_busy"
    assert "hooks." not in reply["error"] and "config" not in reply["error"]
    assert len(manager.asked) == 2 and len(ask_mod._PARKED) == 2
    assert (await _start(req, {**BODY, "approval": ids[0]})).status == 202
    assert (await _start(req, {**BODY, "approval": ids[0], "withdraw": True})).status == 200
    assert (await _start(req)).status == 202
    answers[ids[1]].set_result(True)
    await async_wait_until(lambda: ask_mod._PARKED[ids[1]].decision.done() or None)
    assert await _start(req, {**BODY, "approval": ids[1]}) is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_concurrent_starts_on_a_cold_log_park_no_more_than_the_limit(monkeypatch):
    monkeypatch.setattr(ask_mod, "MAX_PARKED_STARTS", 2)
    manager, _answer = _held_manager()
    req = _Req(_state(manager=manager))
    with (
        patch("kiro_crew.sel.sel_is_warm", return_value=False),
        patch("kiro_crew.dashboard.handlers.sel", return_value=MagicMock()),
    ):
        replies = await asyncio.gather(*(_start(req) for _ in range(4)))
    assert sorted(reply.status for reply in replies) == [202, 202, 429, 429]
    assert len(ask_mod._PARKED) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "status", "row"),
    [
        ("auto", None, ("auto_approved_workflow_start", "parent_trusted")),
        ("", 429, ("rejected_workflow_start", "too_many_pending")),
    ],
    ids=["rung", "would-park"],
)
async def test_the_limit_refuses_only_a_start_that_would_park(monkeypatch, policy, status, row):
    monkeypatch.setattr(ask_mod, "MAX_PARKED_STARTS", 0)
    sel = MagicMock()
    manager = _manager(policy=policy, answer=True)
    with (
        patch("kiro_crew.sel.sel_is_warm", return_value=True),
        patch("kiro_crew.dashboard.handlers.sel", return_value=sel),
    ):
        response = await _start(_Req(_state(manager=manager)))
    assert (None if response is None else response.status) == status
    rows = [call.kwargs for call in sel.log_tool_invocation.call_args_list]
    assert [(r["outcome"], r["metadata"]["reason"]) for r in rows] == [row]
    assert manager.asked == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_a_cancelled_prompt_never_reads_as_a_yes():
    manager, _answer = _held_manager()
    req = _Req(_state(manager=manager))
    request_id = _pending_id(await _start(req))
    decision = ask_mod._PARKED[request_id].decision
    decision.cancel()
    await async_wait_until(lambda: decision.done() or None)
    response = await _start(req, {**BODY, "approval": request_id})
    assert response is not None and response.status == 403


@pytest.mark.asyncio
async def test_the_first_request_waits_on_no_person():
    manager, _answer = _held_manager()
    with patch.object(ask_mod.asyncio, "wait", side_effect=AssertionError("waited")):
        _pending_id(await _start(_Req(_state(manager=manager))))
    assert len(manager.asked) == 1


@pytest.mark.asyncio
async def test_two_collects_for_one_prompt_start_it_once():
    manager, answer = _held_manager()
    req = _Req(_state(manager=manager))
    request_id = _pending_id(await _start(req))
    collect = {**BODY, "approval": request_id}
    first = asyncio.create_task(_start(req, collect))
    second = asyncio.create_task(_start(req, collect))
    for _ in range(3):
        await asyncio.sleep(0)
    answer.set_result(True)
    results = await asyncio.gather(first, second)
    assert sorted(r is None for r in results) == [False, True]
    [refused] = [r for r in results if r is not None]
    assert refused.status == 403


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_a_start_nobody_collects_is_forgotten(monkeypatch):
    monkeypatch.setattr(ask_mod, "START_ASK_KEEP_SECS", 0)
    manager, answer = _held_manager()
    _pending_id(await _start(_Req(_state(manager=manager))))
    answer.set_result(True)
    await async_wait_until(lambda: ask_mod._PARKED == {} or None)


# --- the real prompt ------------------------------------------------------------


def _real_callback(state, *, attached: bool):
    """The gateway's own spawn prompt callback, as ``subagent_wiring`` builds it."""
    gateway = SimpleNamespace(
        slack=None,
        _owner_id="",
        dashboard_state=state,
        _cfg=SimpleNamespace(hooks={}),
        _approval_mode="interactive",
        autonudge_svc=None,
        sessions=None,
    )
    gateway._dashboard_client_attached = lambda: attached
    callback = GatewayOrchestrator._interactive_approval(
        gateway, "subagent", raise_when_unreachable=True
    )

    async def approval(request_id, description, parent):
        event = LLMEvent(kind="permission_request", request_id=request_id, title=description)
        return await callback(event, parent)

    return approval


def _real_state(tmp_path, mode):
    state = _make_state(tmp_path)
    manager = _manager()
    manager._on_spawn_approval = _real_callback(state, attached=True)
    state.subagents = manager
    state.gateway_approval_mode = mode
    return state


def _cards(state):
    return [key for key in state._pending_approvals if key.startswith("workflow:")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
@pytest.mark.parametrize("approved", [True, False])
async def test_one_dashboard_card_and_its_answer_decides(tmp_path, approved):
    state = _real_state(tmp_path, "interactive")
    req = _Req(state)
    request_id = _pending_id(await _start(req))
    [card] = await async_wait_until(
        lambda: _cards(state) or None, describe=lambda: dict(state._pending_approvals)
    )
    assert card.startswith(request_id)
    assert state._pending_approvals[card]["tool"].startswith('workflow_run(META = {"name"')
    assert state.resolve_approval(card, approved)
    await async_wait_until(lambda: ask_mod._PARKED[request_id].decision.done() or None)
    response = await _start(req, {**BODY, "approval": request_id})
    assert (response is None) is approved
    assert card not in state._pending_approvals


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_slice")
async def test_a_withdrawn_start_takes_its_dashboard_card_down(tmp_path):
    state = _real_state(tmp_path, "reads")
    req = _Req(state)
    request_id = _pending_id(await _start(req))
    await async_wait_until(
        lambda: _cards(state) or None, describe=lambda: dict(state._pending_approvals)
    )
    await _start(req, {**BODY, "approval": request_id, "withdraw": True})
    await async_wait_until(
        lambda: not _cards(state) or None, describe=lambda: dict(state._pending_approvals)
    )


@pytest.mark.asyncio
async def test_no_attached_surface_refuses_at_the_first_collect(tmp_path):
    state = _make_state(tmp_path)
    manager = _manager()
    manager._on_spawn_approval = _real_callback(state, attached=False)
    state.subagents = manager
    state.gateway_approval_mode = "reads"
    req = _Req(state)
    response = await _start(req)
    if response is not None and response.status == 202:
        response = await _start(req, {**BODY, "approval": _pending_id(response)})
    assert response is not None and response.status == 403
    assert b"workflow_start_unanswerable" in response.body
    assert not _cards(state)


@pytest.mark.asyncio
async def test_with_nobody_connected_the_agent_is_told_what_a_person_can_do(tmp_path):
    """A chat that asks first, in the default mode: an answer at once, and nothing waits."""
    state = _make_state(tmp_path)
    manager = _manager()
    manager._on_spawn_approval = _real_callback(state, attached=False)
    state.subagents = manager
    state.gateway_approval_mode = "auto"
    req = _Req(state)
    arrival = ask_mod.read_arrival(req)
    response = await model_start_refusal(req, SOURCE, BODY, arrival)
    if response is not None and response.status == 202:
        body = {**BODY, "approval": _pending_id(response)}
        response = await model_start_refusal(req, SOURCE, body, arrival)
    assert response is not None and response.status == 403
    assert ask_mod._PARKED == {} and not _cards(state)
    text, _post = _tool_call("workflow_run", {"source": SOURCE}, [json.loads(response.body)])
    assert "was not started" in text and "open the dashboard and try again" in text


# --- the tool's parked step -------------------------------------------------------


def _gateway(replies):
    """``mcp_core._post`` answering ``{}`` to a keepalive and the next of *replies* to
    any other path."""
    answers = iter(replies)

    def _answer(path, *_args, **_kwargs):
        return {} if path == "/api/session-keepalive" else next(answers)

    return MagicMock(side_effect=_answer)


def _tool_call(tool, args, replies):
    from kiro_crew.mcp_tools import workflows

    post = _gateway(replies)
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        result = workflows.HANDLERS[tool](tool, args)
        if not isinstance(result, str):
            while (text := result.step()) is None:
                pass
            result = text
    return result, post


_PENDING = {"code": "workflow_start_pending", "approval": "workflow:abc"}
_STARTS = [
    ("workflow_run", {"source": SOURCE}, "/api/workflows/run"),
    ("workflow_run", {"intent": "tidy"}, "/api/workflows/run_intent"),
    ("workflow_run", {"workflow": "digest"}, "/api/workflows/definitions/digest/run"),
    ("workflow_rerun_subtree", {"run_id": "wf_3"}, "/api/workflows/runs/wf_3/rerun"),
]


@pytest.mark.parametrize(("tool", "args", "path"), _STARTS)
def test_every_start_tool_collects_a_parked_start_from_a_step(tool, args, path):
    ok = {"run_id": "wf_x", "replayed_before": 0}
    text, post = _tool_call(tool, args, [_PENDING, _PENDING, ok])
    assert "wf_x" in text and "failed" not in text
    calls = post.call_args_list
    assert [c.args[0] for c in calls] == [path, path, "/api/session-keepalive", path]
    first = calls[0].args[1]
    assert "approval" not in first and "timeout" not in calls[0].kwargs
    for collect in (calls[1], calls[3]):
        assert collect.args[1] == {**first, "approval": "workflow:abc"}
        assert collect.kwargs["session_key"] == SESSION


@pytest.mark.parametrize(("tool", "args", "path"), _STARTS)
def test_a_start_that_needs_no_prompt_answers_in_the_first_call(tool, args, path):
    from kiro_crew.mcp_tools import workflows

    with patch.object(workflows.mcp_core, "sel") as sel:
        text, post = _tool_call(tool, args, [{"run_id": "wf_x", "replayed_before": 0}])
    assert isinstance(text, str) and "wf_x" in text
    assert post.call_args.args[0] == path
    post.assert_called_once()
    # Its own row is written at return, as a blocking tool's is.
    sel.return_value.log_tool_invocation.assert_called_once()
    row = sel.return_value.log_tool_invocation.call_args.kwargs
    assert (row["tool_name"], row["outcome"]) == (tool, "success")


def test_a_refused_collect_is_the_tools_answer():
    refused = {"error": "the workflow was not started", "code": "workflow_start_not_approved"}
    text, _post = _tool_call("workflow_run", {"source": SOURCE}, [_PENDING, refused])
    assert "workflow_run failed: the workflow was not started" in text


def test_a_cancelled_call_withdraws_its_prompt():
    from kiro_crew.mcp_tools import workflows

    post = MagicMock(return_value=_PENDING)
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        step = workflows.HANDLERS["workflow_run"]("workflow_run", {"source": SOURCE})
        assert step.progress_phase() == "waiting_for_approval"
        step.cancel()
        step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
        assert not step.withdrawal.is_alive()
    withdraw = post.call_args_list[-1]
    assert withdraw.args[1]["withdraw"] is True and withdraw.args[1]["approval"] == "workflow:abc"
    assert withdraw.kwargs["timeout"] == workflows._START_WITHDRAW_TIMEOUT_SECS


def test_an_abandoned_call_withdraws_and_may_be_retried():
    from kiro_crew.mcp_tools import workflows

    post = MagicMock(return_value=_PENDING)
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        step = workflows.HANDLERS["workflow_rerun_subtree"](
            "workflow_rerun_subtree", {"run_id": "wf_3"}
        )
        assert step.abandon() is None
        step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
        assert not step.withdrawal.is_alive()
    assert post.call_args_list[-1].args[1]["withdraw"] is True


def test_a_gateway_that_stays_away_ends_the_call_and_withdraws():
    from kiro_crew.mcp_tools import workflows

    away = {"error": "connection refused", "transport_error": True}
    replies = [_PENDING] + [away] * workflows._START_COLLECT_MAX_ERRORS + [{}]
    text, post = _tool_call("workflow_run", {"source": SOURCE}, replies)
    # Any of the lost replies may have been the collect that started the run.
    assert text == workflows._START_OUTCOME_UNKNOWN.format(tool="workflow_run")
    assert "workflow_run: the outcome is unknown" in text and "workflow_list" in text
    assert post.call_args_list[-1].args[1].get("withdraw") is True


_STARTED = {"run_id": "wf_x", "replayed_before": 0}
_REFUSED = {"error": "the workflow was not started", "code": "workflow_start_not_approved"}
_AWAY = {"error": "connection refused", "transport_error": True}


@pytest.mark.parametrize(
    ("replies", "says", "never"),
    [
        # The lost reply may have been the collect that started the run, so the
        # refusal that follows cannot say it did not start.
        (
            [_PENDING, _AWAY, _REFUSED],
            "workflow_run: the outcome is unknown: a reply from the gateway was lost",
            "not started",
        ),
        # A pending answer since the loss proves nothing started: the refusal holds.
        (
            [_PENDING, _AWAY, _PENDING, _REFUSED],
            "workflow_run failed: the workflow was not started",
            "unknown",
        ),
        ([_PENDING, _AWAY, _STARTED], "Started workflow run `wf_x`", "unknown"),
    ],
    ids=["refused-after-a-loss", "refused-after-a-loss-then-pending", "started-after-a-loss"],
)
def test_a_lost_collect_reply_then_no_start_reports_the_outcome_unknown(replies, says, never):
    text, _post = _tool_call("workflow_run", {"source": SOURCE}, replies)
    assert says in text and never not in text


def test_a_collect_that_was_never_sent_is_sent_again():
    from kiro_crew import mcp_core

    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    text, _post = _tool_call("workflow_run", {"source": SOURCE}, [_PENDING, never_sent, _STARTED])
    assert "Started workflow run `wf_x`" in text


def test_collects_never_sent_then_a_refusal_say_it_did_not_start():
    from kiro_crew import mcp_core

    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    text, _post = _tool_call("workflow_run", {"source": SOURCE}, [_PENDING, never_sent, _REFUSED])
    assert "workflow_run failed: the workflow was not started" in text


def test_an_abandoned_call_after_a_lost_reply_reports_the_outcome_unknown():
    from kiro_crew.mcp_tools import workflows

    post = _gateway([_PENDING, _AWAY, {}])
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        step = workflows.HANDLERS["workflow_run"]("workflow_run", {"source": SOURCE})
        assert step.step() is None
        text = step.abandon()
        step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
        assert not step.withdrawal.is_alive()
    # A retry could start the run the lost reply may have started.
    assert text == workflows._START_OUTCOME_UNKNOWN.format(tool="workflow_run")
    assert post.call_args_list[-1].args[1]["withdraw"] is True


@pytest.mark.parametrize(
    ("tool", "args", "settling", "outcome"),
    [(tool, args, _STARTED, "success") for tool, args, _path in _STARTS]
    + [
        ("workflow_run", {"source": SOURCE}, _REFUSED, "error"),
        ("workflow_rerun_subtree", {"run_id": "wf_3"}, _AWAY, "error"),
    ],
)
@pytest.mark.parametrize("cancelled", [False, True])
def test_a_parked_start_audits_only_the_answer_its_driver_commits(
    tool, args, settling, outcome, cancelled
):
    from kiro_crew.mcp_tools import workflows

    # Pending once, then the settling answer: enough of them for the transport
    # error to give up, then the withdraw a give-up sends.
    replies = [_PENDING, _PENDING] + [settling] * workflows._START_COLLECT_MAX_ERRORS + [{}]
    sel = MagicMock()
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", _gateway(replies)),
        patch.object(workflows.mcp_core, "sel", sel),
        patch.object(workflows.mcp_core, "_resolve_session_key", return_value="row-key"),
    ):
        step = workflows.HANDLERS[tool](tool, args)
        while (text := step.step()) is None:
            pass
        # The settling step runs on a pool thread, beside a cancel that may be
        # landing: it records nothing itself.
        sel.return_value.log_tool_invocation.assert_not_called()
        if cancelled:
            # What the driver does when the cancel won: the text is dropped.
            step.cancel()
        else:
            step.on_settled(text)
    if cancelled:
        sel.return_value.log_tool_invocation.assert_not_called()
    else:
        sel.return_value.log_tool_invocation.assert_called_once_with(
            session_key="row-key", source="mcp", tool_name=tool, outcome=outcome
        )


def test_a_cancel_during_the_keepalive_is_followed_by_no_collect():
    from kiro_crew.mcp_tools import workflows

    landed = []
    late = []

    def _answer(path, body, **_kwargs):
        if path == "/api/session-keepalive":
            # The caller's cancel lands while this keepalive is in flight.
            landed.append(True)
            return {}
        if body.get("withdraw"):
            return {"withdrawn": True}
        if landed:
            late.append(body)
        return _PENDING

    post = MagicMock(side_effect=_answer)
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        step = workflows.HANDLERS["workflow_run"]("workflow_run", {"source": SOURCE})
        assert step.step() is None
        assert landed and late == []
        # What the harvest of that step does for a cancelled call.
        step.cancel()
        step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
        assert not step.withdrawal.is_alive()
    assert late == []
    withdraw = post.call_args_list[-1].args[1]
    assert withdraw["withdraw"] is True and withdraw["approval"] == "workflow:abc"


@pytest.mark.parametrize(("tool", "args", "path"), _STARTS)
def test_a_lost_first_reply_reports_the_outcome_unknown(tool, args, path):
    from kiro_crew.mcp_tools import workflows

    sel = MagicMock()
    with (
        patch.object(workflows.mcp_core, "sel", sel),
        patch.object(workflows.mcp_core, "_resolve_session_key", return_value="row-key"),
    ):
        text, post = _tool_call(tool, args, [_AWAY])
    # The lost reply may have been the one that started the run.
    assert text == workflows._START_OUTCOME_UNKNOWN.format(tool=tool)
    assert "workflow_list" in text and "failed" not in text
    post.assert_called_once()
    assert post.call_args.args[0] == path
    sel.return_value.log_tool_invocation.assert_called_once_with(
        session_key="row-key", source="mcp", tool_name=tool, outcome="error"
    )


def test_a_refused_first_post_is_a_failure():
    from kiro_crew.mcp_tools import workflows

    refused = {"error": "connection refused", "refused": True}
    with patch.object(workflows.mcp_core, "sel") as sel:
        text, post = _tool_call("workflow_run", {"source": SOURCE}, [refused])
    # Nothing reached the gateway, so nothing started.
    assert text == "workflow_run failed: connection refused"
    post.assert_called_once()
    row = sel.return_value.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == "error"


class _Unstartable:
    """A thread that cannot start, as at interpreter shutdown."""

    def __init__(self, *_args, **_kwargs):
        pass

    def start(self):
        raise RuntimeError("can't create new thread at interpreter shutdown")


@pytest.mark.parametrize("thread_starts", [True, False], ids=["thread", "no-thread"])
def test_a_cancel_withdraws_off_the_calling_thread_under_the_callers_identity(thread_starts):
    from kiro_crew.mcp_caller import (
        CallerContext,
        current_caller,
        current_tenant_nonce,
        set_current_caller,
        set_current_tenant_nonce,
    )
    from kiro_crew.mcp_tools import workflows

    caller = CallerContext(session_key=SESSION)
    seen = {}
    withdrawn = threading.Event()

    def _answer(path, body, **kwargs):
        if not body.get("withdraw"):
            return _PENDING
        seen.update(
            thread=threading.get_ident(),
            caller=current_caller(),
            nonce=current_tenant_nonce(),
            bound=kwargs.get("timeout"),
        )
        withdrawn.set()
        return {"withdrawn": True}

    def _cancel_as_the_loop_does(step):
        set_current_caller(caller)
        set_current_tenant_nonce("nonce-1")
        step.cancel()

    no_thread = (
        contextlib.nullcontext()
        if thread_starts
        else patch.object(workflows, "threading", SimpleNamespace(Thread=_Unstartable), create=True)
    )
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", MagicMock(side_effect=_answer)),
        no_thread,
    ):
        step = workflows.HANDLERS["workflow_run"]("workflow_run", {"source": SOURCE})
        contextvars.copy_context().run(_cancel_as_the_loop_does, step)
        assert withdrawn.wait(FALLBACK_TIMEOUT_SECS)
        if thread_starts:
            assert seen["thread"] != threading.get_ident()
            step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
            assert not step.withdrawal.is_alive()
        else:
            assert seen["thread"] == threading.get_ident()
    assert seen["caller"] is caller and seen["nonce"] == "nonce-1"
    assert seen["bound"] == workflows._START_WITHDRAW_TIMEOUT_SECS


@pytest.mark.parametrize(
    ("ending", "withdraws"),
    [("abandoned", 1), ("gave-up", 1), ("settled", 0)],
)
def test_a_call_sends_at_most_one_withdraw(ending, withdraws):
    from kiro_crew.mcp_tools import workflows

    collects = {
        "abandoned": [],
        "gave-up": [_AWAY] * workflows._START_COLLECT_MAX_ERRORS,
        "settled": [_STARTED],
    }[ending]
    post = _gateway([_PENDING, *collects] + [{"withdrawn": True}] * 2)
    with (
        patch.object(workflows, "_workflow_identity", return_value=(SESSION, "")),
        patch.object(workflows.mcp_core, "_post", post),
    ):
        step = workflows.HANDLERS["workflow_run"]("workflow_run", {"source": SOURCE})
        if ending == "abandoned":
            assert step.abandon() is None
        else:
            while step.step() is None:
                pass
        # The cancel a refusal sends after an abandon, or a harvest of a cancelled call.
        step.cancel()
        if step.withdrawal is not None:
            step.withdrawal.join(FALLBACK_TIMEOUT_SECS)
            assert not step.withdrawal.is_alive()
    sent = [c for c in post.call_args_list if c.args[1].get("withdraw") is True]
    assert len(sent) == withdraws

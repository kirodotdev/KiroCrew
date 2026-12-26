"""A workflow script gets its own copy of each value ``ctx.agent()`` returns.

Real ``WorkflowService``, runner and registry; only the model is stubbed, through
``build_agent_fn`` on the service module. A script that edits a structured result in
place changes only its own copy: the result stored for that call, what a rerun
replays and the record of the run a rerun came from keep the model's reply.
Spec: ``docs/system-specs/modules/workflows.md`` (``_RunContext``).
"""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

import kiro_crew.workflows.service as svc_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

_TERMINAL = ("finished", "failed", "cancelled")

_STEPS_SCHEMA = (
    '{"type": "object", "properties": {"steps": {"type": "array", "items": {"type": "string"}}},'
    ' "required": ["steps"]}'
)

# A script that appends to a list inside a schema result, then sends a prompt built from it.
EDIT_SCRIPT = f"""META = {{"name": "steps", "description": "d", "phases": []}}
async def workflow(ctx):
    plan = await ctx.agent("list the steps", schema={_STEPS_SCHEMA}, label="plan")
    if not isinstance(plan, dict):
        return {{"error": "no plan"}}
    steps = plan["steps"]
    steps.append("verify")
    report = await ctx.agent("carry out " + str(len(steps)) + " steps", label="do")
    return {{"steps": steps, "report": report}}
"""

PARALLEL_SCRIPT = f"""META = {{"name": "pair", "description": "d", "phases": []}}
async def workflow(ctx):
    schema = {_STEPS_SCHEMA}
    first, second = await ctx.parallel([
        lambda: ctx.agent("first plan", schema=schema, label="first"),
        lambda: ctx.agent("second plan", schema=schema, label="second"),
    ])
    first["steps"].append("edited")
    return {{"first": first, "second": second}}
"""

PLAIN_SCRIPT = """META = {"name": "plain", "description": "d", "phases": []}
async def workflow(ctx):
    got = await ctx.agent("ask", label="ask")
    return {"got": got}
"""

SCHEMA_PLAIN_SCRIPT = f"""META = {{"name": "plain", "description": "d", "phases": []}}
async def workflow(ctx):
    got = await ctx.agent("ask", schema={_STEPS_SCHEMA}, label="ask")
    return {{"got": got}}
"""

DEEP_SCRIPT = """META = {"name": "deep", "description": "d", "phases": []}
async def workflow(ctx):
    got = await ctx.agent("deep", schema={"type": "object"}, label="deep")
    return "a mapping" if isinstance(got, dict) else "no result"
"""

PLAN_REPLY = '{"steps": ["build", "test"]}'


class _Sessions:
    """The session manager is never reached: the model is stubbed."""

    async def get_or_create(self, key, **kw):
        raise AssertionError("the stubbed model never opens a session")

    def release(self, key, *, cleanup=False):
        return None

    async def destroy(self, key):
        return None


class _Model:
    """A stub model: replies by prompt, records each live call, can hold one run."""

    def __init__(self, replies: dict[str, object]) -> None:
        self.replies = replies
        self.live: list[tuple[str, str]] = []
        self.hold_first_run = False
        self.hold_run = ""
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    def build_agent_fn(self, sessions, **kw):
        run_id = kw.get("run_id", "")
        if self.hold_first_run and not self.hold_run:
            self.hold_run = run_id

        async def agent(prompt: str, opts: dict):
            self.live.append((run_id, prompt))
            if run_id == self.hold_run and prompt.startswith("carry out"):
                self.held.set()
                await asyncio.wait_for(self.release.wait(), timeout=FALLBACK_TIMEOUT_SECS)
            # A schema call wraps the script's prompt in instructions, so a reply is
            # chosen by the prompt text it contains.
            reply = next((v for k, v in self.replies.items() if k in prompt), None)
            if isinstance(reply, BaseException):
                raise reply
            return reply if reply is not None else "done"

        return agent

    def prompts(self, run_id: str) -> list[str]:
        return [p for r, p in self.live if r == run_id]


@pytest.fixture
def model(monkeypatch) -> _Model:
    stub = _Model({"list the steps": PLAN_REPLY})
    monkeypatch.setattr(svc_mod, "build_agent_fn", stub.build_agent_fn)
    return stub


def _service() -> WorkflowService:
    return WorkflowService(sessions=_Sessions(), persist=False, pool_agents=False)


async def _start(svc: WorkflowService, source: str) -> str:
    out = await svc.start(source, name="", args={}, author="s", session_key="s")
    assert "run_id" in out, out
    return out["run_id"]


async def _ended(svc: WorkflowService, run_id: str):
    handle = svc.registry.get(run_id)
    assert handle is not None, run_id
    await async_wait_until(
        lambda: handle.status in _TERMINAL,
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"{run_id} is {handle.status}",
    )
    return handle


async def _rerun(svc: WorkflowService, run_id: str, from_index: int = 1) -> str:
    out = await svc.rerun_subtree(run_id, from_index, source=None, caller_session="s", owner=True)
    assert "run_id" in out, out
    return out["run_id"]


async def test_the_stored_call_result_is_the_models_reply_after_a_script_edit(model) -> None:
    svc = _service()
    run = await _ended(svc, await _start(svc, EDIT_SCRIPT))

    assert run.status == "finished"
    assert run.result["steps"] == ["build", "test", "verify"]
    assert run.agent_results[0] == json.loads(PLAN_REPLY)


async def test_unedited_reruns_repeat_the_run_and_leave_its_record_alone(model) -> None:
    svc = _service()
    first = await _ended(svc, await _start(svc, EDIT_SCRIPT))
    stored_before = copy.deepcopy(first.agent_results)
    result_before = copy.deepcopy(first.result)
    first_live = [p for p in model.prompts(first.run_id) if p.startswith("carry out")]

    for _ in range(2):
        rerun = await _ended(svc, await _rerun(svc, first.run_id))
        assert rerun.status == "finished"
        assert rerun.result == result_before
        assert model.prompts(rerun.run_id) == first_live
        assert first.agent_results == stored_before
        assert first.result == result_before


async def test_a_rerun_of_a_running_run_leaves_that_run_its_own_result(model) -> None:
    svc = _service()
    model.hold_first_run = True
    run_id = await _start(svc, EDIT_SCRIPT)
    first = svc.registry.get(run_id)
    # The done-callback frees the wait if the run ends without reaching its second call.
    first.task.add_done_callback(lambda _t: model.held.set())
    try:
        await asyncio.wait_for(model.held.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        assert first.status == "running"
        rerun = await _ended(svc, await _rerun(svc, run_id))
        assert rerun.status == "finished"
    finally:
        model.release.set()
    await _ended(svc, run_id)

    assert first.status == "finished"
    assert first.result["steps"] == ["build", "test", "verify"]
    assert first.agent_results[0] == json.loads(PLAN_REPLY)


async def test_an_edit_to_one_parallel_result_changes_neither_stored_result(model) -> None:
    replies = {
        "first plan": '{"steps": ["a"], "who": "first"}',
        "second plan": '{"steps": ["b"], "who": "second"}',
    }
    model.replies.update(replies)
    svc = _service()
    run = await _ended(svc, await _start(svc, PARALLEL_SCRIPT))

    stored = {value["who"]: value for value in run.agent_results.values()}
    assert run.status == "finished"
    assert run.result["first"]["steps"] == ["a", "edited"]
    assert run.result["second"] == json.loads(replies["second plan"])
    assert stored["first"] == json.loads(replies["first plan"])
    assert stored["second"] == json.loads(replies["second plan"])


async def test_a_result_nested_600_levels_deep_reaches_the_script(model) -> None:
    depth = 600
    model.replies["deep"] = '{"v": ' + "[" * depth + "]" * depth + "}"
    svc = _service()
    run = await _ended(svc, await _start(svc, DEEP_SCRIPT))

    assert (run.status, run.result) == ("finished", "a mapping")


async def test_a_script_that_edits_nothing_gets_the_reply_and_the_same_stored_value(model) -> None:
    model.replies["ask"] = PLAN_REPLY
    svc = _service()
    run = await _ended(svc, await _start(svc, SCHEMA_PLAIN_SCRIPT))

    assert run.result == {"got": json.loads(PLAN_REPLY)}
    assert run.agent_results == {0: json.loads(PLAN_REPLY)}


async def test_a_text_result_comes_back_equal(model) -> None:
    model.replies["ask"] = "plain text"
    svc = _service()
    run = await _ended(svc, await _start(svc, PLAIN_SCRIPT))

    assert run.result == {"got": "plain text"}
    assert run.agent_results == {0: "plain text"}


async def test_a_failed_call_returns_none_and_records_its_error(model) -> None:
    model.replies["ask"] = RuntimeError("model unavailable")
    svc = _service()
    run = await _ended(svc, await _start(svc, PLAIN_SCRIPT))

    assert run.result == {"got": None}
    assert run.agent_results == {0: None}
    assert run.agent_errors[0]

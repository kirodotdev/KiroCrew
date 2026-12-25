"""A narrowed session is told only what its starter can give it.

Pinned here: the not-given block (``context_assembly.worker_mcp``) is cut by
``worker_mcp_selection.starter_ceiling``: a worker by the session that created it
(``created_by``), a sub-agent run by its recorded parent, every workflow session
key by its run's caller; a task-runner step, or no starter recorded, lists what it
listed before. After an
adopt the block still follows the creator while a grant is fenced by its caller:
the known limit, pinned so a change to it is seen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.context import ContextBuilder
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.memory import MemoryStore

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "ample_host_resources")

WORKER = "kirocrew-worker"
SERVERS = ("kirocrew-core", "kirocrew-work", "slack", "puppeteer", "github")


def _spec(name: str = WORKER) -> dict:
    servers = {n: {"command": n} for n in SERVERS}
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _record(template=WORKER, selection=None, granted=(), bare=False) -> ExecutionContext:
    return ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        template,
        mcp_selection=selection,
        mcp_granted=granted,
        mcp_bare=bare,
    )


@pytest.fixture
def world(monkeypatch, tmp_path: Path):
    from kiro_crew import execution_context, history, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec

    records: dict[str, ExecutionContext] = {}
    meta: dict[str, dict] = {}
    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: records.get(k))
    monkeypatch.setattr(
        execution_context, "bind_session_execution", lambda k, e, **_: records.__setitem__(k, e)
    )
    monkeypatch.setattr(
        history.ConversationLog,
        "get_metadata_status",
        lambda self, key: (meta.get(key, {}), True),
    )
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    return records, meta, builder


def _told(builder, key, agent=WORKER) -> list[str]:
    from kiro_crew.context_assembly import worker_mcp

    block = worker_mcp.turn_block(builder, key, agent, "", rebuilt=True)
    lines = block.splitlines()
    if not block:
        return []
    start = next(i for i, line in enumerate(lines) if line.startswith("<<<BEGIN_WORKER_MCP_"))
    end = next(i for i, line in enumerate(lines) if line.startswith("<<<END_WORKER_MCP_"))
    return [line.split(":", 1)[0] for line in lines[start + 1 : end]]


def test_a_worker_is_told_only_what_its_creator_can_give(world):
    records, meta, builder = world
    records["dashboard:chat-c"] = _record("kirocrew-conductor", selection=("slack",))
    records["dashboard:chat-w"] = _record(selection=())
    meta["dashboard:chat-w"] = {"created_by": "chat-c"}

    assert _told(builder, "dashboard:chat-w") == ["slack"]


def test_a_worker_with_no_creator_recorded_lists_what_it_listed_before(world):
    records, _meta, builder = world
    records["dashboard:chat-w"] = _record(selection=())

    assert _told(builder, "dashboard:chat-w") == ["github", "puppeteer", "slack"]


def test_a_run_is_told_only_what_its_recorded_parent_can_give(world, monkeypatch):
    from kiro_crew import subagent_persistence

    records, _meta, builder = world
    records["dashboard:p"] = _record("kirocrew", selection=("puppeteer",))
    records["subagent:r1"] = _record("kirocrew", selection=())
    monkeypatch.setattr(
        subagent_persistence, "read_state", lambda i: {"parent_session": "dashboard:p"}
    )

    assert _told(builder, "subagent:r1", "kirocrew") == ["puppeteer"]


def test_a_workflow_step_is_told_only_what_its_runs_caller_can_give(world, monkeypatch):
    from kiro_crew import workflow_memory

    records, _meta, builder = world
    caller = _record("kirocrew", selection=("github",))
    records["wf-worker:wf_1:abc"] = _record("kirocrew", selection=(), bare=True)
    monkeypatch.setattr(
        workflow_memory,
        "read_binding",
        lambda run_id, **_kw: (
            {"execution_context": caller.to_record()} if run_id == "wf_1" else None
        ),
    )

    told = _told(builder, "wf-worker:wf_1:abc", "")

    assert "github" in told and "slack" not in told and "puppeteer" not in told


def test_after_an_adopt_the_block_follows_the_creator_and_a_grant_its_caller(world):
    """The known limit: the item's conductor changed, the block did not."""
    from kiro_crew import mcp_grant_record

    records, meta, builder = world
    records["dashboard:chat-a"] = _record("kirocrew-conductor", selection=("slack",))
    records["dashboard:chat-b"] = _record("kirocrew-conductor", selection=("puppeteer",))
    records["dashboard:chat-w"] = _record(selection=())
    meta["dashboard:chat-w"] = {"created_by": "chat-a"}

    assert _told(builder, "dashboard:chat-w") == ["slack"]
    with pytest.raises(sel.SelectionRefused):
        mcp_grant_record.grant(
            "dashboard:chat-w",
            ("slack",),
            granter="dashboard:chat-b",
            backend="kas",
            spec_of=lambda r: _spec(),
        )
    done = mcp_grant_record.grant(
        "dashboard:chat-w",
        ("puppeteer",),
        granter="dashboard:chat-b",
        backend="kas",
        spec_of=lambda r: _spec(),
    )
    assert done.added == ("puppeteer",)


CALLER = (("github",), False)

#: Every key form a step or another automated session has, from where it is minted,
#: and the ceiling ``starter_ceiling`` reads for it. ``None`` is by design: the
#: block then lists from the whole spec, more, never less.
KEY_FORMS = [
    ("subagent:r1", (("puppeteer",), False)),  # subagent_manager: its recorded parent
    ("wf:wf_1:0", CALLER),  # workflows/agent_exec: a cold step
    ("wf-pool:wf_1:w0", CALLER),  # workflows/agent_pool: a warm-pool worker
    ("wf-unpooled:wf_1:0", CALLER),  # workflows/agent_pool: an unpooled step
    ("wf-worker:wf_1:abc", CALLER),  # WorkflowScope.worker_key: a named session
    ("wf-author:wf_1:a1", CALLER),  # workflows/service: the author turn
    ("dashboard:chat-w", (("slack",), False)),  # session_create: its creator
    # task_executor / run_steps: the run persists the step's own record, not its
    # caller's, so it is no ceiling (it would offer only what the step holds).
    ("taskrunner:t_1:task1", None),
    ("taskrunner:refine:1", None),  # dashboard taskrunner refine: no run, no starter
    ("cron:job1", None),  # a cron fire: no session that could give it a server
    ("my-session", None),  # a named workflow session with no memory scope: no record
]


@pytest.mark.parametrize(("key", "ceiling"), KEY_FORMS, ids=[k for k, _ in KEY_FORMS])
def test_every_session_key_form_reads_its_starters_ceiling(world, monkeypatch, key, ceiling):
    from kiro_crew import subagent_persistence, workflow_memory

    records, meta, _builder = world
    records["dashboard:p"] = _record("kirocrew", selection=("puppeteer",))
    records["dashboard:chat-c"] = _record("kirocrew-conductor", selection=("slack",))
    meta["dashboard:chat-w"] = {"created_by": "chat-c"}
    step = _record("kirocrew", selection=(), bare=True)
    records["taskrunner:t_1:task1"] = step
    records["taskrunner:t_1:runtime"] = step
    caller = _record("kirocrew", selection=("github",))
    monkeypatch.setattr(
        subagent_persistence, "read_state", lambda i: {"parent_session": "dashboard:p"}
    )
    monkeypatch.setattr(
        workflow_memory,
        "read_binding",
        lambda run_id, **_kw: (
            {"execution_context": caller.to_record()} if run_id == "wf_1" else None
        ),
    )

    assert sel.starter_ceiling(key) == ceiling


def test_a_scoped_task_step_whose_caller_has_every_server_is_told_what_it_lacks(world):
    """The run's persisted record is the step's own; read as a ceiling it would empty
    the block, and the step could not say what to name on a re-run."""
    records, _meta, builder = world
    step = _record("kirocrew", selection=(), bare=True)
    records["taskrunner:t_1:task1"] = step
    records["taskrunner:t_1:runtime"] = step

    told = _told(builder, "taskrunner:t_1:task1", None)

    assert {"github", "puppeteer", "slack"} <= set(told)

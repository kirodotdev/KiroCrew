"""The runtime fabric's half of a workflow step's session: the step's own MCP servers
bound to its session key, and the agent-budget slot its turn borrows from the run.

Loaded only with the runtime fabric on: ``workflow_memory.WorkflowScope.prepare``,
``workflows.agent_exec``, ``workflows.agent_pool`` and ``workflows.service`` read the
switch first and import this module only on that branch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from kiro_crew.execution_context import ExecutionContext


def bind_step(
    key: str,
    execution: ExecutionContext,
    step_agent: str | None,
    mcp_servers: list[str] | None,
    backend: str | None,
    session: str | None = None,
    cwd: str | None = None,
) -> None:
    """:meth:`WorkflowScope.prepare`'s bind with the runtime fabric on. Blocking.

    A named *session* keeps the record its first call bound: a later call that names
    no servers reuses it, and one whose servers differ is refused
    (``mcp_servers_fixed``), since a session's servers are set on its first call.
    """
    from kiro_crew import automated_mcp_scope
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.worker_mcp_selection import FIXED_CODE, SelectionRefused, always_kept, parse
    from kiro_crew.workflow_memory import bind_session_execution

    if step_agent is not None:
        first = None
        if session is not None:
            try:
                first = read_session_execution(key)
            except (OSError, ValueError):
                first = None
            if first is not None and first.store != execution.store:
                first = None
            if first is not None and mcp_servers is None:
                return
        if first is not None:
            # Its first call checked the names in its own dir: compare, never re-check here.
            kept = always_kept(step_agent, first.mcp_bare)
            if first.mcp_selection == tuple(sorted(set(parse(mcp_servers) or ()) - kept)):
                return
            raise SelectionRefused(
                f"workflow session {session!r} already has its MCP servers: they are set "
                f"on its first call. Leave mcp_servers out on its later calls, or use "
                f"another session",
                FIXED_CODE,
            )
        execution = automated_mcp_scope.step_execution(
            execution, mcp_servers, agent=step_agent, backend=backend, cwd=cwd
        )
    else:
        # The turn's own re-bind (no *step_agent*) after a step's prepare: a session
        # that already holds a record of this run's store keeps it, whatever it is,
        # so the run's wider record never replaces a step's. Another store still
        # raises in the bind below.
        try:
            current = read_session_execution(key)
        except (OSError, ValueError):
            current = None
        if current is not None and current.store == execution.store:
            return
    bind_session_execution(key, execution)


def note_run_child(key: str, run_id: str) -> None:
    """*key*'s turns run on a slot its run reserved (``agent_budget.workflow_run_key``)."""
    from kiro_crew.agent_budget import AGENT_BUDGET, workflow_run_key

    AGENT_BUDGET.note_parent(key, workflow_run_key(run_id))


def run_parent(run_id: str) -> str:
    """The budget key a pooled worker's turns borrow from."""
    from kiro_crew.agent_budget import workflow_run_key

    return workflow_run_key(run_id)


def parent_of(key: str) -> str:
    """The budget key *key*'s turns borrow from now, ``""`` for none."""
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.messaging.link import canonical_key

    return AGENT_BUDGET._parent_of(canonical_key(key)) or ""


def relink(key: str, budget_parent: str) -> None:
    """Giving the slot back dropped *key*'s link; its next claim borrows from the run."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    AGENT_BUDGET.note_parent(key, budget_parent)


async def claim_turn(sessions: Any, key: str, budget_parent: str) -> None:
    """Take *key*'s agent-budget slot for one turn, as the run's child."""
    from kiro_crew.agent_budget import AGENT_BUDGET, PRIORITY_CHILD
    from kiro_crew.claims_fabric import claim_throttle
    from kiro_crew.turn_class import engine_price

    if budget_parent:
        relink(key, budget_parent)
    own = engine_price(key, None, False)  # asked when it is granted
    who = await claim_throttle(sessions, key)
    await AGENT_BUDGET.acquire(key, priority=PRIORITY_CHILD, own_engine=own, throttle=who)


def give_back(key: str) -> None:
    """Give *key*'s slot back between tasks (``AgentBudget.give_back``)."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    AGENT_BUDGET.give_back(key)


async def prepare_step(
    memory_scope: Any,
    context_builder: Any,
    key: str,
    opts: dict,
    default_agent: Optional[str],
    backend_kwargs: dict,
    session: Optional[str],
    cwd: Optional[str],
) -> None:
    """Bind the step's own record to *key* (``WorkflowScope.prepare`` with its
    ``step_agent``, MCP servers, backend, named session and start dir)."""
    await memory_scope.prepare(
        context_builder,
        key,
        step_agent=opts.get("agent") or default_agent or "",
        mcp_servers=opts.get("mcp_servers"),
        backend=backend_kwargs.get("backend_override"),
        session=session,
        cwd=cwd,
    )

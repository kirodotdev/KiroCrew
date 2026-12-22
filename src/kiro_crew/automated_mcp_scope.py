"""What MCP servers a session automation starts carries: the one place it is decided.

A session a person opens carries every server of its agent, as before. A session
that automation starts (a worker another session opens, a ``spawn_run`` or
``spawn_sub_agents`` sub-agent, a workflow or task-runner step) carries its kind's
kept set plus the servers its starter names in ``mcp_servers``. The primitives (the
record fields, the narrowing of a spec, the kept set, the gate) are
:mod:`kiro_crew.worker_mcp_selection`'s; this module decides, per kind, what a start
takes when its starter names nothing and checks what it names.

Rules held here:

* **Only the agents Kiro Crew builds from the person's MCP page are narrowed by
  default** (:func:`narrowed_templates`: the default agent and its worker mirror). A
  start on any other agent keeps that agent's own servers: its author named them. A
  starter's list narrows any agent.
* **A child never gets more than its starter.** The names are checked against the
  child's spec narrowed by the selection it inherits (``derive_execution`` copies
  it), so a name its starter lacks is refused.
* **Per kind** (:func:`start_default`): a worker keeps what it needs to talk to its
  conductor, or the narrowing of the session that opened it; a sub-agent keeps the same set, of which the default agent carries only
  ``kirocrew-core``; a step keeps nothing (``mcp_bare``): it reports by its reply.
* **Positive backend set.** Off ``worker_mcp_selection.SELECTION_BACKENDS`` a list is
  refused and a default keeps every server, with a note saying so. A sub-agent's or
  step's default is taken on KAS only: on claude, codex and pi it keeps every server.
* **Never silent.** The starter's reply carries ``mcp_servers_left_out`` (or the
  note), and the child's ``[WORKER MCP]`` not-given block
  (``context_assembly.worker_mcp``).
* **Stateless.** Everything is on the child's execution record.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: A session another session opens (``session_create``, ``work_dispatch``).
KIND_WORKER = "worker"
#: A ``spawn_run`` or ``spawn_sub_agents`` run.
KIND_SUBAGENT = "subagent"
#: A workflow ``ctx.agent()`` step or a task-runner step.
KIND_STEP = "step"


#: The task-run sources whose steps take the step default when nothing is named: an
#: agent's own ``task_run`` call. A cron turn's call (``cron``) is not one: the job was
#: written to run unattended with the servers its agent has, and nobody is there to name
#: what a step turns out to miss, so its run keeps them unless it names some. Every other
#: source (``chat`` for ``/task run``, ``dashboard`` for the Tasks page, ...) is a surface
#: a person starts a run from, and none of them can name servers.
AGENT_TASK_SOURCES = frozenset({"mcp"})


def scopes_task_run(source: str, names: object) -> bool:
    """Whether a task run's steps take the step default (:func:`step_execution`): a
    run an agent starts by tool outside a cron turn, or any run that names servers. A run
    a cron turn starts, or a person from a surface that cannot name them, keeps its
    servers, as before."""
    return source in AGENT_TASK_SOURCES or names is not None


def narrowed_templates() -> frozenset[str]:
    """The agents an automated start narrows when its starter names nothing: the
    ones whose servers come from the person's MCP page
    (``template_mcp_additions.DEFAULT_TEMPLATES``)."""
    from kiro_crew.template_mcp_additions import DEFAULT_TEMPLATES

    return DEFAULT_TEMPLATES


def run_member(execution: Any) -> str | None:
    """The Bot whose run *execution* is, ``None`` for a run that is no Bot's.

    Its ``member_id``, or for a record that names its Bot by the selection alone (a
    Bot with no persisted id: ``selection_kind == "member"``, as
    ``ExecutionContext.with_template`` describes) that ``selection_name``. A crew
    member is a Bot. The *member* :func:`start_default` takes.
    """
    member = getattr(execution, "member_id", None)
    if member:
        return str(member)
    if getattr(execution, "selection_kind", "") != "member":
        return None
    return str(getattr(execution, "selection_name", "") or "") or None


def start_default(
    kind: str,
    template: str,
    *,
    caller_agent: str = "",
    crew: str | None = None,
    member: str | None = None,
) -> tuple[tuple[str, ...], bool] | None:
    """``(selection, bare)`` a start of *kind* on *template* takes when its starter
    names nothing, or ``None`` to keep every server.

    A worker's default is ``worker_mcp_selection.takes_default``'s, a Bot's own
    worker's (*crew*) included: its kit is what a list or a grant is checked against.
    Any other start for a Bot takes none: *crew* names the Bot whose own worker a child
    is, *member* the Bot whose run it is (:func:`run_member`). With the Runtime Fabric
    off no start takes one: every server, as on main.
    """
    if not runtime_fabric_on():
        return None
    if kind == KIND_WORKER:
        return ((), False) if sel.takes_default(caller_agent, template, crew) else None
    if crew or member or template not in narrowed_templates():
        return None
    return ((), kind == KIND_STEP)


def child_selection(
    kind: str,
    raw: object,
    execution: Any,
    *,
    template: str,
    backend: str,
    spec: Any,
    caller_agent: str = "",
    crew: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    """*execution* (the child's record, already carrying any selection it inherits)
    with the selection its start takes, and the reply keys that say so.

    *raw* is the starter's ``mcp_servers`` (``None`` for none); *template* is the
    agent the child runs and *spec* its spec. Blocking (the caller reads *spec*).
    Raises ``worker_mcp_selection.SelectionRefused`` for a malformed list, a name the
    child cannot have, or a selection its backend cannot carry. With the Runtime Fabric
    off nothing is applied, checked or answered: the child keeps every server and a
    named list is ignored, as on main.
    """
    if not runtime_fabric_on():
        return execution, {}
    names = sel.parse(raw)
    # The starter's selection without its grants: a grant lasts for the session it
    # was given to and never reaches a child it opens.
    inherited = getattr(execution, "mcp_selection", None)
    inherited_bare = sel.bare_of(execution)
    if getattr(execution, "mcp_granted", ()):
        execution = replace(execution, mcp_granted=())
    member = run_member(execution)
    bare = kind == KIND_STEP and template in narrowed_templates()
    if names is None:
        default = start_default(kind, template, caller_agent=caller_agent, crew=crew, member=member)
        if kind == KIND_WORKER and inherited is not None:
            # A worker a narrowed session opens keeps that session's narrowing.
            default = None
        if default is None:
            if inherited is not None:
                # A narrowed starter's child keeps its narrowing, so it must run
                # where a selection holds.
                sel.check_backend(backend)
            return execution, {}
        # A sub-agent or step defaults only on KAS: on claude, codex and pi the harness
        # mounts servers from its own config, which the gate cannot tell from Crew's,
        # so a start that names nothing keeps every server there, as on main.
        takes = kind == KIND_WORKER or backend == ACP_BACKEND_KAS
        if backend not in sel.SELECTION_BACKENDS or not takes:
            if inherited is not None:
                # The child keeps the starter's narrowing: say what it carries.
                sel.check_backend(backend)
                note = sel.inherited_note(spec, inherited, inherited_bare)
                return execution, {"mcp_servers_note": note}
            return execution, {"mcp_servers_note": sel.default_note(backend)}
        names, bare = default
    # A bare starter's child is bare: it keeps nothing the starter did not have, so
    # even Kiro Crew's own servers are names it takes only from the starter's set.
    bare = bare or (inherited is not None and inherited_bare)
    sel.check_backend(backend)
    valid = sel.offer(spec, inherited, inherited_bare, bare=bare)
    chosen = sel.validate(names, valid, template, bare)
    receipt = sel.left_out_receipt(valid, chosen)
    return replace(execution, mcp_selection=chosen, mcp_granted=(), mcp_bare=bare), receipt


def read_child_spec(template: str, backend: str, cwd: Any, *, named: bool) -> Any:
    """The spec a child on *template* runs, as ``worker_capabilities`` reads it. Blocking.

    A mirror that cannot be verified (``agent.DerivedSpecStale``) refuses a start
    later, at its own spawn gate; for a default (*named* false) the selection does not
    need the spec, so it reads as ``None`` here and the receipt lists nothing. A
    starter's list does need it, so the error is raised then.
    """
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk.worker_session_spec import worker_session_spec

    try:
        return worker_session_spec(template, backend, cwd)
    except DerivedSpecStale:
        if named:
            raise
        return None


def step_execution(
    execution: Any, names: object, *, agent: str = "", backend: str | None = None, cwd: Any = None
) -> Any:
    """The execution record a workflow or task-runner step binds. Blocking.

    *execution* is its run's record; *names* the step's (or run's) ``mcp_servers``,
    ``None`` for none; *agent* the step's agent (``""``: the run's template). A record
    that is already a step's (``mcp_bare``) is kept as is when nothing is named, so a
    restored run and a step under a step keep the set they were given. A step on an
    agent the person wrote, with nothing named and nothing inherited, binds
    *execution* itself. *cwd* is where the step starts: its names are checked against
    that dir's spec. Raises ``SelectionRefused`` as :func:`child_selection` does.
    """
    return _step_scope(execution, names, agent, backend, cwd)[0]


def run_dir(runner: Any, picked: str, spec_path: str | Path) -> str:
    """Where a task run's steps start, as ``TaskRunner.run`` picks it: the run's own
    workspace *picked*, the configured one, else the runner's folder for the spec."""
    base = picked.strip() or runner._workspace_dir or runner._work_dir / Path(spec_path).stem
    return str(Path(base).expanduser())


def step_receipt(
    execution: Any,
    names: object,
    *,
    agent: str = "",
    backend: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """The reply keys naming what a step :func:`step_execution` scopes is left
    without (``mcp_servers_left_out``, ``mcp_servers_left_out_more``), ``{}`` for a
    step that keeps every server or is bound as it is. Blocking; raises as
    :func:`step_execution` does."""
    return _step_scope(execution, names, agent, backend, cwd)[1]


def _step_scope(
    execution: Any, names: object, agent: str, backend: str | None, cwd: str | None
) -> tuple[Any, dict[str, Any]]:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mate_worker import subagent_start_backend

    if execution is None or (names is None and sel.bare_of(execution)):
        return execution, {}
    template = agent or execution.template_id
    if (
        names is None
        and sel.selection_of(execution) is None
        and start_default(KIND_STEP, template, member=run_member(execution)) is None
    ):
        return execution, {}
    start_backend = subagent_start_backend(KiroCrewConfig.load(), execution, backend)
    spec = read_child_spec(template, start_backend, cwd, named=names is not None)
    return child_selection(
        KIND_STEP, names, execution, template=template, backend=start_backend, spec=spec
    )


async def run_reply_keys(
    execution: Any,
    names: object = None,
    *,
    agent: str = "",
    session_key: str = "",
    cwd: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """:func:`step_receipt` for a run's start reply, off the loop.

    *execution* is the run's record; with none, the record *session_key* holds is
    captured (``workflow_memory.capture_execution``). *cwd* answers where the run's steps
    start (:func:`run_dir`). ``{}`` when it cannot be read:
    the run has already started, so its reply never fails on this.
    """

    def read() -> dict[str, Any]:
        record = execution
        if record is None and session_key:
            from kiro_crew.workflow_memory import capture_execution

            record = capture_execution(session_key)
        return step_receipt(record, names, agent=agent, cwd=cwd() if cwd else None)

    try:
        return await asyncio.to_thread(read)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.debug("a run's MCP receipt could not be read", exc_info=True)
        return {}

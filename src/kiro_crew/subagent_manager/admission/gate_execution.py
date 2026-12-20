"""The execution a spawn runs under (its memory store, identity, template and app), and
the two memory-gate readings this line adds: the KAS shared start price and the lifted
spawn floor.

``resolve_spawn_execution`` captures it before the spawn queues or awaits anything,
from the stored context of a re-entry, the record of the run a continuation resumes, or
the parent session; ``spawn_impl`` and the facade's off-loop admission both call it.

A function here whose first parameter is ``self`` is a ``_GateMixin`` method: the class
binds it under the same name in ``admission/gate.py``. It does not end in ``_impl``, so
it runs on this module's own globals and imports every name it uses inside its body.

The manager fields this module uses. Writes: none. Reads: ``_sessions``, and
``_get_parent_runtime`` through ``_manager``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext
    from .gate import _GateMixin


def resolve_spawn_execution(
    self: _GateMixin,
    *,
    parent_session_key="",
    agent="",
    conversation_key="",
    memory_store="",
    app="",
    crew="",
    target_member=None,
    _memory_mode="persistent",
    _execution_context=None,
    _record=...,
    _inherited_selection=None,
) -> ExecutionContext:
    """Resolve routing on-loop; async admission supplies its off-loop record read."""
    from dataclasses import replace

    from kiro_crew.config.loader import KiroCrewConfig, member_template_id
    from kiro_crew.execution_context import (
        ExecutionContext,
        derive_execution,
        execution_from_record,
        read_session_execution,
        recordless_parent_execution,
    )

    execution: ExecutionContext | None
    if _execution_context is not None:
        execution = execution_from_record({"execution_context": _execution_context})
    elif conversation_key:
        from kiro_crew.subagent_persistence import read_run_execution

        execution = (
            read_run_execution(conversation_key.removeprefix("subagent:"))
            if _record is ...
            else _record
        )
        if execution.selection_kind == "member" and not agent:
            # Refresh ordinary persona/capability selection for this new
            # invocation, while retaining the original memory identity.
            from kiro_crew.execution_context import member_config_for_id

            config = KiroCrewConfig.load()
            if execution.member_id is not None:
                alias, selected = member_config_for_id(config, execution.member_id)
            else:
                alias = execution.selection_name
                selected = config.agents.get(alias)
                if selected is None:
                    raise ValueError("selected member is unavailable")
            execution = replace(
                execution,
                template_id=member_template_id(selected),
                selection_name=alias,
            )
    else:
        execution = read_session_execution(parent_session_key) if _record is ... else _record
        if execution is None:
            inherited = ("template", "")
            if parent_session_key and not agent:
                inherited = (
                    self._manager._sessions.get_agent_selection(parent_session_key)
                    if _inherited_selection is None
                    else _inherited_selection
                )
            execution = recordless_parent_execution(
                inherited,
                agent=agent,
                memory_store=memory_store,
                memory_mode=_memory_mode,
                app=app,
            )
        execution = derive_execution(
            execution,
            target_member=target_member or crew or None,
            requested_mode=_memory_mode,
        )
    execution = execution.with_mode(_memory_mode)
    if not agent and not conversation_key:
        # A crewmate selected with no agent named runs on its worker, never on
        # the conductor its chat runs on: the conductor's spec lives in the
        # crewmate folder, so it is no agent a sub-agent can load by name. A
        # continuation keeps the record its run already published.
        from kiro_crew.mate_worker import spawn_worker_execution

        execution = spawn_worker_execution(execution) or execution
    if agent and not conversation_key:
        if not crew and not target_member:
            # The delegate split: the parent's store and identity, the selected
            # template's namespace. A member with no persisted id has no
            # identity field, so its child is a plain template run on the
            # parent's store (the `session_create` arm keeps that member's
            # selection instead; the record cannot say "this member, under
            # that template" on either path).
            execution = execution.with_template(agent, agent)
        else:
            execution = replace(execution, template_id=agent)
    if execution.app and app and execution.app != app:
        raise ValueError("subagent app ownership does not match its parent")
    app = execution.app or app
    if execution.app != app:
        execution = replace(execution, app=app)
    return execution


def lean_price(self: _GateMixin, parent_session_key: str, dedicated_gb: float) -> float:
    """What a sub-agent starting on *parent_session_key*'s process is priced at.

    On a KAS parent, one more session on a live engine
    (``agent_budget.shared_session_price_gb``, the budget's own figure); elsewhere the
    spawn gate's shared price of the *dedicated_gb* projection (``_shared_start_price_gb``,
    read off the ``subagent`` facade so a patch there reaches it). With the runtime
    fabric off, always the latter: main's price.
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.subagent import _shared_start_price_gb

    if not runtime_fabric_on():
        return _shared_start_price_gb(dedicated_gb)
    from kiro_crew.agent_budget import shared_session_price_gb  # noqa: PLC0415 -- on only

    host = self._manager._get_parent_runtime(parent_session_key)
    return shared_session_price_gb(host) or _shared_start_price_gb(dedicated_gb)


def floor_lifted(self: _GateMixin, floor_gb: float | None) -> bool:
    """Whether the spawn floor *floor_gb* is lifted (``limits_off.MEMORY_GATE``, off by
    default on this line): only at its shipped default. *floor_gb* is the floor the gate
    prices from (``KiroCrewConfig.load()``), so a value the operator set wherever that
    load reads it keeps the floor, and ``None`` (an unreadable config) keeps it too.
    Never with the runtime fabric off."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    from kiro_crew import limits_off  # noqa: PLC0415 -- on only

    return (
        floor_gb is not None
        and limits_off.lifted(limits_off.MEMORY_GATE)
        and floor_gb == limits_off._default("agent.spawn_min_memory_gb")
    )

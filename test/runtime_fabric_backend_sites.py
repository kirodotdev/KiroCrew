"""The runtime fabric's rows of ``test_spawn_backend_positions._POSITIONS``.

Every call site of a backend or session primitive in a module only this branch adds,
with its disposition. Kept in a module of its own, so main's test file differs from
main by one line; the values are that file's ``READER``, ``INTERNAL`` and ``CHECKED``
strings.
"""

from __future__ import annotations

_CHECKED = "delegated, checked"
_READER = "reader only"
_INTERNAL = "session layer itself"

FABRIC_SITES: dict[tuple[str, str, str], str] = {
    # A warm worker's conversation made ahead of its step: judged at the step's start,
    # before its first prompt (``_WorkflowSessionWorker.reset``'s prepared path).
    ("workflows/agent_pool.py", "_WorkflowSessionWorker.prepare_reuse", "new_conversation"): (
        _CHECKED
    ),
    # Reads of the backend a start would select, deciding nothing themselves.
    ("automated_mcp_scope.py", "_step_scope", "subagent_start_backend"): _READER,
    ("dashboard/continue_mcp_grant.py", "_grant", "subagent_start_backend"): _READER,
    ("dashboard/spawn_mcp_scope.py", "_scoped", "subagent_start_backend"): _READER,
    (
        "subagent_manager/admission/start_backend.py",
        "spawn_backend",
        "subagent_start_backend",
    ): _READER,
    ("worker_mcp_selection.py", "_run_backend_refusal", "subagent_start_backend"): _READER,
    # The switch-on bodies of ``claims.get_or_create`` and ``runtimes.open_task_session``,
    # called only from those two (``session_parts``).
    ("claims_fabric.py", "_get_or_create_held", "get_or_create"): _INTERNAL,
    ("claims_fabric.py", "open_task_session", "open_task_session"): _INTERNAL,
}

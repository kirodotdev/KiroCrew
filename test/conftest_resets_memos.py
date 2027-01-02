"""Per-test resets of module-level memos and caches, each fresh for every test.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

#: ``(module, memo)``: each memo is keyed on a path, a session key or a data home that
#: tests reuse, so an answer one test left would answer for the next test's own.
_MEMOS = (
    ("kiro_crew.acp.chat_runtime_sharing_fabric", "_LAST_KAS_READY"),
    ("kiro_crew.apps.declared_agents_fabric", "_DECLARED_MEMO"),
    ("kiro_crew.config.load_memo", "_memo"),
    ("kiro_crew.cron_wake_fabric", "_RUN_OF"),
    ("kiro_crew.ledger_wake_fabric", "_RATE_MEMO"),
    ("kiro_crew.turn_class", "_CACHE"),
)


@per_test_guard
def _fresh_keyed_memos(_floor_monkeypatch):
    """Give each test empty copies of the memos in :data:`_MEMOS`.

    Only an imported module can hold one, so a run that never imports it pays nothing
    and is not made to import it.
    """
    for module_name, memo in _MEMOS:
        module = sys.modules.get(module_name)
        if module is not None:
            _floor_monkeypatch.setattr(module, memo, {})


#: ``(module, name)``: a container emptied in place, so a facade that binds the same
#: object (``kiro_crew.agent._SCANNED_NAMES``, ``session_create_fabric._LEDGER_EXEMPT_USED``)
#: is emptied with it. Each is empty at import.
_CONTAINERS = (
    ("kiro_crew.acp.fabric_kas_hook_coverage", "_HELD_GRANTS"),
    ("kiro_crew.acp.kas_mcp_list_ask", "_IN_FLIGHT"),
    ("kiro_crew.acp.kas_mcp_session_scope", "_OWNER_GENERATIONS"),
    ("kiro_crew.acp.kas_mcp_session_scope", "_PARENT_SCOPES"),
    ("kiro_crew.acp.kas_mcp_session_scope", "_RUN_SCOPES"),
    ("kiro_crew.acp.session_provider_new_conversation", "_ENDING"),
    ("kiro_crew.acp.fabric_liveness_proc", "_last_scans"),
    ("kiro_crew.acp.fabric_liveness_proc", "_running_scans"),
    ("kiro_crew.acp.fabric_liveness_proc", "_running_walks"),
    ("kiro_crew.acp.fabric_liveness_proc", "_tree_samples"),
    ("kiro_crew.acp.fabric_liveness_proc", "_tree_pruned"),
    ("kiro_crew.acp.fabric_liveness_proc", "_tree_walk_locks"),
    ("kiro_crew.acp.front_upgrade_fabric", "_MOVED"),
    ("kiro_crew.acp.mcp_start_history_fabric", "_FAILING_SINCE"),
    ("kiro_crew.acp.mcp_start_history_fabric", "_UP"),
    ("kiro_crew.agent_parts.spec_lookup", "_SCANNED_NAMES"),
    ("kiro_crew.context_turn_fabric", "_PROBE_HELD"),
    ("kiro_crew.dashboard.chat_turn.turn_marker", "_TURN_OBSERVERS"),
    ("kiro_crew.dashboard.create_rate_limit_fabric", "_waiters"),
    ("kiro_crew.dashboard.open_tabs_fabric", "_GATEWAY"),
    ("kiro_crew.dashboard.setup_failure_report", "_IN_FLIGHT"),
    ("kiro_crew.dashboard.work_dispatch_batch", "_TASKS"),
    ("kiro_crew.execution_context_fabric", "_LOST_LOGGED"),
    ("kiro_crew.fabric_session_create", "_LEDGER_EXEMPT_USED"),
    ("kiro_crew.fabric_session_create", "_EDGE_WRITTEN"),
    ("kiro_crew.hook_audit_fabric", "_trips"),
    ("kiro_crew.mcp_gateway.backend_record", "_TARGET"),
    ("kiro_crew.mcp_gateway.backend_record", "_WRITER"),
    ("kiro_crew.mcp_gateway.backend_record", "_ASKS"),
    ("kiro_crew.mcp_gateway.folder_scope", "_FOLDERS"),
    ("kiro_crew.mcp_gateway.gatewayd_fabric", "_AWAITS_LISTENER"),
    ("kiro_crew.mcp_gateway.gatewayd_fabric", "_SERVERS_TO_COME"),
    ("kiro_crew.mcp_gateway.folder_scope_fabric", "_RUNTIMES"),
    ("kiro_crew.mcp_gateway.http_front", "_GRANTS"),
    ("kiro_crew.mcp_gateway.http_front", "_REVOKED_STUBS"),
    ("kiro_crew.mcp_gateway.http_per_chat", "_COPIES"),
    ("kiro_crew.mcp_gateway.http_per_chat", "_HOLDERS"),
    ("kiro_crew.mcp_gateway.http_session", "_GRANTED"),
    ("kiro_crew.acp.kas_deferral_share_fabric", "_GROUPS"),
    ("kiro_crew.acp.kas_deferral_share_fabric", "_LAST"),
    ("kiro_crew.acp.abandoned_load_fabric", "_CLOSING"),
    ("kiro_crew.agent_scratch_trees_fabric", "_FILES_UNSAVED"),
    ("kiro_crew.kas_session_end_fabric", "_ENDING"),
    ("kiro_crew.mcp_gateway.http_session", "_KEPT_STUBS"),
    ("kiro_crew.mcp_gateway.http_session", "_PASS_TOLD"),
    ("kiro_crew.mcp_gateway.http_session", "_UNREVOKED"),
    ("kiro_crew.mcp_gateway.per_chat_copy", "_LIVE_SCOPES"),
    ("kiro_crew.mcp_gateway.per_chat_copy", "_WRAP_REAPS"),
    ("kiro_crew.mcp_gateway.per_chat_record", "_HELD"),
    ("kiro_crew.mcp_gateway.per_chat_record", "_SIZES"),
    ("kiro_crew.metrics.schema_fabric", "_UNCHANGED"),
    ("kiro_crew.proc_walk_shared", "_RECENT"),
    ("kiro_crew.providers.chat_share_fabric", "_FRESH_MCP_FAILURES"),
    ("kiro_crew.runtime_recovery_fabric", "_aimed"),
    ("kiro_crew.runtime_recovery_fabric", "_streak_at"),
    ("kiro_crew.runtime_recovery_fabric", "_streak_key"),
    ("kiro_crew.runtime_recovery_fabric", "_wave_of"),
    ("kiro_crew.runtime_recovery_fabric", "_waves"),
    ("kiro_crew.session_scratch_fabric", "_EARLIER"),
    ("kiro_crew.session_scratch_fabric", "_FOLDERS"),
    ("kiro_crew.session_scratch_fabric", "_PARENTS"),
    ("kiro_crew.turn_facts_fabric", "_WRITTEN"),
    ("kiro_crew.turn_timing_probe", "_samples"),
    ("kiro_crew.work_ledger_store", "_RESOLVED_MEMO"),
)

#: ``(module, name)``: a dict whose every key is put back to ``None``; turn timing's
#: armed stack window would otherwise refuse each later test's window.
_KEYS_TO_NONE = (("kiro_crew.turn_timing_probe", "_state"),)

#: ``(module, name)``: a memo that is ``None`` at import and filled on first use.
_NONE_AT_IMPORT = (
    ("kiro_crew.agent_scratch_trees_fabric", "_INDEX_PARSED"),
    ("kiro_crew.dashboard.chat_eager_spawn_fabric", "_SEM"),
    ("kiro_crew.gateway_rest_fabric", "_gateway"),
    ("kiro_crew.limits_off", "_DEFAULTS"),
    ("kiro_crew.poll_clock_fabric", "_gateway"),
)

#: ``(module, name)``: a count that product code rebinds through ``global`` and that is
#: ``0`` at import; a high one would make the next test's first prune or sweep wait.
_ZERO_AT_IMPORT = (
    ("kiro_crew.agent_scratch_trees_fabric", "_ROWS_AT_LAST_PRUNE"),
    ("kiro_crew.agent_scratch_trees_fabric", "_LIVE_AT_LAST_SWEEP"),
)

#: ``(module, name, attribute)``: a count on an instance other modules hold, set to ``0``.
_COUNTS_TO_ZERO = (("kiro_crew.cpu_lane", "THREAD_GATE", "people"),)

#: ``(module, name)``: a dict put back to the keys and values it holds at import, so a
#: key a test added is gone and a value it changed is as it was.
_DICTS_AT_IMPORT = (
    (
        "kiro_crew.mcp_gateway.http_front",
        "_STATE",
        {"port": 0, "runner": None, "serve": None, "calls": 0},
    ),
)

#: ``(module, name, class)``: an instance replaced by a fresh one of its class; the
#: batch start lane holds an ``asyncio.Lock`` bound to the loop that first used it.
_FRESH_INSTANCES = (
    ("kiro_crew.dashboard.work_dispatch_batch", "STARTS", "_Starts"),
    ("kiro_crew.mcp_gateway.http_front_carry", "_FILE", "_File"),
)


def _to_import_state() -> None:
    for module_name, name in _CONTAINERS:
        module = sys.modules.get(module_name)
        if module is not None:
            getattr(module, name).clear()
    for module_name, name in _NONE_AT_IMPORT:
        module = sys.modules.get(module_name)
        if module is not None:
            setattr(module, name, None)
    for module_name, name in _ZERO_AT_IMPORT:
        module = sys.modules.get(module_name)
        if module is not None:
            setattr(module, name, 0)
    for module_name, name, attribute in _COUNTS_TO_ZERO:
        # From the namespace: a stand-in module that records each read has no such name.
        holder = getattr(sys.modules.get(module_name), "__dict__", {}).get(name)
        if holder is not None:
            setattr(holder, attribute, 0)
    for module_name, name, at_import in _DICTS_AT_IMPORT:
        module = sys.modules.get(module_name)
        if module is not None:
            table = getattr(module, name)
            table.clear()
            table.update(at_import)
    for module_name, name in _KEYS_TO_NONE:
        module = sys.modules.get(module_name)
        if module is not None:
            getattr(module, name).update(dict.fromkeys(getattr(module, name)))
    for module_name, name, cls in _FRESH_INSTANCES:
        module = sys.modules.get(module_name)
        if module is not None:
            setattr(module, name, getattr(module, cls)())


@per_test_guard
def _fresh_fabric_caches():
    """Put the caches in :data:`_CONTAINERS`, :data:`_NONE_AT_IMPORT`,
    :data:`_KEYS_TO_NONE`, :data:`_ZERO_AT_IMPORT`, :data:`_COUNTS_TO_ZERO`,
    :data:`_DICTS_AT_IMPORT` and :data:`_FRESH_INSTANCES` back as import left them.

    Each is keyed on a session key, a grant token, a path, a pid or a prompt that tests
    reuse, or holds an asyncio object bound to the loop of the test that made it, so a
    value one test left would answer for the next. Done before and after each test, and
    only for an imported module, so a run that never imports one pays nothing.
    """
    _to_import_state()
    try:
        yield
    finally:
        _to_import_state()

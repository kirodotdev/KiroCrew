"""Seeding the edition's MCP servers into a spec being built.

Kept apart from the MCP source merge, which re-exports
:func:`seed_edition_servers`; callers reach it through ``kiro_crew.agent``.
"""

from __future__ import annotations

from kiro_crew import agent as agent_mod
from kiro_crew import user_json
from kiro_crew.env import emit_env, expand_env_values
from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys
from kiro_crew.mcp_provenance import record_edition_env


def seed_edition_servers(mcp: dict) -> None:
    """Add each edition server *mcp* does not name yet, with the store's env for it.

    Every spec ``build_agent_config`` builds is seeded here, so one derived from it
    (a Bot's worker, research, the team lead) runs an edition server with the env
    the user set on it in ``~/.kiro/crew/mcp.json``, by the rule the default spec's
    store merge applies: the store's keys win, and a shipped key the store leaves
    out is kept. That env is emitted as ``mcp_sources.resolve_mcp_servers`` emits
    the default spec's. The shipped keys kept are recorded as the rebuild's own
    (:data:`~kiro_crew.mcp_provenance.EDITION_ENV_KEY`), at the value written, so
    they follow the edition when a later install moves them.

    A store key holding a ``secret://`` reference is left out, so the shipped
    value for it, if any, stands. The reference resolves only where the
    MCP gateway starts the server for a session, and a spec several agents'
    sessions run cannot know that: some are handed no gateway stub and would start
    the server with the literal reference. The default spec's rebuild decides it
    for that spec from its own routing.
    """
    pending = {n: s for n, s in agent_mod._extra_mcp_servers().items() if n not in mcp}
    if not pending:
        return
    store = user_json.load_mcp_servers(agent_mod._user_dir() / "mcp.json", settled=True)
    for name, shipped in pending.items():
        entry = dict(shipped)
        shipped_env = shipped.get("env")
        owned = set(shipped_env) if isinstance(shipped_env, dict) else set()
        own = store.get(name)
        store_env = own.get("env") if isinstance(own, dict) else None
        if isinstance(store_env, dict):
            vaulted = secret_reference_keys(store_env)
            user_env = {k: v for k, v in store_env.items() if k not in vaulted}
            merged = {**(shipped_env if isinstance(shipped_env, dict) else {}), **user_env}
            entry["env"] = emit_env(expand_env_values(merged, server=name))
            owned -= set(user_env)
        record_edition_env(entry, owned)
        mcp[name] = entry

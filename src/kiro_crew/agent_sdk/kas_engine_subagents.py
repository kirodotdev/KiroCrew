"""What the operating-contract renderer reads of the ``kas_subagents`` feature preview.

The agent-SDK boundary in front of ``acp.kas_engine_subagents``: the switch's
contract reading and the one sentence it swaps, and the line naming the agents a KAS
chat starts with ``spawn_sub_agents`` instead. Only ``context_assembly.agent_spec``
imports it, so the switch keeps exactly two readers (the KAS projection and the
contract).
"""

from __future__ import annotations

from kiro_crew.acp.kas_engine_subagents import (
    DEFAULT_AGENT,
    SPAWN_SUB_AGENTS_SENTENCE,
    contract_engine_subagent_mode,
    contract_names_engine_subagents,
    spawn_instead_line,
    sub_agents_sentence,
    with_engine_sentence,
)

__all__ = [
    "DEFAULT_AGENT",
    "SPAWN_SUB_AGENTS_SENTENCE",
    "contract_engine_subagent_mode",
    "contract_names_engine_subagents",
    "spawn_instead_line",
    "sub_agents_sentence",
    "with_engine_sentence",
]

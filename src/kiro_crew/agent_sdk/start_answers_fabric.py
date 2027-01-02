"""Whether a chat can begin before this start's round over its MCP servers is done.

Loaded only with the runtime fabric on. The answer depends on the harness that runs the
chat, so application code (``dashboard.cautious_boot_fabric``) asks it here.
"""

from __future__ import annotations


def chats_need_the_answers() -> bool:
    """Whether a chat begun before the round is over can lack something for its life. BLOCKING.

    On Kiro Agent a hook or a deny rule on one tool can do that. Another harness may mount a
    server by what its last check since this start said (``acp.mcp_relay_launch``), so with one
    in any role the start waits as it does with the switch off.
    """
    from kiro_crew.acp.fabric_kas_hook_coverage import a_rule_reads_tool_lists
    from kiro_crew.agent_sdk.kas_bundle import kas_selected_for_every_role

    return not kas_selected_for_every_role() or a_rule_reads_tool_lists()

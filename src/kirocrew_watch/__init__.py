"""``kirocrew-watch``: an MCP server that turns sources with no events into MCP events.

GitHub, GitLab, Azure DevOps and Bitbucket send no MCP events, so this server polls
them through the monitor providers (``kiro_crew.monitoring``) and offers what changed
under the SEP-3415 Events extension: ``events/list`` and ``events/poll``. Run it with
``python -m kirocrew_watch`` (stdio). With MCP event subscriptions on, the MCP gateway
daemon starts it at a chat's first ``monitor_watch`` with ``deliver: "events"``
(``kiro_crew.mcp_gateway.owned_targets``).
"""

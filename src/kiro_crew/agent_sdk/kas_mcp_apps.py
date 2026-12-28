"""MCP Apps on the KAS engine, for application code.

The render and call paths of an MCP App whose server the KAS engine connects
belong to the ACP driver (:mod:`kiro_crew.acp.kas_mcp_apps`). The dashboard reads
the names from here so it never imports ``kiro_crew.acp`` itself
(``scripts/check_agent_sdk_boundary.py``). Every name is the object its home
module binds.

Module-scope imports on purpose, as in :mod:`kiro_crew.agent_sdk.elicitation`: an
``isinstance`` check and an ``except`` clause need their classes bound. The
package ``__init__`` does not import this module.
"""

from __future__ import annotations

from kiro_crew.acp.kas_mcp_apps import (
    AppAsk,
    AppChannel,
    AskHold,
    FetchFailed,
    app_from_meta,
    call_tool,
    cancel_unopened_ask,
    fetch_ui_resource,
    is_error_result,
    open_app_ask,
    owns_render,
    rpc_error_of,
)

__all__ = [
    "AppAsk",
    "AppChannel",
    "AskHold",
    "FetchFailed",
    "app_from_meta",
    "call_tool",
    "cancel_unopened_ask",
    "fetch_ui_resource",
    "is_error_result",
    "open_app_ask",
    "owns_render",
    "rpc_error_of",
]

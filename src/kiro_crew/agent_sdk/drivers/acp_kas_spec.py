"""The agent spec a KAS session runs on, for checks made outside the ACP tree.

Re-exported by :mod:`kiro_crew.agent_sdk.drivers.acp`, which callers import it from.
"""

from __future__ import annotations

from typing import Any


def kas_session_spec(agent: str, spec: dict[str, Any], bot_chat: str = "") -> dict[str, Any]:
    """*agent*'s user-level *spec* as a KAS spawn hands it to the session.

    For a read-only check that must agree with the KAS spawn. *bot_chat* is the key of a Bot's
    own chat, which also gains the goal tools; without it this never raises (``session_spec_on``).
    """
    from kiro_crew.acp.default_crew_servers import session_spec_on
    from kiro_crew.acp.kas_member_goal_tools import with_member_goal_tools
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    session = session_spec_on(ACP_BACKEND_KAS, agent, spec)
    return with_member_goal_tools(session, agent, bot_chat) if bot_chat else session

"""The ``toolsSettings`` of an agent only a checkout declares, for the lines that name
what such a session runs without.

Crew's spec reader (``spec_hooks._agent_spec``) never reads a checkout's spec past
the trust check that gates its hooks, and KAS reads the user level alone, so for an
agent only ``<folder>/.kiro/agents`` declares it answers ``{}``. The session still
runs that agent: a mirrored host runs the checkout's spec with its servers cut
(``acp.session_mcp._agent_spec_and_snapshot_for``), and KAS is handed only its
``PROJECT_SPEC_HONOURED_KEYS`` (``acp.harness.kas_spec_projection``), none of them
a limit. This read is for a notice and nothing else: it never refuses, holds or
grants anything.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def checkout_only_tools_settings(agent: str, folder: str | Path | None, backend: str) -> Any:
    """*agent*'s ``toolsSettings`` from *folder*'s ``.kiro/agents``, when only that
    checkout declares *agent* to a session on *backend*; ``None`` otherwise.

    ``None`` when the user level declares the name (its spec is the one the session
    runs and the guard reader already reads), when Crew sends or resolves the agent
    from its own folders first (the lite helper, the mate conductor and worker, on KAS
    a crewmate file it is handed), when the checkout declares no such agent or its
    spec cannot be read, and on any error: a notice that cannot be worked out is
    left out. Blocking file reads.
    """
    if not agent or not folder:
        return None
    try:
        from kiro_crew.acp.kas_agents import agent_spec_absent
        from kiro_crew.acp.session_mcp import project_agent_spec
        from kiro_crew.agent_files import LITE_AGENT_FILENAME, is_mate_service_agent
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.kas_project_hooks import kas_handed_mate_file
        from kiro_crew.config.paths import spec_dir_for

        if is_mate_service_agent(agent) or agent == Path(LITE_AGENT_FILENAME).stem:
            return None
        if not agent_spec_absent(spec_dir_for(agent), agent):
            return None
        # Only KAS takes a live Bot's crewmate file before the checkout; a mirrored
        # host runs the checkout's spec (session_mcp._agent_spec_and_snapshot_for).
        if backend == ACP_BACKEND_KAS and kas_handed_mate_file(agent, folder):
            return None
        declared, spec = project_agent_spec(agent, folder)
        if not declared or not isinstance(spec, dict):
            return None
        return spec.get("toolsSettings")
    except Exception:  # noqa: BLE001 - a notice that cannot be read is left out
        logger.debug("checkout agent %r: toolsSettings not read", agent, exc_info=True)
        return None


def session_projected_spec(provider: object) -> Any:
    """The spec *provider*'s session was projected with, or ``None``.

    A runtime-served session (codex, a shared chat) keeps it on its handle
    (``AcpSessionHandle.consumed_agent_spec``, under the ``AcpSessionProvider`` at
    ``provider.client``); a dedicated ``AcpClient`` keeps it on itself
    (``_session_agent_spec``). In memory, no read.
    """
    inner = getattr(provider, "client", None)
    spec = getattr(getattr(inner, "_handle", None), "consumed_agent_spec", None)
    return spec if isinstance(spec, dict) else getattr(inner, "_session_agent_spec", None)

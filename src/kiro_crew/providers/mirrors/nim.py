"""Projects the agent spec onto NVIDIA NIM ACP endpoint.

NIM is an OpenAI-compatible inference endpoint. The mirror projects the agent
spec's MCP servers into the session/new mcpServers array using the shared
translation, similar to other single-binary harnesses.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from kiro_crew.acp.session_mcp import session_mcp_projection
from kiro_crew.agent_sdk.backends import ACP_BACKEND_NIM
from kiro_crew.providers.mirrors.base import (
    AgentConfigMirror,
    Concern,
)
from kiro_crew.providers.mirrors.base import Disposition as _D
from kiro_crew.providers.mirrors.base import (
    Ruling,
    SessionProjection,
)
from kiro_crew.providers.mirrors.opencode import place_single_binary_array

__all__ = ["NIMMirror", "nim_projection"]


def nim_projection(
    agent: str | None,
    *,
    stub_server_names: Collection[str] = (),
    stub_elements: Collection[Mapping[str, Any]] = (),
    work_dir: object = None,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
) -> SessionProjection:
    """The whole NIM array -- spec translation AND pooled stubs.

    Uses the shared translation for stdio elements, with the same mechanics as
    other single-binary harnesses (opencode, goose, deepseek).
    """
    projection = session_mcp_projection(
        agent,
        stub_server_names=stub_server_names,
        work_dir=work_dir,  # type: ignore[arg-type]
    )
    narrowed = frozenset(server for server, _tool in projection.disabled_tools)
    out = place_single_binary_array(
        projection,
        label="nim",
        unhonoured=narrowed,
        stub_elements=stub_elements,
        session_key=session_key,
        channel_id=channel_id,
        session_token=session_token,
    )
    return SessionProjection(
        params={"mcpServers": out},
        disabled_servers=projection.disabled_servers,
        restricted_servers=narrowed,
        unhonoured_servers=narrowed,
        zero_tools=projection.zero_tools,
        derived_spec_snapshot=projection.derived_spec_snapshot,
        agent_spec=projection.agent_spec,
    )


class NIMMirror(AgentConfigMirror):
    """Projects the agent spec onto NVIDIA NIM ACP endpoint."""

    backend = ACP_BACKEND_NIM

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new + session/load mcpServers array, translated by "
                "acp.session_mcp.session_mcp_servers with no new translator. The stdio "
                "element shape follows the single-binary harness pattern measured for "
                "opencode, goose, and deepseek.",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "into the allowlist that decides which servers enter the array -- the "
                "shared translation's own rule, not a second one here",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "by withholding the server it narrows, Crew's own control plane "
                "included, declared as per_tool_deny=whole-server. Conservative: no "
                "per-call deny path is verified for this harness, and withholding the "
                "whole server is the direction that cannot leave a switched-off tool "
                "reachable",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "by the lane's ACP profile (model config option), not from this array",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.DELIVERED,
                "the NIM endpoint advertises its model vocabulary via GET /v1/models, "
                "fetched by the dashboard and passed to the session",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "NIM's own sandbox decides its tool calls; no per-tool approval value "
                "is projected, and the member's Capabilities pane reports a saved "
                "auto-approval as unverified rather than as applied",
            ),
            Concern.PERMISSION_MODE: Ruling(
                _D.WITHHELD,
                "not projected as spec data; the routing is the lane profile's",
            ),
            Concern.PROMPT: Ruling(
                _D.WITHHELD,
                "no definition is projected in any shape; the session's instructions "
                "arrive as the turn's own text",
            ),
            Concern.RESOURCES: Ruling(
                _D.WITHHELD,
                "no channel is advertised for them, and the array carries servers rather "
                "than resources",
            ),
            Concern.HOOKS: Ruling(
                _D.WITHHELD,
                "the session/new element set has no hooks field and this backend is not "
                "in ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS, so a saved hooks block is reported "
                "as a projection gap rather than claimed",
            ),
            Concern.TOOLS_SETTINGS: Ruling(
                _D.WITHHELD,
                "the session/new element set has no toolsSettings field and Crew feeds this "
                "backend's permission requests no spec allowlist, so the field is reported as a "
                "projection gap rather than claimed. Its subagent.availableAgents is the "
                "exception: Crew's spawn gate reads it from the parent's spec on every backend "
                "(subagent_parts/agent_policy.py). A new chat session whose spec sets it gets "
                "one notice naming what of it goes unapplied",
            ),
        }

    def session_params(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        work_dir: object = None,
        session_key: str = "",
        channel_id: str = "",
        session_token: str = "",
        **kwargs: object,
    ) -> dict[str, object]:
        """The wire face: the ``mcpServers`` array for this NIM session.

        ``permission_surface_owned`` arrives in ``kwargs`` and is IGNORED, as for every
        mirror outside claude's class: there is no Crew-owned permission file in play.
        Blocking -- it reads the agent spec.
        """
        stubs = kwargs.get("stub_elements") or ()
        return self.session_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stubs if isinstance(stubs, (list, tuple)) else (),
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
        ).params

    def session_projection(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        stub_elements: Collection[Mapping[str, Any]] = (),
        work_dir: object = None,
        session_key: str = "",
        channel_id: str = "",
        session_token: str = "",
        **kwargs: object,
    ) -> SessionProjection:
        """The structured face: :func:`nim_projection`, ``kwargs`` ignored."""
        del kwargs
        return nim_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stub_elements,
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
        )
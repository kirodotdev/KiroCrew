"""Projects the agent spec onto ``dsh --profile acp`` (DeepSeek).

Until this mirror, a deepseek session carried only Crew's pooled broker stubs: the
registry recorded it as BROKER_ONLY, so the servers an agent spec declares, and the
spec's per-tool restrictions, never reached it. A member on this backend therefore had
no saved spec to confirm, and could not be offered as a member's execution seat.

The channel is the one already measured for the stubs
(``test/fixtures/acp_frames/deepseek/mcp-stdio-mount-live.jsonl``): stdio elements in
the ``session/new`` ``mcpServers`` array, mounted and called by the harness itself. So
the array's MECHANICS are the sibling single-binary harnesses' -- the shared
translation, the ``tools`` allowlist, the control-plane re-derivation and the
one-owner rule for the pooled stubs -- through
:func:`~kiro_crew.providers.mirrors.opencode.relayed_projection` as goose does.

What is deepseek's, and changes no projection rule:

* An element that does not come up fails ``session/new`` WHOLE
  (``mcp-stdio-rollback-live.jsonl``) rather than being dropped, and one server of a
  person's list that is down must not cost the chat. So every server but Crew's own
  starts through the relay, which answers in the place of one that does not come up
  (``ACP_BACKENDS_MCP_FAILURE_ENDS_START``).
* A switched-off tool is kept out of reach by Crew's relay, as on goose: no per-call
  deny path is verified for this harness.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from kiro_crew.acp.session_mcp import session_mcp_projection
from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK
from kiro_crew.providers.mirrors.base import (
    AgentConfigMirror,
    Concern,
)
from kiro_crew.providers.mirrors.base import Disposition as _D
from kiro_crew.providers.mirrors.base import (
    Ruling,
    SessionProjection,
)
from kiro_crew.providers.mirrors.opencode import relayed_projection

__all__ = ["DeepSeekMirror", "deepseek_projection"]


def deepseek_projection(
    agent: str | None,
    *,
    stub_server_names: Collection[str] = (),
    stub_elements: Collection[Mapping[str, Any]] = (),
    work_dir: object = None,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
) -> SessionProjection:
    """The whole deepseek array -- spec translation AND pooled stubs.

    The sibling harnesses' projection verbatim, for the reason goose gives: one owner
    for both halves of the array, and a switched-off tool kept out of reach by Crew's
    relay, on Crew's own control plane too. Named here so the day deepseek gains a
    per-tool rule of its own this is the one function that changes.

    Nothing is caught here, as in goose: an unreadable spec already reads as no spec
    inside the projection, so the one thing that raises is the freshness gate's
    ``DerivedSpecStale``, and that has to reach the spawn so it is refused.
    """
    projection = session_mcp_projection(
        agent,
        stub_server_names=stub_server_names,
        work_dir=work_dir,  # type: ignore[arg-type]
    )
    return relayed_projection(
        projection,
        label="deepseek",
        stub_elements=stub_elements,
        session_key=session_key,
        channel_id=channel_id,
        session_token=session_token,
    )


class DeepSeekMirror(AgentConfigMirror):
    """Projects the agent spec onto ``dsh --profile acp``."""

    backend = ACP_BACKEND_DEEPSEEK

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new + session/load mcpServers array, translated by "
                "acp.session_mcp.session_mcp_servers with no new translator. The stdio "
                "element shape is measured end to end for this harness "
                "(mcp-stdio-mount-live.jsonl: mounted, initialize, tools/list and "
                "tools/call asked by dsh itself). An element that does not come up fails "
                "the whole session rather than being dropped, so each server but Crew's "
                "own starts through the relay, which answers in its place",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "into the allowlist that decides which servers enter the array -- the "
                "shared translation's own rule, not a second one here",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "by Crew's relay in front of the server, Crew's own control plane "
                "included, declared as per_tool_deny=relay. The server stays mounted; the "
                "switched-off tool is left out of every tools/list answer, and a call that "
                "names it is answered by the relay and never reaches the server. No "
                "per-call deny path is verified for this harness, so nothing rests on one",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "by the lane's ACP profile (KIROCREW_DSH_MODEL composed before "
                "session/new), not from this array",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.WITHHELD,
                "the harness advertises its own model vocabulary on session/new, so a "
                "Crew-side list would be a second answer to a question the session "
                "already answers",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "dsh's own sandbox decides its tool calls; no per-tool approval value "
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
        """The wire face: the ``mcpServers`` array for this deepseek session.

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
        """The structured face: :func:`deepseek_projection`, ``kwargs`` ignored."""
        del kwargs
        return deepseek_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stub_elements,
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
        )

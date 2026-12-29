"""Project the agent spec onto the Antigravity CLI's ACP session (``agy acp``).

The CLI reads the ACP ``mcpServers`` array and no Kiro agent file, like the
standalone pair, so the array is built by the pair's projection
(:func:`kiro_crew.providers.mirrors.antigravity.antigravity_projection`). What differs
is recorded in the rulings: the CLI's own evidence, its ``http``-only transport
advertisement (the launch narrows the array, ``acp.harness.antigravity_cli``), and
the routes it approves on its own, which the launch refuses rather than projects.
"""

from __future__ import annotations

from collections.abc import Mapping

from kiro_crew.agent_sdk.backends import ACP_BACKEND_AGY
from kiro_crew.providers.mirrors.antigravity import AntigravityMirror
from kiro_crew.providers.mirrors.base import TOOLS_SETTINGS_GATE_CHANNEL, Concern
from kiro_crew.providers.mirrors.base import Disposition as _D
from kiro_crew.providers.mirrors.base import Ruling

__all__ = ["AntigravityCliMirror"]


class AntigravityCliMirror(AntigravityMirror):
    """Projects the agent spec onto ``agy acp``."""

    backend = ACP_BACKEND_AGY

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new and session/load mcpServers array, built by the same "
                "projection as the standalone Antigravity runtime and narrowed to the "
                "transports the CLI advertises (http on 1.5.28; stdio is ACP's baseline). "
                "Driven on agy 1.5.28: a stdio server on the array was started and its "
                "tool called after an ask",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "into the shared server allowlist that decides which MCP servers enter "
                "the array; native-tool restrictions continue through Crew's permission "
                "gate. The CLI's reads inside the workspace run without a permission "
                "request, so the gate and its sensitive-path check never see them",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "by Crew's relay in front of the server a disabledTools entry names, "
                "Crew's control plane included, declared as per_tool_deny=relay, as for "
                "the standalone runtime whose projection this is",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "through the model config option the CLI advertises on session/new and "
                "session/load",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.WITHHELD,
                "the CLI advertises its own model vocabulary on the session; a Crew-side "
                "list would be a second and potentially stale answer",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "no per-tool auto-approval is projected. Crew writes the CLI's settings "
                "file itself with no permission rules, so nothing is pre-approved",
            ),
            Concern.PERMISSION_MODE: Ruling(
                _D.WITHHELD,
                "not projected as spec data. Crew owns the mode through the required "
                "session config write mode=default, and stops a session the CLI moves "
                "to any other mode",
            ),
            Concern.PROMPT: Ruling(
                _D.WITHHELD,
                "no agent definition is written for the CLI; the session's instructions "
                "arrive in the turn's own text",
            ),
            Concern.RESOURCES: Ruling(
                _D.WITHHELD,
                "the session MCP array carries servers rather than resources, and no "
                "resource channel is projected by this adapter",
            ),
            Concern.HOOKS: Ruling(
                _D.NO_CHANNEL,
                "the ACP session array has no hooks field, so the CLI never receives the "
                "spec's hooks, and Crew fires none of them for this harness. The CLI's "
                "OWN lifecycle hooks (a workspace's .agents/hooks.json) run commands "
                "without asking, so a session whose folder carries one is refused. "
                "Crew's own hooks (hooks.py, fired on ACP tool events) are unaffected",
                channel="a permission request for every CLI tool call, reads included, "
                "which its default mode does not send",
            ),
            Concern.TOOLS_SETTINGS: Ruling(
                _D.NO_CHANNEL,
                "kiro-cli's per-tool settings have no field on the ACP session/new "
                "element set, and Crew feeds this session's permission requests no spec "
                "allowlist, so the field is applied nowhere except "
                "subagent.availableAgents, which Crew's spawn gate reads on every "
                "backend. A new chat session whose spec sets it gets one notice naming "
                "what of it goes unapplied (dashboard/chat_turn/turn_spec_hooks.py)",
                channel=TOOLS_SETTINGS_GATE_CHANNEL,
            ),
        }

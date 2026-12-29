"""Seams every harness answers the same way, and the kiro-family vocabulary.

Two kinds of thing live here.

:class:`MembershipHarness` implements the seams whose answer is a LOOKUP rather
than a judgement -- sandbox delegation, pod HOME remapping, recycle thresholds.
Each is one read of a membership set keyed by the harness's own backend id, so a
subclass gets the right answer by declaring its id and nothing else. This is what
keeps the promise that the harness layer re-declares no membership: there is
exactly one implementation of each of these questions in the tree, and it reads
the set that already owns the answer.

A lookup only earns a member here when a CALLER asks the harness for it. Routing
and the model verb are looked up by both drivers straight from their tables, so
mirroring them would add a second declaration rather than remove one.

:data:`KIRO_FAMILY_ALIASES` is the ``_kiro.dev/*`` notification vocabulary that
kiro-cli and the KAS relay both speak, because KAS is reached THROUGH kiro-cli's
own ACP relay. A host outside that family declares its own.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any

from kiro_crew import agent as agent_mod
from kiro_crew import kiro_cli
from kiro_crew.acp.harness.base import (
    HarnessAdapter,
    NotificationAliases,
    ReclaimPolicy,
)
from kiro_crew.acp.types import (
    ACP_BACKENDS_CLIENT_META_SETTINGS,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_MARKDOWN_AGENT_SPECS,
    ACP_BACKENDS_OPEN_EXTERNAL_URL,
    ACP_BACKENDS_POD_HOME_REMAP,
    KIRO_CLI_CLIENT_APPLICATION,
    KIRO_CLI_CLIENT_APPLICATION_ENV,
    METHOD_KIRO_SESSION_UPDATE,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    METHOD_SESSION_UPDATE,
    METHOD_SUBAGENT_LIST_UPDATE,
    UPDATE_CURRENT_MODE,
)

__all__ = [
    "KIRO_FAMILY_ALIASES",
    "MANDATORY_MCPS_ENV",
    "MembershipHarness",
    "array_server_names",
    "apply_client_application_env",
    "defer_mandatory_mcps_env",
    "operator_mandatory_mcps",
    "pin_mandatory_mcps_env",
]

#: kiro-cli keeps every server named here out of Tool Search deferral. It reads
#: the variable from the process environment once, at spawn.
MANDATORY_MCPS_ENV = "ASBX_KIRO_MANDATORY_MCPS"


def apply_client_application_env(env: dict[str, str]) -> None:
    """Name Crew as the application driving this kiro-cli process.

    Called by the kiro harness and by ``AcpClient._spawn`` for a kiro backend. The
    KAS harness does not call it: its model requests come from the v3 engine,
    which builds its own user-agent, so the tag would reach no backend record. It
    also drops one the gateway inherited: a gateway stub reads it to stay up after
    its reconnect ends, and KAS re-attempts only a server whose stub exited.

    Overwritten rather than defaulted. Crew is the driving application of the child
    it spawns whatever the gateway inherited, and a value carried in from an outer
    host would file every Crew request under that host instead.
    """
    env[KIRO_CLI_CLIENT_APPLICATION_ENV] = KIRO_CLI_CLIENT_APPLICATION


def pin_mandatory_mcps_env(env: dict[str, str], *, spawned_binary: str | None = None) -> None:
    """Pin Tool Search exemptions to the operator's value or the engine's version.

    An ambient value wins verbatim, including an empty one; per-session overlays
    never decide the list. Crew's servers defer only when the file the spawn runs
    is at >= 2.27.0 and is one of: the pinned kiro-cli install (or its chat
    sibling), the operator's ``KIROCREW_KIRO_BIN``, or the install found only
    through ``PATH`` once its sandboxed version read has answered
    (``kiro_cli.mandatory_mcps_drop_allowed``). Any other executable, an older or
    unknown version, and every spawn after a request was refused for a changed
    tool list keep every Crew-owned server resident to avoid the
    thinking-signature "tools list differs" rejection that bricks a session.
    """
    if _apply_operator_mandatory_mcps(env):
        return

    if kiro_cli.mandatory_mcps_drop_allowed(spawned_binary):
        env.pop(MANDATORY_MCPS_ENV, None)
        return

    # Not emission_eligible_mcp_servers(): granted opt-in servers serve tools too.
    servers = agent_mod.crew_owned_mcp_servers()
    if servers:
        env[MANDATORY_MCPS_ENV] = ",".join(sorted(servers))
    else:
        env.pop(MANDATORY_MCPS_ENV, None)


def defer_mandatory_mcps_env(env: dict[str, str]) -> None:
    """Crew's KAS engine bundle: the operator's value verbatim, or no list at all.

    That engine never rewrites the request's ``tools`` array when a deferred
    tool loads: ``tool_load`` returns the schema as a tool result and the call
    runs through its fixed ``tool_call`` meta-tool. A signed thinking block from
    an earlier turn therefore still matches the array, so the "tools list
    differs" rejection :func:`pin_mandatory_mcps_env` guards against has no
    mechanism there, and Crew's servers defer like any other.
    """
    if not _apply_operator_mandatory_mcps(env):
        env.pop(MANDATORY_MCPS_ENV, None)


def _apply_operator_mandatory_mcps(env: dict[str, str]) -> bool:
    """Copy an ambient value (even an empty one) into *env*; True when one was set."""
    ambient = operator_mandatory_mcps()
    if ambient is None:
        return False
    env[MANDATORY_MCPS_ENV] = ambient
    return True


def operator_mandatory_mcps() -> str | None:
    """The operator's own never-defer list from the gateway's environment.

    ``None`` when the operator set none. A value, even an empty one, is the
    operator deciding what stays out of deferral, so it is the whole decision:
    Crew neither replaces it nor adds a tool of its own beside it.
    """
    return os.environ.get(MANDATORY_MCPS_ENV)


#: The notification spellings kiro-cli and the KAS relay share.
#:
#: ``session_update`` carries BOTH names because kiro-cli sends the standard one
#: and its ``_kiro.dev`` alias for the same event; accepting only one silently
#: drops half the updates on whichever version disagrees.
KIRO_FAMILY_ALIASES = NotificationAliases(
    session_update=(METHOD_SESSION_UPDATE, METHOD_KIRO_SESSION_UPDATE),
    subagent_list_update=METHOD_SUBAGENT_LIST_UPDATE,
    mcp_init=(
        METHOD_MCP_OAUTH_REQUEST,
        METHOD_MCP_SERVER_INITIALIZED,
        METHOD_MCP_SERVER_INIT_FAILURE,
    ),
)


def array_server_names(mcp_servers: Iterable[Any]) -> tuple[str, ...]:
    """The server names of a session's MCP array, in its order."""
    return tuple(
        element["name"]
        for element in mcp_servers
        if isinstance(element, dict) and isinstance(element.get("name"), str)
    )


class MembershipHarness(HarnessAdapter):
    """The lookup-shaped seams, implemented once against the membership sets.

    A subclass sets :attr:`~kiro_crew.acp.harness.base.HarnessAdapter.backend`
    and inherits correct answers here. It must still answer every judgement-shaped
    seam itself -- argv, handshake, extras, callbacks, aliases, teardown -- which is
    why those stay abstract on the base class.
    """

    @property
    def internal_sandbox(self) -> bool:
        return self.backend in ACP_BACKENDS_INTERNAL_SANDBOX

    @property
    def pod_home_remap(self) -> bool:
        return self.backend in ACP_BACKENDS_POD_HOME_REMAP

    @property
    def reads_markdown_agent_specs(self) -> bool:
        return self.backend in ACP_BACKENDS_MARKDOWN_AGENT_SPECS

    @property
    def client_meta_settings(self) -> bool:
        return self.backend in ACP_BACKENDS_CLIENT_META_SETTINGS

    @property
    def opens_external_urls(self) -> bool:
        return self.backend in ACP_BACKENDS_OPEN_EXTERNAL_URL

    def reclaim_policy(self, *, max_age_secs: float, max_rss_mb: float) -> ReclaimPolicy:
        """Pass the runtime's configured thresholds straight through.

        A host that leaks faster overrides this and narrows them; nothing in the
        kiro family does, so the operator's configuration is the whole answer.
        """
        return ReclaimPolicy(max_age_secs=max_age_secs, max_rss_mb=max_rss_mb)


def mode_update_issue(update: object, backend: str) -> tuple[str, str]:
    """``(issue, mode)`` for a ``session/update`` that reports a mode move.

    ``("", "")`` for every update that is not a ``current_mode_update``, and for one
    that names the required mode (a harness re-emits the current mode on load).
    *mode* is the reported id, scrubbed, for the refusal's log line and audit row.
    Shared by every read-back harness (goose, mistral-vibe); *backend* selects the
    routing row whose required mode the report is judged against.
    """
    from kiro_crew import acp_tool_gate
    from kiro_crew.acp.client_permissions import _scrub_observed

    if not isinstance(update, dict) or update.get("sessionUpdate") != UPDATE_CURRENT_MODE:
        return "", ""
    mode_id = update.get("currentModeId")
    observed = str(_scrub_observed(mode_id)) if isinstance(mode_id, str) else ""
    return acp_tool_gate.seeded_setting_issue(backend, observed), observed


def refuse_routing(issue: str, backend: str) -> None:
    """Raise the tool gate's refusal for *issue* on *backend*, as the ACP-layer type."""
    from kiro_crew import acp_tool_gate
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    try:
        acp_tool_gate.enforce_runtime_routing(
            backend,
            issue,
            remedy=acp_tool_gate.remediation_for(backend),
        )
    except acp_tool_gate.ToolGateUnroutable as exc:
        raise AcpToolGateUnroutable(str(exc)) from None

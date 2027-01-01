"""Per-harness confinement and prompt boundary for Side Chat and thread turns.

``_run_side_turn`` (``dashboard.handlers.side``) and ``_run_thread_turn``
(``dashboard.chat_threads``) both pick the same confinement for the configured
harness and the same boundary prompt flags. Keeping the choice here, beside the
handlers that use it, means one place decides which harnesses run a
``side_read_only`` session, which derive kiro-cli's ``<agent>--readonly`` spec,
and what a side or thread prompt may promise the model.

The allowance is positive membership in ``ACP_BACKENDS_SIDE_READONLY``
(harness-parity H6). Each member confines its session so a harness pre-approval
surface cannot reach a write: kiro-cli/KAS through the derived spec, claude
through the session options its client sends for ``side_read_only``, goose
through its separate goose home, strands through its gate module, and opencode
through its read-back-verified asking seed, refusing before a turn when a
plugin or custom tool could shadow a built-in name. Off the set the turn runs
``REJECT_ALL``.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from kiro_crew.acp_backends import (
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_SIDE_READONLY,
)
from kiro_crew.agent_sdk.backend_identity import is_claude_backend_name
from kiro_crew.agent_sdk.drivers.acp import (
    claude_adapter_honours_session_options,
    goose_side_home_supported,
)
from kiro_crew.agent_sdk.drivers.acp_opencode_shadow import opencode_side_shadow_issue
from kiro_crew.dashboard.side_readonly_spec import publish_readonly_spec
from kiro_crew.llm_helpers import ToolApprovalPolicy

_OPENCODE_SIDE_REFUSAL = (
    "OpenCode Side Chat or thread reply can't start because its scanned configuration "
    "includes a plugin or custom tool that could replace a read tool. Remove the plugin "
    "or custom tool, move it out of OpenCode's scanned directories (.opencode/plugin, "
    ".opencode/tool), or use a folder without them, then retry."
)


#: Substrings of an opencode shadow issue that name an exhausted ancestor walk, not a
#: config file whose contents could not be read.
_OPENCODE_SCAN_EXHAUSTED_MARKERS = (
    "unverified incomplete project config scan",
    "unverified incomplete project code-dir scan",
)


def _opencode_refusal_message(issue: str) -> str:
    if "cannot verify its configuration" in issue:
        if any(marker in issue for marker in _OPENCODE_SCAN_EXHAUSTED_MARKERS):
            return (
                "OpenCode Side Chat or thread reply can't start because the project sits "
                "too deep below its worktree root for the configuration scan to finish "
                f"({issue}). Open a folder closer to the worktree root, then retry."
            )
        return (
            "OpenCode Side Chat or thread reply can't start because an OpenCode config "
            f"file could not be safely verified ({issue}). Fix or move that config file, "
            "then retry."
        )
    return _OPENCODE_SIDE_REFUSAL


async def _opencode_side_issue(project: str | None) -> str:
    return await asyncio.to_thread(opencode_side_shadow_issue, os.environ, project or "")


class SideConfinementError(RuntimeError):
    """A side/thread turn whose harness cannot safely establish its read-only posture."""

    #: Stable reason recorded in the SEL denial audit; the message is user-worded.
    code = "side_confinement_refused"


#: Harness -> the binding label that records its confined side/thread session.
_SIDE_READ_ONLY_BINDING = {
    "claude": "claude_read_only",
    "goose": "goose_read_only",
    "strands": "strands_read_only",
    "opencode": "opencode_read_only",
}


@dataclass(frozen=True)
class SideConfinement:
    """How one side or thread turn runs on its harness, and what its prompt may promise."""

    tools_available: bool
    side_read_only_session: bool
    approval_policy: ToolApprovalPolicy
    side_agent: str | None
    binding: tuple[str, ...]
    file_reads_available: bool = True
    searches_available: bool = True
    web_available: bool = True
    shell_available: bool = True


async def side_read_only_tools(side_backend: str | None, *, project: str | None = None) -> bool:
    """Whether a side turn on *side_backend* runs read-only tools.

    One answer for the turn and for ``GET /api/chat/side/tools``, so the footer
    states what the turn does. ``None`` is a config that did not load.

    On opencode the answer consults the plugin/custom-tool shadow check; a shadow
    returns False because the turn is refused before it starts. The footer endpoint has
    no slot, so it checks the user-level config directories (``project`` empty);
    a project ``.opencode`` code dir is checked by the turn's preflight. ``project``
    is the turn's project.
    """
    if side_backend is None or side_backend not in ACP_BACKENDS_SIDE_READONLY:
        return False
    if is_claude_backend_name(side_backend):
        # The confinement rides _meta.claudeCode.options, which an adapter
        # below the verified floor may ignore.
        return await asyncio.to_thread(claude_adapter_honours_session_options)
    if side_backend == ACP_BACKEND_GOOSE:
        # The confinement is a separate goose home, which only POSIX hosts get.
        return goose_side_home_supported()
    if side_backend == ACP_BACKEND_OPENCODE:
        issue = await _opencode_side_issue(project)
        return not issue
    return True


async def side_confinement(
    side_backend: str | None,
    *,
    kiro_agent: str | None,
    slot_agent: str | None,
    project: str | None,
) -> SideConfinement:
    """The confinement and prompt boundary for one side or thread turn.

    ``kiro_agent``/``slot_agent``/``project`` are the turn's resolved agent and project.
    An opencode configuration whose plugin or custom tool could shadow a built-in
    name refuses before session creation. The launch repeats this check to catch
    extensions added after preflight.
    """
    if side_backend == ACP_BACKEND_OPENCODE and side_backend in ACP_BACKENDS_SIDE_READONLY:
        issue = await _opencode_side_issue(project)
        if issue:
            raise SideConfinementError(_opencode_refusal_message(issue))
        tools_available = True
    else:
        tools_available = await side_read_only_tools(side_backend, project=project)

    claude_side = tools_available and is_claude_backend_name(side_backend)
    goose_side = tools_available and side_backend == ACP_BACKEND_GOOSE
    strands_side = tools_available and side_backend == ACP_BACKEND_STRANDS
    opencode_side = tools_available and side_backend == ACP_BACKEND_OPENCODE
    session_side_read_only = claude_side or goose_side or strands_side or opencode_side
    if session_side_read_only:
        side_agent: str | None = kiro_agent or slot_agent
        label = _SIDE_READ_ONLY_BINDING[
            (
                "claude"
                if claude_side
                else "goose" if goose_side else "strands" if strands_side else "opencode"
            )
        ]
        approval_policy = ToolApprovalPolicy.READ_ONLY
        binding: tuple[str, ...] = (side_agent or "", project or "", label)
    elif tools_available:
        # The side session runs under ``<agent>--readonly``: the resolved
        # agent's spec with every backend-side grant emptied. See
        # ``side_readonly_spec``. File I/O, so off the loop. FAIL CLOSED: a turn
        # whose spec cannot be produced raises ReadOnlySpecError and never runs
        # under the base agent.
        base_agent = kiro_agent or slot_agent or "kirocrew"
        published = await asyncio.to_thread(publish_readonly_spec, base_agent, project)
        side_agent = published.name
        approval_policy = ToolApprovalPolicy.READ_ONLY
        binding = (published.name, project or "", published.digest)
    else:
        side_agent = kiro_agent or slot_agent
        approval_policy = ToolApprovalPolicy.REJECT_ALL
        binding = (side_agent or "", project or "", "reject_all")
    return SideConfinement(
        tools_available=tools_available,
        side_read_only_session=session_side_read_only,
        approval_policy=approval_policy,
        side_agent=side_agent,
        binding=binding,
        file_reads_available=not goose_side,
        searches_available=not strands_side,
        web_available=not (strands_side or opencode_side),
        shell_available=not session_side_read_only,
    )

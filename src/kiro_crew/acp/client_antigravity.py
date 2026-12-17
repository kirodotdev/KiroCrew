"""Google Antigravity-specific checks for an ``AcpClient`` session.

The pair (``antigravity``) and Google's ``agy`` CLI (``antigravity-cli``) each have
their own handshake check here: an explicit list of verified releases, never a
range. The CLI's also requires the agent name the CLI answers with, and that no
process of its tree runs with permissions skipped.

The standalone Antigravity runtime advertises its per-tool permission flow in
``default`` mode on releases 1.4.4 and 1.5.2, while ``auto_edit`` and ``yolo``
suppress those requests. Crew accepts only the verified releases at the handshake
so a later runtime cannot silently change the wire shape it checks. Signed-in 1.4.4
and 1.5.2 turns showed that file reads run without asking.

Instance fields read: ``_process``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.acp.harness.antigravity import (
    ANTIGRAVITY_INSTALL_HINT,
    ANTIGRAVITY_VERIFIED_VERSIONS,
)
from kiro_crew.acp.harness.antigravity_cli import (
    ANTIGRAVITY_CLI_AGENT_NAME,
    ANTIGRAVITY_CLI_VERIFIED_VERSIONS,
    process_tree_skip_permissions_issue,
)
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.agent_sdk.backends import ACP_BACKEND_AGY, ACP_BACKEND_ANTIGRAVITY

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient


def _refuse_unverified_antigravity_version(self: AcpClient) -> None:
    """Refuse an Antigravity ACP runtime other than a verified release."""
    if self.backend == ACP_BACKEND_ANTIGRAVITY:
        version = self.agent_version
        if version in ANTIGRAVITY_VERIFIED_VERSIONS:
            return
        verified = " or ".join(ANTIGRAVITY_VERIFIED_VERSIONS)
        what = (
            f"Google Antigravity ACP {version} is not a version Kiro Crew verified "
            f"({verified}), so this chat was refused."
            if version
            else "Google Antigravity ACP did not report its version, so Kiro Crew could "
            f"not confirm it is a verified release ({verified}) "
            "and refused this chat."
        )
        raise AcpToolGateUnroutable(
            f"{what} {ANTIGRAVITY_INSTALL_HINT} Then start a new chat.",
            transient=False,
            user_worded=True,
        )


async def _refuse_unverified_antigravity_cli_runtime(self: AcpClient) -> None:
    """Refuse an ``agy acp`` server that is not a verified CLI release, or skips asking.

    Run after ``initialize`` and before the mode write and any prompt. Three checks,
    each fail-closed: the agent names itself the CLI's ACP server (the pair answers
    ``antigravity-acp``, so an override pointing this id at the pair's binary, or at
    any other program, is refused); its version is one this build verified; and no
    process the child started carries the skip-permissions flag (a wrapper script
    named by ``AGY_BIN`` is a process of that tree), and the started process's own
    arguments can be read.
    """
    if self.backend == ACP_BACKEND_AGY:
        # Off the loop: the tree walk reads ``/proc`` for every descendant.
        process = getattr(self, "_process", None)
        pid = process.pid if process is not None else None
        tree_issue = await asyncio.to_thread(process_tree_skip_permissions_issue, pid)
        _refuse_unverified_cli(self, tree_issue)


def _refuse_unverified_cli(client: AcpClient, tree_issue: str) -> None:
    verified = " or ".join(ANTIGRAVITY_CLI_VERIFIED_VERSIONS)
    init = getattr(client, "_initialize_result", None) or {}
    agent_info = init.get("agentInfo") if isinstance(init, dict) else None
    name = agent_info.get("name") if isinstance(agent_info, dict) else None
    if name != ANTIGRAVITY_CLI_AGENT_NAME:
        what = (
            f"The program started for the Google Antigravity CLI answered as {name!r}, "
            f"not {ANTIGRAVITY_CLI_AGENT_NAME!r}, so this chat was refused."
        )
    elif client.agent_version not in ANTIGRAVITY_CLI_VERIFIED_VERSIONS:
        version = client.agent_version
        what = (
            f"Google Antigravity CLI {version} is not a version Kiro Crew verified "
            f"({verified}), so this chat was refused."
            if version
            else "The Google Antigravity CLI did not report its version, so Kiro Crew "
            f"could not confirm it is a verified release ({verified}) and refused this chat."
        )
    else:
        if not tree_issue:
            return
        # The release is verified, so a reinstall changes nothing: the remedy is
        # whatever started the CLI with the flag, or kept its arguments unreadable.
        raise AcpToolGateUnroutable(
            f"Kiro Crew refused this chat: {tree_issue}. Remove "
            "--dangerously-skip-permissions from whatever starts the CLI (a wrapper named "
            "by AGY_BIN, or a process the CLI runs), then start a new chat.",
            transient=False,
            user_worded=True,
        )
    raise AcpToolGateUnroutable(
        f"{what} Install agy {verified} (the CLI updates itself, so a newer release is "
        "refused until Kiro Crew verifies it), then start a new chat.",
        transient=False,
        user_worded=True,
    )

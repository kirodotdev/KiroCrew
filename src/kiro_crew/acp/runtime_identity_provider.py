"""The organization (identity provider) sign-in of KAS Enterprise-Managed Authorization.

KAS keeps one IdP connection per engine process, configured by the top-level
``identityProvider`` block of the user-level ``mcp.json``. Crew starts its sign-in with
``_kiro/mcp/identityProvider/signIn`` (params ``{}``, answered ``{success}`` once the
user signed in, or with an error). The engine opens the IdP's page with
``_kiro/openExternalUrl`` carrying ``identityProviderSignIn: true`` (:data:`kiro_crew.acp.runtime_host_requests.KAS_IDP_SIGN_IN_FLAG`) and no
``serverName``. The ID and refresh tokens it keeps go to Crew's MCP sign-in vault as
``kiro.mcp.idp.<sha256>.session`` (:mod:`kiro_crew.acp.kas_secret_storage`), so one
sign-in serves every engine the gateway starts, as every saved MCP sign-in does.

The sign-in runs on a process with no session: the engine starts MCP servers only for
a session, so none of the user's servers runs for it. Its link is held on the runtime
for the caller that started the sign-in (:func:`identity_provider_link`). A link the
engine opens by itself, when a tool call finds the user signed out, is refused: the
chat's "organization sign-in" notice links to the MCP Servers row that starts it here.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields written: ``_answer_tasks``, ``_mcp_idp_link``, ``_mcp_idp_result``,
``_mcp_idp_sign_in``, ``_mcp_kept_on``.

Instance fields read: ``_dead``, ``_mcp_sign_in``, ``_run_identity_provider_sign_in``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

METHOD_KAS_IDP_SIGN_IN = "_kiro/mcp/identityProvider/signIn"
#: The engine waits for the user up to its own sign-in timeout; Crew's wait is longer.
SIGN_IN_TIMEOUT_SECS = 600.0


def keep_mcp_on_for_identity_provider(self: AcpRuntime) -> None:
    """Keep MCP on when this runtime spawns, though its agent mounts no tool.

    Call before ``spawn``. The engine reads the ``identityProvider`` block of
    ``mcp.json`` only while MCP is on (KAS ``MCPConfigManager``, created when MCP
    turns on), and a tool-less agent's process is otherwise switched off at spawn
    (``runtime_spawn_launch._send_mcp_off_if_toolless``). MCP on starts no server
    while the process opens no session.
    """
    self._mcp_kept_on = True


def begin_identity_provider_sign_in(self: AcpRuntime) -> bool:
    """Start the organization sign-in on this process.

    Returns False, starting nothing, when the harness opens no links or a sign-in
    (this one or a server's) holds the link slot: a link names no server or session,
    so two sign-ins at once would make it unattributable. The slot is held until the
    engine answers; :func:`identity_provider_link` and
    :func:`identity_provider_result` then read the sign-in's link and outcome.
    """
    if not self._harness.opens_external_urls or self._dead:
        return False
    if self._mcp_idp_sign_in or self._mcp_sign_in is not None:
        return False
    self._mcp_idp_sign_in = True
    self._mcp_idp_link = None
    self._mcp_idp_result = None
    task = asyncio.ensure_future(self._run_identity_provider_sign_in())
    self._answer_tasks.add(task)
    task.add_done_callback(self._answer_tasks.discard)
    return True


def identity_provider_sign_in_holds(self: AcpRuntime) -> bool:
    """Whether the engine has not yet answered the organization sign-in."""
    return bool(self._mcp_idp_sign_in)


def identity_provider_link(self: AcpRuntime) -> str | None:
    """The link the engine opened for the running or last sign-in, or None yet."""
    return self._mcp_idp_link


def identity_provider_result(self: AcpRuntime) -> bool | None:
    """True when the engine answered the last sign-in ``success``, False when it ended
    otherwise, None while it runs or before any."""
    return self._mcp_idp_result


async def _run_identity_provider_sign_in(self: AcpRuntime) -> None:
    ok = False
    try:
        answer = await self._send_and_await(
            METHOD_KAS_IDP_SIGN_IN, {}, timeout=SIGN_IN_TIMEOUT_SECS
        )
        ok = isinstance(answer, dict) and answer.get("success") is True
        logger.info("Organization sign-in for MCP %s", "finished" if ok else "did not finish")
    except Exception as exc:  # noqa: BLE001 -- the caller reads the outcome
        logger.info("Organization sign-in for MCP ended without an answer (%s)", type(exc).__name__)
    finally:
        self._mcp_idp_result = ok
        self._mcp_idp_sign_in = False


def _deliver_identity_provider_link(self: AcpRuntime, url: str) -> str:
    """Hold an organization sign-in *url* for the caller that started the sign-in.

    Returns ``""`` when held, else the reason it is refused. The caller has checked
    *url* is http(s).
    """
    if not self._mcp_idp_sign_in:
        return "no organization sign-in is in flight"
    self._mcp_idp_link = url
    logger.info("Organization sign-in link received")
    return ""

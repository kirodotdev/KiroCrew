"""The opencode session contract ``OpencodeAcpClient`` keeps.

opencode can ask permission for a shell call before it sends the update that carries
the command, can open a session on its own hosted model when the configured one is not
served, and reads no agent spec of Crew's, so its session MCP array is the only channel
onto its tools. This module holds the session's answer to each: it lets the
command-bearing update reach the security cache before the permission, refuses a
session that fell back to the hosted model before its first prompt, and hands out the
session's MCP array. On opencode 2.x it also settles the launch stamps the servers
start from, before the first prompt.

Each function here whose first parameter is ``self`` is an ``OpencodeAcpClient`` method:
the class binds it by name, so it reads and writes the session's own state on the
instance, and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_launch_mcp_servers``, ``_opencode_launch_stamps``.

Instance fields read: ``_buffer``, ``_mcp_report``, ``_resolved_model_id``,
``_tool_call_is_shell``, ``_tool_call_params``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

from kiro_crew.acp.client_timeouts import _OPENCODE_PERMISSION_REFINEMENT_TIMEOUT
from kiro_crew.acp.no_model_provider import (
    AcpNoModelProvider,
    is_opencode_hosted_fallback,
    opencode_hosted_fallback_message,
)
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage
from kiro_crew.opencode_mcp_launch import claim_marker, failure_marker, stamp_present
from kiro_crew.platform_compat import release_lock, try_acquire_lock
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.acp.client import OpencodeAcpClient

logger = logging.getLogger("kiro_crew.acp.client")

#: How long a started 2.x session waits for its servers to claim their launch stamps.
#: A stamp still there afterwards is removed and its server reported as not started,
#: because the stamp carries that server's environment and the shell tool can read it.
_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S = 20.0
_OPENCODE_V2_LAUNCH_CLAIM_POLL_S = 0.05


async def _defer_shell_permission(
    self: OpencodeAcpClient, msg: JsonRpcMessage, remaining: float
) -> bool:
    """Queue a matching command update before its OpenCode shell permission.

    The turn loop's ``_defer_shell_permission`` hook itself, so the frame it reads is
    read under the prompt loop's claim on stdout.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, dict) else {}
    tool_call_id = tool_call.get("toolCallId")
    if not isinstance(tool_call_id, str) or self._tool_call_is_shell.get(tool_call_id) is not True:
        return False
    cached = self._tool_call_params.get(tool_call_id, {})
    if isinstance(cached, dict) and cached.get("command"):
        return False

    # OpenCode can ask permission before its command-bearing update. Read
    # only the next frame to preserve unrelated event order. The request's
    # own rawInput must never fill the trusted security cache.
    following = await self._read_message(
        timeout=min(_OPENCODE_PERMISSION_REFINEMENT_TIMEOUT, remaining)
    )
    if following is None:
        return False

    follow_params = following.params if isinstance(following.params, dict) else {}
    update = follow_params.get("update")
    update = update if isinstance(update, dict) else {}
    raw_input = update.get("rawInput")
    buffer_capacity = self._buffer.maxlen
    if not (
        following.is_method(METHOD_SESSION_UPDATE)
        and isinstance(params.get("sessionId"), str)
        and follow_params.get("sessionId") == params.get("sessionId")
        and update.get("sessionUpdate") == "tool_call_update"
        and update.get("toolCallId") == tool_call_id
        and update.get("status") == "in_progress"
        and isinstance(raw_input, dict)
        and isinstance(raw_input.get("command"), str)
        and raw_input["command"]
        and not update.get("content")
        and not update.get("rawOutput")
        and (buffer_capacity is None or len(self._buffer) <= buffer_capacity - 2)
    ):
        self._buffer.appendleft(following)
        return False

    # The normal dispatcher caches the command before building permission.
    self._buffer.appendleft(msg)
    self._buffer.appendleft(following)
    return True


def _refuse_opencode_hosted_fallback(
    current: str, advertised: Sequence[str], config_model: str
) -> None:
    """Raise :class:`AcpNoModelProvider` when opencode fell back to its hosted model.

    Before the first prompt; see :func:`is_opencode_hosted_fallback` for the test.
    """
    if not is_opencode_hosted_fallback(current, advertised, config_model):
        return
    shown, _ = redact_exfiltration_urls(current)
    shown, _ = redact_credentials(shown)
    raise AcpNoModelProvider(opencode_hosted_fallback_message(shown))


def _opencode_session_mcp_servers(self: OpencodeAcpClient) -> list:
    """MCP server array passed to an opencode ``session/new`` / ``session/load``.

    The opencode twin of
    :meth:`kiro_crew.acp.harness.codex.CodexHarness.session_mcp_servers`, and it
    must stay non-empty: ``opencode acp`` reads no ``~/.kiro/agents/<name>.json``,
    so without this a session has none of Crew's tools (no ``spawn_run``,
    ``cron_add``, ``send_message``).

    No transport filter, unlike codex: ``opencode acp`` accepts ``http`` and
    ``sse`` elements, so ``drop_unadvertised_transports`` would only remove
    servers it would mount.
    ``test/test_opencode_session_mcp.py::test_real_opencode_acp_accepts_the_crew_stdio_element``
    pins this against a real ``opencode acp``.

    Unlike codex, a malformed element (no ``command``, or a non-array ``env``)
    fails the WHOLE ``session/new`` with ``-32602``.
    ``acp.session_mcp.acp_server_element`` returns ``None`` for an entry with
    neither ``command`` nor ``url`` and stringifies what it cannot type, so one
    bad spec line costs only that server.

    The translation lives in :mod:`kiro_crew.providers.mirrors.opencode`. Keep
    this method as the seam: an edition may override it, and a capability-set
    test at the call site would skip that override. In-memory only: the spawn
    path warms ``_session_mcp_cache`` off the loop (harness-parity H13).

    Empty on opencode 2.x: an array server there is Code Mode only, so the launch
    mounts the same servers in its inline config instead (``_launch_mcp_servers``).
    """
    if self._harness_read_back().harness_major == 2:
        return []
    return self._session_mcp_servers()


# The ``AcpClient`` hooks ``OpencodeAcpClient`` fills, each the opencode step above.


def _launch_pending(stamp: str) -> bool:
    """Whether *stamp* is unclaimed, or its launcher still holds its claim lock."""
    if os.path.exists(stamp):
        return True
    try:
        fd = os.open(claim_marker(stamp), os.O_RDWR)
    except OSError:
        return False
    try:
        if not try_acquire_lock(fd, exclusive=True):
            return True
        release_lock(fd)
        return False
    finally:
        os.close(fd)


async def _settle_harness_launches(self: OpencodeAcpClient) -> None:
    """Wait for each 2.x launch stamp to be claimed, then remove any that were not.

    A server whose stamp is still there when the wait ends, whose launcher still holds
    its claim lock (it removed the stamp but has not yet exec'd or exited), or whose
    launcher left a failure marker because its command cannot run, never started: its
    stamp, claim and marker are removed, it leaves the launch roster, and the MCP
    report records it as not mounted. Runs before the first prompt, so no shell call
    can read a stamp.
    """
    stamps = dict(self._opencode_launch_stamps)
    if not stamps:
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _OPENCODE_V2_LAUNCH_CLAIM_WAIT_S
    while True:
        left = await asyncio.to_thread(
            lambda: {name: path for name, path in stamps.items() if _launch_pending(path)}
        )
        if not left or loop.time() >= deadline:
            break
        await asyncio.sleep(_OPENCODE_V2_LAUNCH_CLAIM_POLL_S)
    markers = {name: str(failure_marker(path)) for name, path in stamps.items()}
    failed = await asyncio.to_thread(
        lambda: {name for name, marker in markers.items() if os.path.exists(marker)}
    )
    claims = [str(claim_marker(path)) for path in stamps.values()]
    for path in [*left.values(), *(markers[name] for name in failed), *claims]:
        try:
            await asyncio.to_thread(os.remove, path)
        except OSError:
            pass
    kept = await asyncio.to_thread(
        lambda: {name: path for name, path in stamps.items() if stamp_present(path)}
    )
    self._opencode_launch_stamps = kept
    if kept:
        raise AcpToolGateUnroutable(
            "opencode launch refused: Kiro Crew could not remove the launch file of "
            f"{', '.join(sorted(kept))}, which holds that server's environment. "
            "Send the message again to retry.",
            user_worded=True,
        )
    left = {**left, **{name: stamps[name] for name in failed}}
    if not left:
        return
    logger.warning(
        "opencode 2.x session MCP: %d server(s) never claimed their launch stamp or "
        "could not run, and are not started this session: %s",
        len(left),
        ", ".join(sorted(left)),
    )
    if self._launch_mcp_servers is not None:
        self._launch_mcp_servers = [
            e for e in self._launch_mcp_servers if e.get("name") not in left
        ]
    self._mcp_report.record_not_mounted(sorted(left))


def _harness_session_mcp_servers(self: OpencodeAcpClient) -> list:
    """The servers an opencode session's MCP array carries ahead of the shared entries."""
    return self._opencode_session_mcp_servers()


def _refuse_harness_default_model(self: OpencodeAcpClient) -> None:
    """The refusal of a session left on opencode's hosted fall-back model."""
    _refuse_opencode_hosted_fallback(
        self._resolved_model_id or "",
        self._advertised_model_ids(),
        self._harness_read_back().config_model,
    )

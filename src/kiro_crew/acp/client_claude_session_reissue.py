"""Re-issuing a claude session: the retry after a model substitution, the
``session/new`` that names the model, a ``session/fork`` at a message, and moving an
inheriting session onto the model its adapter reports.

An owner of the ``kiro_crew.acp.client`` facade, listed after
:mod:`kiro_crew.acp.client_claude_session`, whose names it reads; the facade's mirror
keeps every patch seam whole. Each function whose first parameter is ``self`` is a
``ClaudeAcpClient`` method: the class binds it by name.

Instance fields written: ``_last_substitution_model``, ``_model``,
``_resolved_model_id``, ``_session_mcp_cache``.

Instance fields read: ``_agent_version``, ``_launch_mcp_servers``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.client_claude_session import (
    CLAUDE_ACP_FORK_POINT_MIN_VERSION,
    _adapter_version_at_least,
    logger,
)
from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
from kiro_crew.acp.transport_errors import AcpError, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.types import (
    ACP_BACKENDS_FORK_AT_MESSAGE,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    METHOD_SESSION_FORK,
    METHOD_SESSION_NEW,
)
from kiro_crew.platform.context import redact_log_via_context
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient


async def _retry_after_model_substitution(
    self: ClaudeAcpClient, new_params: dict[str, Any], session_resp: dict, substitute: str
) -> dict:
    """Name a served model in the seed and re-issue ``session/new`` once after a substitution advisory.

    The admin-tier policy advisory ("Model X is restricted ... Using Y instead.")
    comes back as a ``-32603`` error frame with no sessionId, so the first attempt
    created nothing. ``_wait_for_response`` recorded *substitute* in
    ``self._last_substitution_model``. The refused model is the one the seed left
    to the user's settings, not necessarily this session's pin, so the retry names
    the pin when the backend serves it and *substitute* otherwise
    (``_substitution_retry_model``). This sets ``self._model`` to that model,
    re-seeds ``settings.local.json`` with it (the adapter builds a fresh
    SettingsManager per ``session/new``, so it takes effect), rebuilds the array
    and the envelope, and re-issues. A pin adopted in an earlier start and refused
    now is not named again (that helper names *substitute*). When the seed
    already names *substitute*, the backend refused it as named and a retry
    cannot help: *session_resp* is returned unchanged. When the retry named the pin and the backend refuses that
    too, it falls back ONCE to the model the second advisory offers. Returns the
    last response, which the caller still treats as a failure when it carries no
    sessionId.
    """
    model = self._substitution_retry_model(substitute)
    if model == getattr(self, "_adopted_substitute_model", None):
        return session_resp
    resp = await self._reissue_naming_model(new_params, model)
    fallback = self._last_substitution_model
    if resp.get("sessionId") or model == substitute or not fallback or fallback == model:
        return resp
    # The served pin was refused as well. A session on the model the backend
    # offers beats one that never starts, so fall back to it once; the seed then
    # names it, and nothing retries again.
    return await self._reissue_naming_model(new_params, fallback)


async def _reissue_naming_model(
    self: ClaudeAcpClient, new_params: dict[str, Any], model: str
) -> dict:
    """Re-seed ``settings.local.json`` naming *model*, rebuild the array and envelope, re-issue."""
    # Redact the substitute name before logging. It is parsed straight from the
    # untrusted ACP backend advisory (data.details "Using X instead") and the
    # gateway log fans out to the dashboard activity feed and Slack -- mirror the
    # dual-redaction discipline applied to the source advisory in _wait_for_response.
    _sub_log, _ = redact_exfiltration_urls(str(model))
    _sub_log, _ = redact_credentials(_sub_log)
    logger.warning(
        "ACP session/new returned a substitution advisory with no session; "
        "adopting gateway-served model %r and retrying session creation.",
        _sub_log,
    )
    self._model = model
    # Named so the re-seed writes ``model`` warm cache or cold: without it the
    # user's own settings still name the restricted model and the retry is
    # refused the same way.
    self._adopted_substitute_model = model
    # Re-seed settings.local.json so the fresh SettingsManager the adapter builds
    # for the retry resolves that model (it merges settings sources each
    # session/new).
    try:
        await asyncio.to_thread(self._write_claude_local_settings)
    except (OSError, ValueError, TypeError):
        # Narrow to realistic re-seed failure modes: OSError covers disk /
        # permission errors on the atomic write; ValueError and TypeError cover
        # registry / json shape surprises. Never let re-seed failure mask the
        # retry -- worst case, the adapter resolves to whatever it had cached and
        # we still retry session/new on the substitute path.
        logger.warning("re-seed of settings.local.json failed", exc_info=True)
    # The writer owns every transition in the native permission surface and
    # invalidates the frozen MCP projection when that state changes. Re-resolve off
    # the event loop, then rebuild the exact array the retry will send so a failed
    # byte re-validation withholds rather than re-delivering the first attempt's
    # stale roster.
    resolved_mcp = await asyncio.to_thread(self._resolve_session_mcp_servers)
    self._session_mcp_cache = resolved_mcp
    new_params["mcpServers"] = [
        *self._harness_session_mcp_servers(),
        *self._adapter_session_mcp_servers(),
        *(await asyncio.to_thread(self._pooled_mcp_servers)),
    ]
    if self.backend in ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP:
        new_params["mcpServers"] = await self._prune_unstartable_mcp(new_params["mcpServers"])
    await self._prepare_claude_held_asks()
    # Rebuilt AFTER the array, from the same re-seed: the envelope carries the
    # setting sources the array was authorized under and the inline settings naming
    # the substitute model.
    new_params["_meta"] = self._harness_session_meta(new_params["mcpServers"])
    # The roster the session starts with: the launch composition when the harness
    # took its servers at launch, else the wire array (``client_start._roster_of``).
    launched = self._launch_mcp_servers
    self._begin_session_report(new_params.get("mcpServers") if launched is None else launched)
    self._guard_unresolved_mcp_refs(new_params.get("mcpServers") if launched is None else launched)
    self._last_substitution_model = None
    retry_id = await self._send_request(METHOD_SESSION_NEW, new_params)
    return await self._wait_for_response(
        retry_id,
        timeout=_INIT_TIMEOUT,
        method=METHOD_SESSION_NEW,
        expected_mcp=new_params.get("mcpServers"),
    )


async def _fork_session(
    self: ClaudeAcpClient, source_sid: str, message_id: str, capabilities: dict
) -> str | None:
    """Fork *source_sid* up to and including *message_id*: the new sid, or None.

    Only a harness in ``ACP_BACKENDS_FORK_AT_MESSAGE``, at a version that reads
    the ``_meta`` fork point sent here: a fork that ignored it would copy the
    WHOLE session, including everything after *message_id* that the caller is
    discarding.
    """
    session_capabilities = capabilities.get("sessionCapabilities")
    if not (
        self.backend in ACP_BACKENDS_FORK_AT_MESSAGE
        and _adapter_version_at_least(self._agent_version, CLAUDE_ACP_FORK_POINT_MIN_VERSION)
        and isinstance(session_capabilities, dict)
        and isinstance(session_capabilities.get("fork"), dict)
    ):
        return None
    params = {
        "sessionId": source_sid,
        "cwd": await self._session_work_dir(),
        "mcpServers": [],
        "_meta": {"jetbrains": {"air": {"fork": {"version": 1, "messageId": message_id}}}},
    }
    from kiro_crew.acp.claude_aux_settings import ClaudeAuxSettingsUnroutable

    try:
        fork_id = await self._send_request(METHOD_SESSION_FORK, params)
        fork_resp = await self._wait_for_response(fork_id, timeout=_INIT_TIMEOUT)
    except ClaudeAuxSettingsUnroutable:
        # A held folder on an adapter that cannot leave its tier out: nothing was
        # sent, and the ordinary start's own floor check gives the worded refusal.
        logger.info("session/fork of %s held: the folder's settings are held", source_sid)
        return None
    except (AcpError, AcpTimeoutError):
        logger.info(
            "session/fork of %s at %s failed, falling back to session/new",
            source_sid,
            message_id,
        )
        return None
    forked_sid = fork_resp.get("sessionId")
    if not isinstance(forked_sid, str) or not forked_sid:
        return None
    logger.info("ACP session forked: %s -> %s at %s", source_sid, forked_sid, message_id)
    return forked_sid


async def _reassert_adapter_resolved_model(self: ClaudeAcpClient) -> None:
    """Send an inheriting claude session the model its adapter reports.

    claude-agent-acp resolves an inheriting session's model from
    ``ANTHROPIC_MODEL`` or the user's ``settings.model`` and reports it as the
    ``model`` option's current value. When that value is the setting verbatim it
    does not pass it on, trusting Claude Code to have read the same setting; a
    resumed session can instead run Claude Code's built-in default while the
    adapter still reports the settings model. A custom gateway that does not
    serve that built-in default then refuses every turn. The report cannot tell
    the two cases apart, so the reported id is sent back over
    ``session/set_config_option``: the write the picker and ``/model`` make,
    which the adapter always passes on to Claude Code.

    Nothing is sent when the reported id is the head of the advertised list:
    with no model setting the adapter reports that entry (its ``default``
    pseudo-model), so there is no setting to re-apply. Nothing is sent for an
    id the list does not carry either, since the adapter would refuse it.

    Best effort: the session started without this write, so a refused value or
    a failed request leaves it on the adapter's own model and only logs. A dead
    process still propagates, because the session cannot continue.
    """
    advertised = self._advertised_model_ids()
    reported = self._resolved_model_id or ""
    if reported not in advertised or reported == advertised[0]:
        return
    _reported_log = redact_log_via_context(reported)
    # An advisory belongs to the request that emitted it (see set_model).
    self._last_substitution_model = None
    try:
        sent = await self._push_model_config_option(reported, strict=False)
    except AcpProcessDied:
        raise
    except AcpError as exc:
        logger.warning(
            "ACP model %s reported by the backend could not be re-applied: %s",
            _reported_log,
            redact_log_via_context(str(exc)),
        )
        return
    if not sent:
        return
    self._resolved_model_id = self._last_substitution_model or sent
    logger.info("ACP model: re-applied %s, resolved by the backend's settings", _reported_log)


async def _ensure_served_default(self: ClaudeAcpClient) -> None:
    """Move an inheriting claude session onto the model its adapter reports
    (:meth:`_reassert_adapter_resolved_model`)."""
    await self._reassert_adapter_resolved_model()

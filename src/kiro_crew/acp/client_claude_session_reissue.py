"""Re-issuing a claude session: the retry after a model substitution, the
``session/new`` that names the model, a ``session/fork`` at a message, and moving an
inheriting session onto the model its adapter reports.

After a refused substitute the start names models from the user's own enforced list
(:func:`_next_listed_model`), on this client and on the shared runtime alike.

An owner of the ``kiro_crew.acp.client`` facade, listed after
:mod:`kiro_crew.acp.client_claude_session`, whose names it reads; the facade's mirror
keeps every patch seam whole. Each function whose first parameter is ``self`` is a
``ClaudeAcpClient`` method: the class binds it by name.

Instance fields written: ``_last_substitution_model``, ``_listed_models``,
``_model``, ``_resolved_model_id``, ``_session_mcp_cache``, ``picked_model``.

Instance fields read: ``_agent_version``, ``_claude_config_dir``, ``_launch_mcp_servers``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.claude_settings_sources import listed_model_ids
from kiro_crew.acp.client_claude_session import (
    CLAUDE_ACP_FORK_POINT_MIN_VERSION,
    _adapter_version_at_least,
    logger,
)
from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
from kiro_crew.acp.no_model_provider import AcpModelListRefused
from kiro_crew.acp.transport_errors import AcpError, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.types import (
    ACP_BACKENDS_FORK_AT_MESSAGE,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    METHOD_SESSION_FORK,
    METHOD_SESSION_NEW,
)
from kiro_crew.model_registry import is_family_change, resolve_wire_model_id
from kiro_crew.platform.context import redact_log_via_context
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient


@dataclass
class ListedModels:
    """One start's walk through the user's enforced model list, from its first refusal."""

    #: The model the chat asked for, as the id the list gives it; ``""`` when it named none.
    asked: str
    #: Models this start already sent, which are not named again.
    named: set[str] = field(default_factory=set)
    #: The models still to name; None until the list is read.
    left: list[str] | None = None
    #: Whose list it is, ``"user"`` or ``"managed"``; ``""`` when there is none.
    tier: str = ""
    picked: str = ""
    #: No listed model is named past this.
    deadline: float = field(default_factory=lambda: time.monotonic() + _INIT_TIMEOUT)

    def about_to_send(self, model: str) -> None:
        """Count *model* as sent, or raise when it is a listed one and its time ran out."""
        if self.left is not None and time.monotonic() >= self.deadline:
            self.left.insert(0, model)
            raise AcpModelListRefused(self.refusal())
        self.named.add(model)

    def shown_list(self) -> str:
        """The list for a message. No file: a managed list can span several."""
        if self.tier == "managed":
            return "the model list your organization set"
        return "the model list in your Claude Code settings"

    def how_to_add(self) -> str:
        """How the person gets a model onto the list, which holds full names or aliases."""
        return "ask your organization to add" if self.tier == "managed" else "add"

    def refusal(self) -> str:
        """The error once no listed model started."""
        shown = self.shown_list()
        if self.left:
            return (
                f"The start ran out of time before every model from {shown} was tried. "
                "Start the chat again."
            )
        tried = (
            "Claude refused every model tried from"
            if self.picked
            else "No full model name is left in"
        )
        return (
            f"{tried} {shown}. To start this chat, {self.how_to_add()} a model your account "
            "can use to that list by its full name, then start the chat again."
        )


# Set after the decorator, which looks the class's module up before the facade is loaded.
ListedModels.__module__ = "kiro_crew.acp.client"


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
    too, it falls back ONCE to the model the second advisory offers. When that is
    refused as well, the versioned models of the user's own enforced list are named in
    turn (``_next_listed_model``), and :class:`AcpModelListRefused`, which no start retries,
    names that list when none of them starts. Returns the last response, which the caller
    still treats as a failure when it carries no sessionId.
    """
    model = self._substitution_retry_model(substitute)
    # The refused request named an earlier adoption only while the chat is still on it.
    adopted = getattr(self, "_adopted_substitute_model", None)
    adopted = adopted if adopted == self._model else None
    walk = self._listed_models = ListedModels(self._model or "", {adopted} if adopted else set())
    resp = session_resp
    if model != adopted:
        resp = await self._reissue_naming_model(new_params, model)
        fallback = self._last_substitution_model
        if not resp.get("sessionId") and model != substitute and fallback and fallback != model:
            # The served pin was refused as well. A session on the model the backend
            # offers beats one that never starts, so fall back to it once.
            resp = await self._reissue_naming_model(new_params, fallback)
    # A refusal always names an offered model; any other answer is not the list's to fix.
    while not resp.get("sessionId") and self._last_substitution_model:
        listed = await self._next_listed_model()
        if not listed:
            if walk.tier:
                raise AcpModelListRefused(walk.refusal())
            return resp
        resp = await self._reissue_naming_model(new_params, listed)
    return resp


async def _next_listed_model(self: ClaudeAcpClient) -> str:
    """The next model of the user's enforced list to start on, or ``""`` when none is left.

    Called once the model the backend offered is refused too. claude-agent-acp can fold
    that model back onto an alias the list also holds, and Claude Code then refuses the
    alias again, naming the same model. The list is read here, once per start, and never
    written; Claude Code still judges each model named from it.
    """
    walk = self._listed_models
    if walk is None:
        return ""
    if walk.left is None:
        ids, walk.tier = await asyncio.to_thread(
            listed_model_ids, config_dir=self._claude_config_dir
        )
        walk.asked = ids.get(walk.asked, walk.asked)
        walk.left = [m for m in dict.fromkeys(ids.values()) if m not in walk.named]
    if not walk.left or time.monotonic() >= walk.deadline:
        return ""
    walk.picked = walk.left.pop(0)
    return walk.picked


def listed_model_notice(self: ClaudeAcpClient, served: str) -> str:
    """The chat notice while *served*, the live session's model, is one from the user's
    enforced list that the chat did not ask for, else ``""``."""
    walk = self._listed_models
    if walk is None or not walk.picked or walk.picked != served or walk.picked == walk.asked:
        return ""
    return (
        f"ℹ Claude refused another model. This chat runs on {walk.picked}, from "
        f"{walk.shown_list()}. To use another model, {walk.how_to_add()} its full name there."
    )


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
    # A retry naming the pin's own id, or its family when that is not the advisory's
    # substitute, is the pick; a later retry keeps it.
    names_pin = model == resolve_wire_model_id(self._model, self._model_registry_namespace) or (
        model != self._last_substitution_model
        and not is_family_change(self._model.partition("[")[0], model)
    )
    self.picked_model = self.picked_model or (model if names_pin else self._model)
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
    if self._listed_models is not None:
        self._listed_models.about_to_send(model)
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

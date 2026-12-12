"""The provider's model, mode and config options, the commands it sends, and the
compaction it asks for.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name,
so it reads and writes the provider's own state on the instance, and a patch of the
method on the class or on an instance reaches every caller. It logs under
``kiro_crew.acp.session_provider``.
"""

from __future__ import annotations

from typing import Any, cast

from kiro_crew.acp import stale_compaction
from kiro_crew.acp.client import (
    AcpModelUnavailable,
    advertised_model_ids,
    model_is_unusable,
    resolve_pin_spelling_on,
)
from kiro_crew.constants import COMPACT_WAIT_TIMEOUT_SECS


def command_is_native(self, command: str) -> bool:
    """True when *command* goes to native ``commands/execute``, with no model request."""
    return bool(self._handle.command_is_native(command))


def settings_withheld_cause(self) -> str:
    """Why Crew's MCP tools are withheld from this session, or ``""``.

    A claude session on the shared runtime keeps the per-chat client's answer
    on its own harness state (``ClaudeSharedSession``); every other session
    has none and reads ``""``, as ``LLMProvider`` does.
    """
    return self._harness_state_text("settings_withheld_cause")


def settings_withheld_reason(self, *, with_fix: bool = False) -> str:
    """The clause for that withholding, off the same harness state, or ``""``."""
    return self._harness_state_text("settings_withheld_reason", with_fix=with_fix)


def _harness_state_text(self, name: str, **kwargs: Any) -> str:
    """The str this session's harness state answers to *name*, or ``""``."""
    handle = self._handle
    states = getattr(self._runtime, "_session_harness_states", None) or {}
    read = getattr(states.get(handle.session_id) if handle else None, name, None)
    value = read(**kwargs) if callable(read) else ""
    return value if isinstance(value, str) else ""


def advertised_commands(self) -> list[dict[str, str]]:
    """The commands this session's ``available_commands_update`` last listed.

    Kept on the session's own harness state on a claude session of the shared
    runtime (``ClaudeHarness.take_session_frame``), and on a KAS session's handle
    (``session_handle_kas``), as the per-chat client keeps them; else empty.
    """
    handle = self._handle
    states = getattr(self._runtime, "_session_harness_states", None) or {}
    state = states.get(handle.session_id) if handle else None
    read = getattr(state if state is not None else handle, "advertised_commands", None)
    value = read() if callable(read) else []
    return list(value) if isinstance(value, list) else []


def effective_spec_declares_zero_tools(self, *, authored_before_spawn: bool = False) -> bool:
    """``AcpClient.effective_spec_declares_zero_tools``, judged on the runtime serving this session.

    The runtime carries the agent, work directory and native skill projection
    that function reads. Blocking; async callers use ``asyncio.to_thread``.
    """
    from kiro_crew.acp.client_mcp_array import effective_spec_declares_zero_tools

    return effective_spec_declares_zero_tools(
        cast(Any, self._runtime), authored_before_spawn=authored_before_spawn
    )


async def send_command(self, command: str, args: dict[str, Any] | None = None) -> str:
    """Execute a kiro slash command. Returns response text."""
    return await self._guarded(self._handle.send_command(command, args))


async def command_result(self, command: str) -> dict[str, Any]:
    """Execute a native kiro command and return its structured result."""
    return await self._guarded(self._handle.command_result(command))


async def set_config_option(self, config_id: str, value: str) -> None:
    """Set a session config option (e.g. effort level)."""
    await self._guarded(self._handle.set_config_option(config_id, value))


async def compact(self, context: str = "") -> None:
    """Trigger context compaction.

    While an earlier compaction status is unresolved, this sends nothing
    and the next :meth:`wait_for_compaction` returns one ``failed`` result.
    """
    if stale_compaction.refuse_provider_compaction(self):
        return
    self.essential_delivery.invalidate()
    await self._guarded(self._handle.compact(context))


async def wait_for_compaction(self, timeout: float = COMPACT_WAIT_TIMEOUT_SECS) -> dict[str, str]:
    """Wait for compaction completed/failed event, or return a refused compact's result."""
    refusal = stale_compaction.take_provider_compaction_refusal(self)
    if refusal is not None:
        return refusal
    return await self._guarded(self._handle.wait_for_compaction(timeout))


async def _drain_post_compaction_metadata(self) -> None:
    """Grace-drain for kiro's post-compaction metadata (delegates to the
    handle). Called by ``AcpProvider.wait_for_compaction`` on its cached
    mid-turn result so the shared-runtime path reports real numbers."""
    await self._guarded(self._handle._drain_post_compaction_metadata())


async def set_model(self, model_id: str) -> None:
    """Switch the active model.

    An explicit pick the account cannot run is REFUSED here rather than
    silently downgraded (the opposite of the spawn path in ``providers.acp``,
    which withholds an inherited default): the user asked for this exact
    model, so reporting success while running another one would be a lie.
    Raises :class:`AcpModelUnavailable` so the caller surfaces it as a user
    error instead of recovering with a session reset — a reset here would
    destroy the live conversation and still land on a different model.

    A refusal is never issued on the session-init snapshot alone. That
    snapshot is one answer, captured at one instant, and a lookup racing a
    token refresh can answer with the default tier — freezing a
    false "not entitled" verdict into the session for its whole life. So a
    would-be refusal first revalidates against a fresh backend probe
    (:meth:`AcpSessionHandle.refresh_available_models`) and only stands if
    the fresh answer ALSO lacks the model. A failed probe keeps the stale
    verdict (fail-safe: no evidence, no entitlement granted).
    """
    advertised = advertised_model_ids(self._handle.available_models)
    if model_is_unusable(model_id, advertised):
        # A pair-id harness (e.g. codex-acp) stores a pin in its BARE
        # spelling while the advertised rows carry a ``[effort]`` suffix, so
        # the bare id reads as unadvertised here even though it is the exact
        # spelling the harness's config-option write accepts. Ask the
        # backend-aware resolver: a non-empty answer means this pin resolves
        # to a real served model for this backend, so it is usable — let the
        # handle do the wire translation rather than hard-killing a provider
        # on a pin the harness routinely stores. Only refuse when the
        # resolver also finds nothing, after a fresh probe.
        if not resolve_pin_spelling_on(model_id, advertised, backend=self.backend):
            # A user's explicit pick must earn a FRESH probe, not be refused
            # on a recent no-evidence failure the picker read path may have
            # cached (force=True skips the failure/empty attempt-clock replay).
            fresh = advertised_model_ids(
                await self._guarded(self._handle.refresh_available_models(force=True))
            )
            if not resolve_pin_spelling_on(
                model_id, fresh, backend=self.backend
            ) and model_is_unusable(model_id, fresh or advertised):
                raise AcpModelUnavailable(model_id, fresh or advertised, backend=self.backend)
    await self._guarded(self._handle.set_model(model_id))


def available_models(self) -> list[dict[str, str]]:
    """Models advertised by the backend."""
    return self._handle.available_models


async def refresh_available_models(self) -> list[dict[str, str]]:
    """A fresh advertised-model answer for this session (AcpClient-compatible).

    Forced, as :meth:`set_model`'s revalidation is: it is asked before a
    named model is refused, so a recent failed probe is not replayed.
    """
    return await self._guarded(self._handle.refresh_available_models(force=True))


async def maybe_refresh_available_models(self, catalog_ids: list[str]) -> list[dict[str, str]]:
    """Revalidate the advertised-model snapshot on the read path.

    The read-path counterpart to the refresh-before-refuse in
    :meth:`set_model`: the dashboard picker filter narrows the catalog
    through this session's snapshot, and an unconfirmed startup-race snapshot
    would hide models the account actually has with no explicit pick to
    trigger the refusal-path heal. Delegates the staleness decision and the
    single-flight probe to
    :meth:`AcpSessionHandle.maybe_refresh_available_models`, and propagates
    its contract: on the read deadline it raises
    :class:`~kiro_crew.acp.session_handle.EntitlementRevalidating` (the probe
    keeps running); on a probe FAILURE it returns the current snapshot (fail
    open).
    """
    return await self._guarded(self._handle.maybe_refresh_available_models(catalog_ids))


def get_valid_effort_levels(self) -> list[str]:
    """Valid effort levels from config options."""
    return self._handle.get_valid_effort_levels()


def supports_config_option(self, config_id: str) -> bool:
    """Whether the session advertised a config option with this id."""
    return self._handle.supports_config_option(config_id)


def supports_permission_mode(self, mode: str) -> bool:
    """Whether the session supports a CC permission mode. Always False for kiro."""
    return False


async def set_permission_mode(self, mode: str) -> None:
    """No-op — kiro has no Claude backend permission modes."""

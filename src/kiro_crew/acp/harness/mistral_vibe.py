"""Mistral Vibe, launched one process per session by ``AcpClient``.

The binary is ``vibe-acp`` from the ``mistral-vibe`` Python package, resolved on
the shared self-served ladder from its ``ACP_BACKEND_LAUNCH`` row (no npm
adapter, no Node floor).

Routing is verified-seeded: ``VIBE_*`` variables outrank Vibe's config files,
so the seed below pins the ``ask`` profile and clamps every auto-approve path;
``MistralVibeAcpClient._verify_session_mode`` (``acp.client_mistral_vibe``) reads
the resolved profile and the exact mode list back off the session-opening
response. Live captures live in ``test/fixtures/acp_frames/mistral-vibe/``.

The API key reaches the child via the inherited ``MISTRAL_API_KEY``; for
operators signed in with ``vibe setup`` the ``~/.vibe/.env`` fallback stays
readable through ``adapter_own_leaves`` (see ``agent_sdk/host_auth.py``).

Under OIDC sign-in (mistral-vibe >= 3.1, the old vibe tokens deprecated) the
token bundle lives in the OS keyring, which Crew's sandbox masks away with the
session D-Bus -- so before the spawn the host materializes
``$VIBE_HOME/oidc_tokens.json`` from the unlocked keyring item and seeds
``VIBE_TOKEN_STORE=file`` (``_vibe_oidc_handoff.prepare_oidc_file_store``).
"""

from __future__ import annotations

import asyncio
import os

from kiro_crew import acp_tool_gate
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness import _vibe_oidc_handoff
from kiro_crew.acp.harness.base import ProcessAdapter, SpawnContext, SpawnPlan
from kiro_crew.agent_sdk.backends import ACP_BACKEND_MISTRAL_VIBE

__all__ = ["MistralVibeLaunch"]

# Vibe resolves MISTRAL_API_KEY from the process environment above the file.
_ENV_MISTRAL_API_KEY = "MISTRAL_API_KEY"

# The environment variable that overrides the vibe-acp binary path.
_ENV_MISTRAL_VIBE_ACP_BIN = "MISTRAL_VIBE_ACP_BIN"

#: The mistral-vibe line the live captures were measured on and OIDC sign-in
#: needs (older releases lack ``oidc_tokens.json`` support); ``kas_node_watch``
#: reads it to file an upgrade issue when the line falls behind PyPI.
MISTRAL_VIBE_TESTED_VERSION = (3, 1, 0)


#: The seed variables Crew puts on every vibe-acp spawn, in the order they are
#: written onto the session's environment overlay. The first is the primary of
#: the routing pair in ``ACP_BACKEND_PERMISSION_SETTING``; the other three clamp
#: the bypasses a mode read-back alone cannot prove absent. Verified live on
#: mistral-vibe 3.0.3 (``test/fixtures/acp_frames/mistral-vibe/``).
_MISTRAL_VIBE_ROUTING_SEED_ENV: tuple[tuple[str, str], ...] = (
    ("VIBE_DEFAULT_AGENT", acp_tool_gate.permission_setting_for(ACP_BACKEND_MISTRAL_VIBE)[1]),
    ("VIBE_ENABLE_AUTO_APPROVE", "false"),
    ("VIBE_BYPASS_TOOL_PERMISSIONS", "false"),
    ("VIBE_DISABLED_AGENTS", '["accept-edits", "smart-approve", "auto-approve"]'),
)

#: The mode list a seeded session must advertise -- exactly the ``ask`` profile, so
#: the read-back proves the clamp took effect, not just the starting profile. A
#: harness whose available modes carry anything else resolved a permissive
#: override above the seed and is refused.
MISTRAL_VIBE_REQUIRED_MODE_IDS: frozenset[str] = frozenset({"ask"})


class MistralVibeLaunch(ProcessAdapter):
    """Mistral Vibe: a self-served binary launched one process per session."""

    backend = ACP_BACKEND_MISTRAL_VIBE

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Resolve the binary, warm the session's MCP array, seed, then mask."""
        session = ctx.session
        assert session is not None, "vibe is launched for one session"
        _vibe_bin, argv, spawn_label, stderr_label = await launch_mod.resolve_self_served_launch(
            self.backend
        )
        # Warm the session's MCP array HERE, not at the shared session/new call
        # site: the translation reads disk, and every other backend constructs
        # through that call site (harness-parity H13).
        await session._prepare_session_mcp()
        # The routing seed. Vibe resolves VIBE_* vars above its config files and
        # reports the profile in the modes block of this very response, so the
        # read-back rides the session's own connection.
        seed_env = dict(_MISTRAL_VIBE_ROUTING_SEED_ENV)
        # OIDC sign-in: the sandbox masks the session D-Bus, so the child cannot
        # reach the keyring; point it at the file store the host just ensured.
        # Blocking keyring/file I/O runs off-loop, like every other spawn read.
        if await asyncio.to_thread(_vibe_oidc_handoff.prepare_oidc_file_store, os.environ):
            seed_env[_vibe_oidc_handoff.TOKEN_STORE_ENV_VAR] = "file"
        session._extra_env = {
            **session._extra_env,
            **seed_env,
        }
        # The refuse-then-mask preflight every enforced host runs, keyed on the
        # routing question rather than on this harness's identity.
        hidden = await launch_mod._run_preflight_bounded(
            launch_mod._sandbox_preflight, self.backend, ctx.sandbox_mode
        )
        return SpawnPlan(
            argv=argv,
            spawn_label=spawn_label,
            stderr_label=stderr_label,
            extra_hidden_dirs=hidden,
            extra_expose_files=acp_tool_gate.adapter_expose_files(self.backend, hidden),
        )

    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Nothing beyond what the generic path already sets: the key travels via
        the inherited ``MISTRAL_API_KEY``, the ``~/.vibe/.env`` fallback stays
        readable through ``adapter_own_leaves``."""


# The mid-session mode tripwire's reader and refusal are the shared ones in
# :mod:`kiro_crew.acp.harness._common` (``mode_update_issue`` / ``refuse_routing``
# with this backend id), called from ``client_mistral_vibe_session``.

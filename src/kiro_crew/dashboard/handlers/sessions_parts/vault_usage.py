"""Whether Crew's sign-in vault owns the usage reading the session routes serve.

The question ``GET /api/sessions/usage`` asks on every poll of every open tab. It
reads the config only: no sign-in store is read to answer it.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


def _vault_owns_usage_sync() -> bool:
    """True when Crew's sign-in vault is the credential the default harness runs on.

    That is exactly when the session the user is chatting in draws its credential
    from the vault, so the vault account IS the account whose credits the pill
    must show and whose identity the dashboard names (:func:`fetch_local_identity`).
    On the KAS harness the engine is Kiro Crew's own and runs without kiro-cli
    (``acp/kas_route.py``): its access-token callback reaches Crew alone, so the
    vault is the only credential there is -- signed in or not. A signed-out vault
    then reports ``signin_required`` from the vault path rather than consulting a
    kiro-cli readiness gate that has nothing to say about this harness.

    Any other harness -- the kiro-cli backend above all -- keeps the kiro-cli
    path, so a leftover Crew sign-in never relabels another account's usage.
    Blocking (a config read); never raises.
    """
    try:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.config.loader import KiroCrewConfig

        return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS
    except Exception as exc:  # noqa: BLE001 - an unreadable answer keeps the gated kiro-cli path
        logger.debug("Kiro usage: vault ownership probe failed (%s)", type(exc).__name__)
        return False


async def _vault_owns_usage() -> bool:
    """:func:`_vault_owns_usage_sync` off the event loop."""
    return await asyncio.to_thread(_vault_owns_usage_sync)

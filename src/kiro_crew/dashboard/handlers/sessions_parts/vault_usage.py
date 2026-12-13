"""Whether Crew's sign-in vault owns the usage reading the session routes serve.

The question ``GET /api/sessions/usage`` asks on every poll of every open tab. Each
sign-in question it asks reads kiro-cli's sign-in store and writes an SEL audit row,
so one answer reads that store once (``lts_sign_in.one_kiro_cli_store_read``).
"""

from __future__ import annotations

import asyncio
import logging

from kiro_crew.agent_sdk import kas_bundle as _kas_bundle

logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


def _vault_owns_usage_sync() -> bool:
    """True when Crew's sign-in vault is the credential the default harness runs on.

    That is exactly when the session the user is chatting in draws its credential
    from the vault, so the vault account IS the account whose credits the pill
    must show and whose identity the dashboard names (:func:`fetch_local_identity`).
    Two shapes, both on the KAS harness:

    * the bundle route (``agent.kas_bundle``, or the automatic switch when
      kiro-cli's relay cannot run here, ``kas_spawn_takes_bundle``): the engine
      runs without kiro-cli and its access-token callback reaches Crew alone, so
      the vault is the only credential there is -- signed in or not. A signed-out
      vault then reports ``signin_required`` from the vault path rather than
      consulting a kiro-cli readiness gate that has nothing to say about this
      route. A host with no Kiro sign-in at all takes that switch (no kiro-cli,
      or one proven signed out); judged on the flag alone, its poll would reach
      the gate, whose 503 the dashboard can only show as a failed balance read
      rather than the sign-in notice;
    * the relay route: the vault owns the spawn only when it holds a usable
      identity (the KAS spawn asks the same :func:`vault_holds_identity`
      question); otherwise kiro-cli owns the login and the kiro-cli path applies.

    Any other harness -- the kiro-cli backend above all -- keeps the kiro-cli
    path, so a leftover Crew sign-in never relabels another account's usage.
    Blocking (a config read and a vault read); never raises.
    """
    try:
        # Deferred: kiro_crew.auth pulls the ``cryptography`` wheel, which must
        # not load on the handlers' import path (see kiro_crew.acp.kas_host_auth).
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.auth.bridge import vault_holds_identity
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.lts_sign_in import one_kiro_cli_store_read

        agent = KiroCrewConfig.load().agent
        if agent.acp_backend == ACP_BACKEND_KAS:
            if agent.kas_bundle:
                return True
            # Both questions below read kiro-cli's store: one read answers them.
            with one_kiro_cli_store_read():
                # The spawn's own predicate, with its diagnostics at DEBUG: an
                # unusable entry is a spawn-time WARNING, and this runs on every
                # 30s poll of every open tab.
                if vault_holds_identity(warn=False):
                    return True
                # No Crew sign-in: the vault still owns usage when the spawn takes
                # the bundle route anyway, because kiro-cli's relay cannot run here.
                return _kas_bundle.kas_spawn_takes_bundle(agent)
        return False
    except Exception as exc:  # noqa: BLE001 - an unreadable answer keeps the gated kiro-cli path
        logger.debug("Kiro usage: vault ownership probe failed (%s)", type(exc).__name__)
        return False


async def _vault_owns_usage() -> bool:
    """:func:`_vault_owns_usage_sync` off the event loop."""
    return await asyncio.to_thread(_vault_owns_usage_sync)

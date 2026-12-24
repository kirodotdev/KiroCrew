"""Whether Crew's sign-in vault owns the usage reading the session routes serve.

The question ``GET /api/sessions/usage`` asks on every poll of every open tab. It
reads the config and, for a Bot with no pin beside a main harness that is not KAS,
the Bot folders' revision (two folder walks per call): no sign-in store is read.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


def _vault_owns_usage_sync() -> bool:
    """True when a session here runs on KAS, so Crew's sign-in is its credential.

    The main harness or a Bot on KAS (``crewmate_harness.kas_runs_here``, the rule
    the dashboard shows the Kiro sign-in by): the engine is Kiro Crew's own and runs
    without kiro-cli (``acp/kas_route.py``), so the vault, or the ``KIRO_API_KEY``
    it signs in with, is the only Kiro account a session here spends, and the one
    whose credits the pill shows and whose identity the dashboard names
    (:func:`fetch_local_identity`). A signed-out vault then reports
    ``signin_required`` from the vault path rather than consulting a kiro-cli
    readiness gate that has nothing to say about this harness.

    Where nothing runs on KAS the kiro-cli path stays, so a leftover Crew sign-in
    never relabels another account's usage. Blocking (config and Bot file reads,
    every Bot inside one revision scope); never raises.
    """
    try:
        from kiro_crew.agent_discovery import agents_dir_revision_scope
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.crewmate_harness import kas_runs_here

        with agents_dir_revision_scope():
            return kas_runs_here(KiroCrewConfig.load())
    except Exception as exc:  # noqa: BLE001 - an unreadable answer keeps the gated kiro-cli path
        logger.debug("Kiro usage: vault ownership probe failed (%s)", type(exc).__name__)
        return False


async def _vault_owns_usage() -> bool:
    """:func:`_vault_owns_usage_sync` off the event loop."""
    return await asyncio.to_thread(_vault_owns_usage_sync)

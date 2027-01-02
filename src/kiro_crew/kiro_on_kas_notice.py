"""Two reads about a stored Kiro CLI pick and the KAS backend.

A stored Kiro CLI pick (``agent.acp_backend: "kiro"``) loads as KAS
(``agent_sdk.backends.KIRO_SELECTION_BACKEND``) while ``config.json`` keeps saying
``"kiro"``. The Agent Harness panel's callout reads :func:`kiro_selection_runs_on_kas`
to name both states. The removal is announced once, by the dashboard dialog
(``kiro_cli_removed_notice``), never by a bell note.
"""

from __future__ import annotations


def kiro_selection_runs_on_kas() -> bool:
    """Whether the stored pick is Kiro CLI and a load resolves it to KAS. Blocking."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_document import (
        acp_backend_overlay_owned,
        acp_backend_stored_as_kiro,
    )

    if not acp_backend_stored_as_kiro():
        return False
    if acp_backend_overlay_owned():
        # The overlay wins over ``config.json``, so the callout would describe a
        # setting the user cannot change from the panel: show nothing.
        return False
    # The loaded field is the one answer: it applies every condition of the remap.
    return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS


def kas_backend_offered() -> bool:
    """Whether a spawn naming backend ``kas`` would be admitted on this host now.

    The two reads ``POST /api/spawn`` admits a named backend by
    (``dashboard.messaging_api.spawn._requested_backend``): selectable here, which a
    policy that denies ``kas`` narrows, and installed with no restart pending. A mode
    refusal names ``kas`` as the remedy only then. Blocking (the install probe, cached).
    """
    from kiro_crew.acp_backends import ACP_BACKEND_KAS, selectable_backend_values
    from kiro_crew.agent_sdk.backend_install import probe_backend, startable_now

    if ACP_BACKEND_KAS not in selectable_backend_values():
        return False
    return startable_now(probe_backend(ACP_BACKEND_KAS))

"""``ctx.seams``: an app fills a seam core declares, from its own context (seam level 66).

Core asks an app for some things only the app ships through the registration seams
(:mod:`kiro_crew.apps.seams`). A built-in's wheel copy fills them from a ``seams.py``
core imports, and once that copy is gone the one-time load runs the adopted tree's
``backend.seams:register`` hook with a registry that takes the record's own id alone,
and with no context. A provider that must call the gateway on the app's behalf, such
as one that asks ``ctx.aws_cli`` which profile and region a paid service bills, cannot
be built there. This seam is where such a provider is registered: from the app's own
hooks, through the context the gateway built for that load.

It reaches less than the private module it stands in for:

* only the context's own app id, which the caller does not pass and cannot choose;
* only a seam in ``seams.DECLARED_SEAMS``, never a name core does not ask;
* never over another holder: a seam another app holds, or that the app's own wheel
  copy or adopted tree's hook filled, is refused, never replaced;
* never past the load: a context whose load was unloaded since it was built is
  refused, and the unload of a disable, an update or an uninstall removes what the
  context registered (``seams.release_app``).

No permission gates it, and it adds no route: an in-process app's hooks already run
in the gateway with the gateway's reach, so the seam removes the private path, not
process isolation, as ``ctx.sealed_record`` does. Every call writes one Security
Event Log row as operation ``<app>.seams.register``: ``granted``, or ``denied`` with
the reason.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: The operation half of every Security Event Log row, after ``<app>.``.
REGISTER_OPERATION = "seams.register"


def _audit(app_name: str, outcome: str, seam: str, error: str = "") -> None:
    """One row; best effort, so the answer stands without it."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="app_sdk",
            operation=f"{app_name}.{REGISTER_OPERATION}",
            outcome=outcome,
            source="app_sdk",
            resources=seam,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the answer must survive audit unavailability
        logger.debug("seam registration audit failed", exc_info=True)


class SeamsSDK:
    """``ctx.seams`` for one app's context: its own id, declared seams, one holder each."""

    __slots__ = ("_app_name", "_generation_of", "_load_generation")

    def __init__(self, app_name: str) -> None:
        # Deferred: the module loader is not part of this module's light import.
        from kiro_crew.apps.module_loader import _current_generation

        self._app_name = app_name
        self._generation_of = _current_generation
        # The load this context is built for: the unload that ends it moves the
        # generation, so a later registration through this context is refused.
        self._load_generation = _current_generation(app_name)

    def _current(self) -> bool:
        """Whether this context's load is still the app's; only reads, under the lock."""
        return self._generation_of(self._app_name) == self._load_generation

    def register(self, seam: str, provider: object) -> None:
        """Make *provider* the answer to *seam*, on behalf of this context's own app.

        *seam* is one of ``seams.DECLARED_SEAMS``: ``crew_runtime``,
        ``aws_account_policy`` or ``stopped_loop_tombstone``, and *provider* implements
        that seam's protocol in :mod:`kiro_crew.apps.seams`. It answers until this app's
        code is unloaded (a disable, an update or an uninstall); registering again
        from a later context of the same load replaces it.

        Raises ``ValueError`` for a seam core does not declare and for a ``None``
        provider, and ``PermissionError`` when another holder has the seam (another
        app, or this app's own wheel copy or adopted tree) or when this context's load
        was unloaded since it was built. Nothing is registered then.
        """
        from kiro_crew.apps import seams

        declared = isinstance(seam, str) and seam in seams.DECLARED_SEAMS
        try:
            seams.register_from_context(seam, self._app_name, provider, current=self._current)
        except (ValueError, PermissionError) as exc:
            _audit(self._app_name, "denied", seam if declared else "", str(exc))
            raise
        _audit(self._app_name, "granted", seam)


__all__ = ["REGISTER_OPERATION", "SeamsSDK"]

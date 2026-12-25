"""``permissions.hostData``: the gateway's own records an app may read or edit, frozen.

Some of what an app works on is the person's data the gateway keeps for them, not the
app's own: the deploy profile registry (``deploy/profiles.py``) and the artifact library
(``artifacts.py``). An app reaches each one only through the gateway, as the entry it
declares here, each one listed at the trust prompt (D8, option A: "align everything with
the built-in version and go through the gateway"):

* ``awsProfiles.read``: the registry, the AWS CLI's own profile names and the drive-tier
  IAM policy text (``ctx.aws_profiles``, ``apps/aws_profiles_sdk.py``).
* ``awsProfiles.edit``: add and remove registry entries, under the registry's own lock
  (``ctx.aws_profiles``).
* ``artifacts.read``: list and read the person's artifact library, read-only
  (``ctx.artifact_library``, ``apps/artifact_library_sdk.py``).
* ``export.snapshot``, ``export.sessions`` and ``export.conversations``: a redacted copy
  of the data-home snapshot, of the chat sessions, and of kiro-cli's conversation store,
  each made by the gateway into the app's own data folder (``ctx.host_exports``,
  ``apps/host_exports_sdk.py``).
* ``export.sessions.attachments``: the pictures shared in those chat sessions, added to the
  sessions copy: a raster image byte for byte, a file that reads as UTF-8 text redacted
  like a transcript, and anything else left out. Never implied by ``export.sessions``, and
  declarable only beside it (:func:`host_data_errors`).

The family is staged and explicit-only, like ``kiroOperations``: an install approves what
the trust prompt listed, and an update that adds an entry holds it until the owner
approves it on the app's page. An entry in ``OWNER_ONLY_ENTRIES`` is approved only by
the owner, on a built-in too. Every call re-reads the live declaration, the owner's
approved set and the owner's enable, and every admitted call writes exactly one Security
Event Log row with the app as the caller, however it leaves (:func:`admitted`). Pure data
at import, so the manifest's validation reads it
without leaving an MCP server's pre-list import budget. Nothing here names an app id.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``.
GRANT_KEY = "hostData"

AWS_PROFILES_READ = "awsProfiles.read"
AWS_PROFILES_EDIT = "awsProfiles.edit"
ARTIFACTS_READ = "artifacts.read"
EXPORT_SNAPSHOT = "export.snapshot"
EXPORT_SESSIONS = "export.sessions"
EXPORT_SESSIONS_ATTACHMENTS = "export.sessions.attachments"
EXPORT_CONVERSATIONS = "export.conversations"

#: The entries ``ctx.host_exports`` serves.
EXPORT_ENTRIES: tuple[str, ...] = (
    EXPORT_SNAPSHOT,
    EXPORT_SESSIONS,
    EXPORT_SESSIONS_ATTACHMENTS,
    EXPORT_CONVERSATIONS,
)

#: Every entry an app may declare, in the order the trust prompt lists them.
DECLARABLE: tuple[str, ...] = (
    AWS_PROFILES_READ,
    AWS_PROFILES_EDIT,
    ARTIFACTS_READ,
    *EXPORT_ENTRIES,
)

#: The entries only the owner approves, a built-in's included. A built-in's start keeps
#: one only where the owner's stored approval already holds it
#: (``manager.builtin_approved_grants``), and an adoption carries one held for the owner
#: (``builtin_adoption_checks.held_outside_carried``). Each copies data the gateway cannot
#: redact (a picture goes byte for byte), so a shipped copy never approves one on the
#: owner's behalf.
OWNER_ONLY_ENTRIES: tuple[str, ...] = (EXPORT_SESSIONS_ATTACHMENTS,)

#: The row outcome of an admitted call that found nothing under the name it asked for.
NOT_FOUND = "not_found"

#: Refusal codes every ``hostData`` seam shares.
NOT_DECLARED = "not_declared"
NOT_APPROVED = "not_approved"
NOT_ENABLED = "not_enabled"


class HostDataRefused(PermissionError):
    """The gateway refused this call; nothing was read or written. ``reason`` is the code."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or f"host data call refused: {reason}")
        self.reason = reason


def declared_host_data(raw: Any) -> list[str]:
    """The table entries *raw* (``permissions.hostData``) names, in table order.

    Anything but a list of strings declares nothing, and an entry off the table is
    dropped (validation reports it).
    """
    if not isinstance(raw, list) or not all(isinstance(e, str) for e in raw):
        return []
    named = set(raw)
    return [entry for entry in DECLARABLE if entry in named]


def host_data_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.hostData``; empty when valid or absent."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        return [f"permissions.{GRANT_KEY} must be an array of strings"]
    errors = [
        f"permissions.{GRANT_KEY} entry is not one an app may declare: {e!r}"
        for e in value
        if e not in DECLARABLE
    ]
    if len(set(value)) != len(value):
        errors.append(f"permissions.{GRANT_KEY} repeats an entry")
    if EXPORT_SESSIONS_ATTACHMENTS in value and EXPORT_SESSIONS not in value:
        errors.append(
            f"permissions.{GRANT_KEY} entry {EXPORT_SESSIONS_ATTACHMENTS!r} needs "
            f"{EXPORT_SESSIONS!r} too: it only adds the chat pictures to that export"
        )
    return errors


def _permissions_of(manifest: Any) -> Any:
    if isinstance(manifest, dict):
        return manifest.get("permissions")
    return getattr(manifest, "permissions", None)


def host_data_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_KEY` grant entries a manifest's ``permissions`` (parsed or raw) declare."""
    if isinstance(permissions, dict):
        raw = permissions.get(GRANT_KEY)
    else:
        raw = getattr(permissions, GRANT_KEY, None)
    return {GRANT_KEY: declared_host_data(raw)}


def host_data_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``hostDataGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared entries the owner's approved set holds, which is all
    the gateway serves; ``staged`` the declared ones it does not, which the detail page
    offers for approval.
    """
    declared = host_data_grant_entries(_permissions_of(manifest))[GRANT_KEY]
    if not declared:
        return {}
    # Deferred: this module stays pure data for the manifest's validation, and the
    # facade's family imports ``point_grants``, which reads this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    held = set(staged_app_grants(name, GRANT_KEY, lambda: declared))
    return {
        "hostDataGrant": {
            "approved": [e for e in declared if e in held],
            "staged": [e for e in declared if e not in held],
        }
    }


def grant_refusal(app_name: str, entry: str) -> str:
    """Why *app_name* may not use *entry* now, or ``""``. Blocking; fails closed.

    The live manifest must declare it (:data:`NOT_DECLARED`), the owner's approved set
    must hold it (:data:`NOT_APPROVED`: an update that added it waits for the owner),
    and the owner's enable must stand, read from the sandbox-sealed marker
    (:data:`NOT_ENABLED`). An unreadable grant is no grant.
    """
    try:
        from kiro_crew.apps import host_exec_grants  # noqa: PLC0415
        from kiro_crew.apps.manager import get_app_manifest, staged_app_grants  # noqa: PLC0415

        manifest = get_app_manifest(app_name)
        declared = host_data_grant_entries(_permissions_of(manifest))[GRANT_KEY]
        if entry not in declared:
            return NOT_DECLARED
        if entry not in set(staged_app_grants(app_name, GRANT_KEY, lambda: declared)):
            return NOT_APPROVED
        return "" if host_exec_grants.host_exec_granted(app_name) else NOT_ENABLED
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the %s grant could not be read", app_name, GRANT_KEY)
        return NOT_ENABLED


def audit(
    app_name: str, operation: str, outcome: str, *, resources: str = "", error: str = ""
) -> None:
    """One Security Event Log row for one decision, the app as the caller. Best effort."""
    try:
        from kiro_crew.sel import sel  # noqa: PLC0415

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("host data audit failed", exc_info=True)


def require(app_name: str, entry: str, operation: str, *, resources: str = "") -> None:
    """Raise :class:`HostDataRefused` (one denial row) unless *entry* stands for *app_name*."""
    if reason := grant_refusal(app_name, entry):
        audit(app_name, operation, "denied", resources=resources, error=reason)
        raise HostDataRefused(reason)


class HostDataCall:
    """One admitted call's row: ``resources`` is what the row says the call touched."""

    __slots__ = ("resources",)

    def __init__(self, resources: str = "") -> None:
        self.resources = resources


@contextmanager
def admitted(
    app_name: str,
    entry: str,
    operation: str,
    *,
    outcomes: Mapping[type[BaseException], tuple[str, str]] | None = None,
) -> Iterator[HostDataCall]:
    """Admit *entry* for *app_name* (:func:`require`), then write the call's one row on exit.

    The row is written here and nowhere else, so no exit of the call goes unrecorded: a
    :class:`HostDataRefused` raised in the body is a denial with its reason, an exception
    whose class *outcomes* maps is that ``(outcome, error)``, any other exception is
    ``error`` with its class name, and a normal exit (a ``return`` included) is
    ``allowed``. Each row carries ``call.resources`` as the body left it. The exception
    still propagates.
    """
    require(app_name, entry, operation)
    call = HostDataCall()
    try:
        yield call
    except HostDataRefused as exc:
        audit(app_name, operation, "denied", resources=call.resources, error=exc.reason)
        raise
    except Exception as exc:
        outcome, error = next(
            (row for cls, row in (outcomes or {}).items() if isinstance(exc, cls)),
            ("error", type(exc).__name__),
        )
        audit(app_name, operation, outcome, resources=call.resources, error=error)
        raise
    audit(app_name, operation, "allowed", resources=call.resources)


__all__ = [
    "ARTIFACTS_READ",
    "AWS_PROFILES_EDIT",
    "AWS_PROFILES_READ",
    "DECLARABLE",
    "EXPORT_CONVERSATIONS",
    "EXPORT_ENTRIES",
    "EXPORT_SESSIONS",
    "EXPORT_SESSIONS_ATTACHMENTS",
    "EXPORT_SNAPSHOT",
    "GRANT_KEY",
    "HostDataCall",
    "HostDataRefused",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_FOUND",
    "OWNER_ONLY_ENTRIES",
    "admitted",
    "audit",
    "declared_host_data",
    "grant_refusal",
    "host_data_errors",
    "host_data_grant_entries",
    "host_data_grant_row",
    "require",
]

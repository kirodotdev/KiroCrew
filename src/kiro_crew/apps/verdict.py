"""Whether an installed app may run: one answer for every place that is about to use one.

:func:`app_refusal` asks, in this order, the governance ``apps`` scope, the admission
policy (its kill switch, version list, allowlist and signature rule) and, for a caller
about to use the app's code or resources, the operator's execution trust. The first
refusal is the answer and the rest are not asked. A question that raises refuses too,
so an unreadable policy never reads as a permission. A refusal says when only a read that
failed made it (``AppRefusal.unread``): the owner took nothing away then. Whether the app is
turned on is the caller's to check: some callers ask about an app that is off.

Blocking: it reads the app's manifest, the policy files and the governance profiles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.apps.manifest import AppManifest


@dataclass(frozen=True)
class AppRefusal:
    """Why an app may not run."""

    #: The words for a log line or an audit row.
    reason: str
    #: The question that refused: ``governance``, ``admission`` or ``execution``.
    asked: str
    #: What that question raised, when it gave no answer.
    error: Exception | None = None
    #: The app's record or manifest, the owner's settings or a policy file could not be read,
    #: so nobody said no: whoever removes the app's agent files copies them first.
    unread: bool = False


def app_refusal(
    name: str,
    *,
    action: str,
    origin: str | None = None,
    strict: bool = False,
    execution_action: str = "",
    admitted: dict[str, int] | None = None,
    manifest: AppManifest | None = None,
) -> AppRefusal | None:
    """Why *name* may not run, or ``None`` when nothing refuses it.

    *action* is the admission action: an activation lets the installed version stand in
    for a manifest that names none (``admission.app_version_refusal``). *origin* is the
    origin of the app's record, read from it when ``None``: a built-in whose copy ships
    here is unsigned, so admission is not asked about it
    (``execution.exempt_from_admission``). *strict* makes the governance evaluator refuse
    what it cannot evaluate, where it otherwise has no opinion. *execution_action* names
    what the caller is about to do, for the execution decision and its audit row; without
    it that question is left to a caller that asks it itself. *admitted* counts the
    admissions of a pass over every app (``execution.app_execution_denied``). A supplied
    *manifest* is reused for admission, so a caller's declaration and verdict share a read.
    """
    # Read when asked: the app manager imports the execution decision while it loads.
    from kiro_crew.apps.admission import app_admission_denied
    from kiro_crew.apps.execution import (
        UnreadDenial,
        app_execution_denied,
        exempt_from_admission,
        shipped_builtin_app_root,
    )
    from kiro_crew.apps.manager import _app_activation_denied, _read_installed, get_app_manifest

    asked = "governance"
    try:
        denied = _app_activation_denied(name, fail_closed=strict)
        if denied:
            return AppRefusal(denied, asked, unread=isinstance(denied, UnreadDenial))
        asked = "admission"
        if origin is None:
            record = _read_installed(name)
            origin = record.origin if record is not None else ""
        if not exempt_from_admission(name, origin):
            if manifest is None:
                manifest = get_app_manifest(name)
            denied = app_admission_denied(name, manifest=manifest, action=action)
            if denied:
                unread = manifest is None or isinstance(denied, UnreadDenial)
                return AppRefusal(denied, asked, unread=unread)
        if execution_action:
            asked = "execution"
            root = shipped_builtin_app_root(name)
            denied = app_execution_denied(
                name,
                action=execution_action,
                app_root=root,
                caller="gateway",
                admitted=admitted,
            )
            if denied:
                return AppRefusal(denied, asked, unread=isinstance(denied, UnreadDenial))
    except Exception as exc:  # noqa: BLE001 - a question with no answer refuses
        return AppRefusal(f"{asked} re-vet error: {exc}", asked, exc, unread=True)
    return None

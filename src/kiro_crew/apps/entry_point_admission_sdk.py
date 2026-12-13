"""The fleet admission answer for a package that plugs into an app's own entry points.

An app that lets separately installed packages add to it through an entry-point group
of its own (a companion that registers extra signal sources) imports each package's
code into the gateway process. Whether that package may load is the fleet's decision,
the same one the gateway makes for a platform plugin: the admission policy under the
data home (or the ``KIROCREW_ADMISSION_POLICY`` override), with its kill switch,
allowlist, signature and capability ceiling, evaluated before the package's code runs.
A former built-in asked that by private name and seeded the policy file itself when
none was there.

:func:`entry_point_admission` asks it for the app, by reference to
``platform.admission``, and changes nothing:

* **Read-only.** It loads the policy and evaluates one entry point. It never seeds or
  rewrites the policy file, which stays the gateway's first-run job
  (``agent.run_first_run_setup``), and never loads the entry point.
* **Fail-closed.** A missing or unreadable policy is the restrictive policy
  ``load_admission_policy`` answers with, so nothing is admitted on it; an evaluation
  that raises, an answer that is not a plain ``True`` and an allowed answer that
  cannot be recorded are not admitted either.
* **Audited.** Every answer leaves one row in the security event log under the app:
  ``<app>.entry_point_admission``, ``allowed`` or ``denied``, naming the group and the
  entry point. The allowed row is written synchronously and must land, so a package
  is never admitted unrecorded; a denial row is best effort, since the answer is
  already the refusal.
* **The app's own group only.** It answers for a group the app names for its own
  packages, never for the gateway's platform group (``platform.discovery
  .PLUGIN_GROUP``): what composes the edition is admitted at boot, by boot.

``AppContext.entry_point_admission`` is the one caller, for the context's own name.
Not gated by a permission: it only answers, and only ever refuses more than an app
that loaded the package without asking.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 40.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The audit row's operation, after the app's name.
_OPERATION = "entry_point_admission"


@dataclass(frozen=True)
class EntryPointAdmission:
    """What :func:`entry_point_admission` decided for one entry point.

    ``admitted`` is True only when the fleet's policy admitted the package and the
    decision was recorded; ``reason`` is the policy's own wording, or why the answer
    could not be reached.
    """

    admitted: bool
    reason: str


def _core_groups() -> frozenset[str]:
    """The entry-point groups the gateway itself admits, read at each call."""
    from kiro_crew.platform.discovery import PLUGIN_GROUP

    return frozenset({PLUGIN_GROUP})


def _decide(ep: Any) -> EntryPointAdmission:
    """The policy's answer for *ep*, never raising: any failure is not admitted."""
    group = getattr(ep, "group", "")
    if not isinstance(group, str) or not group.strip():
        return EntryPointAdmission(False, "the entry point names no group")
    if group in _core_groups():
        return EntryPointAdmission(
            False, f"entry-point group {group!r} is the gateway's own, admitted at boot"
        )
    try:
        from kiro_crew.platform.admission import evaluate_admission, load_admission_policy

        decision = evaluate_admission(ep, load_admission_policy())
    except Exception:  # noqa: BLE001 - "the gate broke" never reads as "the gate said yes"
        logger.warning("entry-point admission could not be evaluated", exc_info=True)
        return EntryPointAdmission(False, "the admission check could not be evaluated")
    reason = decision.reason if isinstance(decision.reason, str) else ""
    return EntryPointAdmission(decision.allowed is True, reason)


def entry_point_admission(app_name: str, ep: Any) -> EntryPointAdmission:
    """Whether the fleet admits the package behind *ep*, for *app_name*'s own group.

    *ep* is an ``importlib.metadata.EntryPoint`` the app found in its own group; it is
    evaluated, never loaded. Anything else is :class:`TypeError`, before anything is
    read. Blocking (the policy file and the package's manifest are read): call it off
    the event loop.
    """
    import importlib.metadata

    from kiro_crew.apps.audit_sdk import AuditSDK

    if not isinstance(ep, importlib.metadata.EntryPoint):
        raise TypeError("entry_point_admission takes an importlib.metadata.EntryPoint")
    answer = _decide(ep)
    audit = AuditSDK(app_name, named_by_gateway=True)
    resources = f"group={ep.group} entry_point={ep.name}"
    if answer.admitted:
        try:
            audit.record_or_raise(_OPERATION, "allowed", resources=resources)
        except Exception:  # noqa: BLE001 - an admission nobody can reconstruct is refused
            logger.warning("app %s: entry-point admission could not be recorded", app_name)
            answer = EntryPointAdmission(False, "the admission decision could not be recorded")
        else:
            return answer
    audit.record(_OPERATION, "denied", resources=resources, error=answer.reason)
    return answer


__all__ = ["EntryPointAdmission", "entry_point_admission"]

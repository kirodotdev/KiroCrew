"""The eligibility checks of built-in adoption, each answering with a reason code.

Tree checks (E7, E8, E10, :func:`pinned_tree_refusal`) depend only on the pinned
tree and the wheel, so a failure is never retried for that pin. Host, policy and
permission checks (E3, E4, E5, E6, E9) depend on this host's configuration and are
re-run at every boot without a network call. Nothing here names an app: the core
name tables E10 consults are read from their owning modules.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from kiro_crew.apps import host_data_grants
from kiro_crew.apps.agent_tool_grants import GRANT_FAMILY as AGENT_TOOLS_GRANT_FAMILY
from kiro_crew.apps.app_workflows import GRANT_FAMILY as WORKFLOWS_GRANT_FAMILY
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_mcp import adopted_mcp_servers_refusal
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin
from kiro_crew.apps.builtin_adoption_state import GrantPlan
from kiro_crew.apps.hosts_grant import GRANT_FAMILY as HOSTS_GRANT_FAMILY
from kiro_crew.apps.members_grant import GRANT_FAMILY as MEMBERS_GRANT_FAMILY
from kiro_crew.apps.pods_grant import GRANT_FAMILY as PODS_GRANT_FAMILY
from kiro_crew.apps.pull_requests_grant import GRANT_FAMILY as PULL_REQUESTS_GRANT_FAMILY
from kiro_crew.apps.slack_grant import GRANT_FAMILY as SLACK_GRANT_FAMILY
from kiro_crew.apps.unattended_grant import GRANT_FAMILY as UNATTENDED_GRANT_FAMILY
from kiro_crew.apps.webhook_connections_grant import (
    GRANT_FAMILY as WEBHOOK_CONNECTIONS_GRANT_FAMILY,
)
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: Reason codes a later attempt may cure without a new pin (re-checked every boot).
RECHECKED_CODES = frozenset(
    {
        "admission_denied",
        "trust_conflict",
        "trust_overlay_owned",
        "permission_widening",
        "platform_mismatch",
        "host_too_old",
        "host_sdk_too_old",
    }
)

#: Reason codes that end adoption for this pin commit.
NEVER_RETRIED_CODES = frozenset(
    {
        "commit_not_found",
        "archive_digest_mismatch",
        "tree_digest_mismatch",
        "manifest_identity_mismatch",
        "version_mismatch",
        "tree_requires_build",
        "tree_has_link",
        "tree_unportable_name",
        "tree_too_large",
        "pinned_feature_unsupported",
    }
)

#: Transient failures: retried with backoff.
TRANSIENT_CODES = frozenset(
    {
        "network_unreachable",
        "network_timeout",
        "http_status",
        "disk_full",
        "config_unreadable",
        "stage_io_failed",
    }
)

ALL_REASON_CODES = RECHECKED_CODES | NEVER_RETRIED_CODES | TRANSIENT_CODES

#: Root files that would make an install run a build step. Adoption never builds.
_BUILD_INPUTS = ("package.json", "pyproject.toml", "setup.py", "requirements.txt", ".gitattributes")

#: The ``update_consent._BOOL_FIELDS`` flags that :func:`widening_refusal`'s flag loop
#: leaves to another reading, each with its reason. Every other flag on that list, the
#: one an automatic update waits for the owner on, is held to the copy, so a flag added
#: to it later is held to the copy here with no edit.
_LEFT_TO_ANOTHER_READING: dict[str, str] = {
    "hiddenSessions": (
        "it grants nothing: it moves only chats the app itself creates out of a list "
        "(app-kit-platform.md section 23a)"
    ),
    "sessionApproval": (
        "judged together with its scope by manager._session_control_widening, "
        "the reading the adoption swap gives it"
    ),
    "memberThreads": (
        "the member-thread scope of sessionApproval, judged together with it by "
        "manager._session_control_widening"
    ),
}

#: The grant families whose held entries the held-back check of E9 and the one of the
#: adoption swap (``manager_install.update_app``) both carry as they stand. Each is held
#: to the copy by a check of its own, and its approval is read where it is used:
#:
#: - ``agentTools``: the tools equal to the copy's block list with no grant
#:   (``app_agent_tools._within_wheel_copy``); every other tool waits, carried held,
#:   for the owner's approval on the app's page (``app_agent_tools.ceiling_entries``);
#: - ``workflows``: held to the copy's list by :func:`widening_refusal`, its approval
#:   read at each start (``workflows_sdk``);
#: - ``members``, ``slack``, ``pullRequests`` and ``webhookConnections``: the flag held to
#:   the copy's, the approval read on every call; on a built-in it is the copy's own
#:   (``manager.builtin_approved_grants``);
#: - ``unattended``, ``pods`` and ``hosts``: the flag held to the copy's, the approval read
#:   before every unattended task and on every ``ctx.pods`` and ``ctx.hosts`` call
#:   (``flag_grant.FlagGrant``). Each
#:   is the owner's even on a built-in (:data:`OWNER_HELD_FAMILIES`), so with none stored
#:   the swap carries the entry held until they approve it.
#:
#: ``hostData`` is not among them: of it, both carry only the entries
#: ``host_data_grants.OWNER_ONLY_ENTRIES`` names (:func:`held_outside_carried`). Each is the
#: owner's even on a built-in (``manager.builtin_approved_grants``), so the swap carries it
#: held until they approve it on the app's page, and any other held ``hostData`` entry
#: refuses the adoption. ``api`` is not among them either: of it, both carry only the
#: entries the copy's own ``host_grants`` row holds for its owner
#: (``builtin_host_grants.owner_held_api_entries``), held the same way.
#:
#: E9 runs on the same verified tree just before the swap (``builtin_adoption_apply``),
#: so the two agree on every tree: one E9 passes is one the swap adopts.
ADOPTION_CARRIED_FAMILIES = (
    AGENT_TOOLS_GRANT_FAMILY,
    WORKFLOWS_GRANT_FAMILY,
    MEMBERS_GRANT_FAMILY,
    UNATTENDED_GRANT_FAMILY,
    SLACK_GRANT_FAMILY,
    PODS_GRANT_FAMILY,
    PULL_REQUESTS_GRANT_FAMILY,
    HOSTS_GRANT_FAMILY,
    WEBHOOK_CONNECTIONS_GRANT_FAMILY,
)

#: The carried families only the owner approves, even on a built-in: a built-in's copy
#: declaring one approves none of it (``manager.builtin_approved_grants``), and the swap
#: carries it held until the owner approves it on the app's page. ``unattended`` lets the
#: app's agents run tasks no one watches; ``pods`` lets the app read a running pod's API
#: and mint the owner's sign-in to it (``pods_sdk``); ``hosts`` lets it launch machines that
#: bill the owner's AWS account (``hosts_sdk``). Each is also in
#: :data:`ADOPTION_CARRIED_FAMILIES`, so a held entry never refuses an adoption.
OWNER_HELD_FAMILIES = (UNATTENDED_GRANT_FAMILY, PODS_GRANT_FAMILY, HOSTS_GRANT_FAMILY)


def held_outside_carried(
    held: dict[str, list[str]], owner_held_api: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    """What of *held* an adoption may not carry, by family.

    Every family but :data:`ADOPTION_CARRIED_FAMILIES`, of ``hostData`` every entry but
    those only the owner approves (``host_data_grants.OWNER_ONLY_ENTRIES``, read at each
    call), and of ``api`` every entry but *owner_held_api*, those the copy's own
    ``host_grants`` row holds for its owner (``GrantBaseline.owner_held_api``). The
    held-back check of :func:`widening_refusal` and the adoption swap's own
    (``manager_install.update_app``) both read this one answer, so they agree on every tree.
    """
    outside = {f: list(e) for f, e in held.items() if f not in ADOPTION_CARRIED_FAMILIES}
    family = host_data_grants.GRANT_KEY
    if family in outside:
        only_owner = host_data_grants.OWNER_ONLY_ENTRIES
        outside[family] = [e for e in outside[family] if e not in only_owner]
    if owner_held_api and "api" in outside:
        outside["api"] = [e for e in outside["api"] if e not in owner_held_api]
    return outside


def _version_newer(left: str, right: str) -> bool:
    from kiro_crew.apps.version import parse_version

    try:
        return parse_version(left) > parse_version(right)
    except ValueError:
        return False


def core_named_apps() -> frozenset[str]:
    """App names a core table keys a capability on (each needs its own parity seam).

    Read from the owning modules on every call, so a table that grows is honoured
    without editing this module, and this module names no app itself.
    """
    names: set[str] = set()
    try:
        from kiro_crew import webhook_sources

        names.update(
            value
            for key, value in vars(webhook_sources).items()
            if key.startswith("SOURCE_") and isinstance(value, str)
        )
        from kiro_crew.apps.routes import _BUILTIN_SERVICE_APPS

        names.update(_BUILTIN_SERVICE_APPS)
    except Exception:  # noqa: BLE001 - an unreadable table refuses every pin
        logger.error("core app-name tables unreadable; refusing adoption", exc_info=True)
        raise
    return frozenset(names)


def _raw_manifest(tree_root: Path) -> dict[str, Any]:
    try:
        raw = loads_user_json((tree_root / "app.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _cron_lacks_own_agent(manifest: Any, tree_root: Path) -> bool:
    """Whether a cron of the tree starts a model turn on an agent the tree does not declare.

    This host refuses an app's model-turn cron that names no agent
    (``cron_service.identity.app_schedule_lacks_agent``), so such a tree would fail
    every fire once adopted. A named agent must be one of the tree's own ``agents``:
    any other name resolves to a host agent of that name.
    """
    from kiro_crew.apps.manifest_containment import _declared_agent_names
    from kiro_crew.cron_service.identity import app_schedule_lacks_agent

    own: set[str] | None = None
    for cron in getattr(manifest, "crons", None) or []:
        if cron.command or cron.script:
            continue
        if app_schedule_lacks_agent(cron.agent, "", agent_sequence=cron.agent_sequence):
            return True
        if own is None:
            own = _declared_agent_names(list(manifest.agents), tree_root)
        if any(name and name not in own for name in [cron.agent, *cron.agent_sequence]):
            return True
    return False


def pinned_tree_refusal(
    pin: AdoptionPin,
    manifest: Any,
    tree_root: Path,
    *,
    shipped_manifest: Any = None,
    record_version: str = "",
    frozen_servers: Any = None,
) -> str | None:
    """E7, E8 and E10 against a verified copy of the pinned tree, or None.

    *manifest* is the parsed ``AppManifest`` at *tree_root*; *shipped_manifest* the
    wheel built-in's (its version must equal the pin's, which keeps a one-release
    downgrade data-safe, and its ``mcpServers`` are the ceiling of the stdio servers
    the tree may carry, :mod:`kiro_crew.apps.builtin_adoption_mcp`); *record_version*
    the installed record's; *frozen_servers* that ceiling once the wheel copy is gone,
    as the pin row froze it from the deleted copy.
    """
    if manifest is None or getattr(manifest, "name", None) != pin.name:
        return "manifest_identity_mismatch"
    if manifest.version != pin.version or _version_newer(record_version or "0", pin.version):
        return "version_mismatch"
    if shipped_manifest is not None and getattr(shipped_manifest, "version", "") != pin.version:
        return "version_mismatch"
    if any((tree_root / name).exists() for name in _BUILD_INPUTS):
        return "tree_requires_build"
    raw = _raw_manifest(tree_root)
    if manifest.ui.overlays or raw.get("defaultEnabled") is True:
        return "pinned_feature_unsupported"
    refusal = adopted_mcp_servers_refusal(
        manifest, tree_root, shipped_manifest, frozen_servers=frozen_servers
    )
    if refusal is not None:
        return refusal
    if _cron_lacks_own_agent(manifest, tree_root):
        return "pinned_feature_unsupported"
    try:
        if pin.name in core_named_apps():
            return "pinned_feature_unsupported"
    except Exception:  # noqa: BLE001 - logged in core_named_apps
        return "pinned_feature_unsupported"
    return None


def needs_newer_sdk(pin: AdoptionPin) -> bool:
    """E5 without a tree: True when this build's seam level is below the pin's minimum.

    Both sides are constants of the build, so STAGE fetches nothing and APPLY
    materializes nothing for such a pin: the answer cannot change until an upgrade.
    """
    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

    return pin.min_app_sdk_level > APP_SDK_LEVEL


def host_refusal(pin: AdoptionPin, manifest: Any) -> str | None:
    """E3 and E5: this gateway can run the pinned version, or the reason it cannot."""
    from kiro_crew.apps.version import check_min_version

    if check_min_version(manifest.minKiroCrewVersion or "") is not None:
        return "host_too_old"
    if needs_newer_sdk(pin):
        return "host_sdk_too_old"
    if not manifest.platform.supports_platform(sys.platform):
        return "platform_mismatch"
    return None


def admission_refusal(name: str, manifest: Any) -> str | None:
    """E4: the host's admission policy, applied as to any update. No exemption."""
    from kiro_crew.apps.admission import app_admission_denied

    return (
        "admission_denied"
        if app_admission_denied(name, manifest=manifest, action="update")
        else None
    )


def permission_refusal(
    name: str, manifest: Any, baseline: GrantBaseline | None = None
) -> str | None:
    """E9: what an adoption would hold back, turn off or turn on past the copy, or None.

    The same computation ``update_app`` runs, against the record's live state, so
    an adopted app keeps every grant it held and its ``enabled`` flag. *baseline*,
    set once the wheel copy is gone (``builtin_adoption_baseline.no_copy_baseline``),
    replaces the record's ``app.json`` copy and approved set, which nothing rewrites
    without a copy; the record must still exist.
    """
    from kiro_crew.apps.builtin_host_grants import owner_held_api_entries
    from kiro_crew.apps.manager import (
        _effective_approved_grants,
        _read_installed,
        get_app_manifest,
    )
    from kiro_crew.apps.point_grants import grant_source

    old_manifest = get_app_manifest(name)
    existing = _read_installed(name, manifest=old_manifest)
    if existing is None:
        return "permission_widening"
    if baseline is None:
        baseline = GrantBaseline(
            permissions=old_manifest.permissions if old_manifest else None,
            grants=grant_source(old_manifest),
            approved=_effective_approved_grants(name, existing),
            owner_held_api=owner_held_api_entries(name),
        )
    return widening_refusal(manifest, baseline)


def widening_refusal(manifest: Any, baseline: GrantBaseline) -> str | None:
    """E9 of *manifest* against *baseline*, or None. Reads nothing from disk.

    An adoption has no owner step, like an automatic update, so an adopted copy turns on
    an on/off permission only where the copy it replaces does, and holds nothing back the
    swap does not carry (:func:`held_outside_carried`).
    """
    from kiro_crew.apps.manager import (
        _approved_grants_after_manifest_change,
        _held_back_entries,
        _session_control_widening,
    )
    from kiro_crew.apps.point_grants import grant_source
    from kiro_crew.apps.update_consent import _BOOL_FIELDS

    old = baseline.permissions
    new = manifest.permissions
    # Session control as the swap judges it (``update_app``): the grant newly declared,
    # or its member-thread scope newly declared on a held grant.
    if _session_control_widening(old, new) is not None:
        return "permission_widening"
    # Each flag an automatic update waits for the owner on (``update_consent``), read
    # from that list, so one added there is held to the copy here too.
    for flag in _BOOL_FIELDS:
        if flag in _LEFT_TO_ANOTHER_READING:
            continue
        if getattr(new, flag) and not (old and getattr(old, flag)):
            return "permission_widening"
    # The chats its page may open, too: no prefix, folder, agent or memory mode the
    # wheel copy does not declare.
    launch = new.chatLaunch
    if launch is not None and not launch.within(old.chatLaunch if old else None):
        return "permission_widening"
    declared = grant_source(manifest)
    approved = _approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=declared,
    )
    # A workflow is held to the wheel copy's list, never to an approved set: a set the
    # record stored before the family existed approves none, while each start reads
    # the owner's approval itself (``workflows_sdk``). So one both copies declare is
    # no widening, and one only this copy declares is.
    workflows = (declared or {}).get(WORKFLOWS_GRANT_FAMILY) or []
    wheel_workflows = (baseline.grants or {}).get(WORKFLOWS_GRANT_FAMILY) or []
    if any(workflow not in wheel_workflows for workflow in workflows):
        return "permission_widening"
    # Nothing held back but what the swap carries too.
    held = _held_back_entries(approved, declared)
    if any(held_outside_carried(held, baseline.owner_held_api).values()):
        return "permission_widening"
    return None


def plan_grant(name: str, pin: AdoptionPin) -> GrantPlan | str:
    """E6: write a grant, reuse a same-repository one, or refuse (``trust_conflict``).

    A grant naming another repository is the operator's consent to that repository
    and is never overwritten.
    """
    from kiro_crew.apps.execution import trusted_app_repository
    from kiro_crew.apps.registry_pipeline.git_targets import _same_git_target

    current = trusted_app_repository(name)
    if not current:
        return GrantPlan(write=True)
    if _same_git_target(current, pin.repository):
        return GrantPlan(write=False)
    return "trust_conflict"

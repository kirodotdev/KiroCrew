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

from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_mcp import adopted_mcp_servers_refusal
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin
from kiro_crew.apps.builtin_adoption_state import GrantPlan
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
    """E9: what ``update_app`` would hold back or newly ask consent for, or None.

    The same computation ``update_app`` runs, against the record's live state, so
    an adopted app keeps every grant it held and its ``enabled`` flag. *baseline*,
    set once the wheel copy is gone (``builtin_adoption_baseline.no_copy_baseline``),
    replaces the record's ``app.json`` copy and approved set, which nothing rewrites
    without a copy; the record must still exist.
    """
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
        )
    return widening_refusal(manifest, baseline)


def widening_refusal(manifest: Any, baseline: GrantBaseline) -> str | None:
    """E9 of *manifest* against *baseline*, or None. Reads nothing from disk."""
    from kiro_crew.apps.app_workflows import GRANT_FAMILY as WORKFLOWS_GRANT_FAMILY
    from kiro_crew.apps.manager import _approved_grants_after_manifest_change, _held_back_entries
    from kiro_crew.apps.members_grant import GRANT_FAMILY as MEMBERS_GRANT_FAMILY
    from kiro_crew.apps.pods_grant import GRANT_FAMILY as PODS_GRANT_FAMILY
    from kiro_crew.apps.point_grants import grant_source
    from kiro_crew.apps.slack_grant import GRANT_FAMILY as SLACK_GRANT_FAMILY
    from kiro_crew.apps.unattended_grant import GRANT_FAMILY as UNATTENDED_GRANT_FAMILY

    old = baseline.permissions
    if manifest.permissions.sessionApproval and not (old and old.sessionApproval):
        return "permission_widening"
    # Each declared at the trust prompt, so an adopted copy declares it only where
    # the wheel copy the owner already runs does.
    if manifest.permissions.chatSlots and not (old and old.chatSlots):
        return "permission_widening"
    # The same for the operator's MCP inventory, also declared at the trust prompt.
    if manifest.permissions.mcpInventory and not (old and old.mcpInventory):
        return "permission_widening"
    # The same for its long-lived sandboxed children, also declared at the trust prompt.
    if manifest.permissions.sandboxedChildren and not (old and old.sandboxedChildren):
        return "permission_widening"
    # The same for the Bots it creates and retires, also declared at the trust prompt.
    if manifest.permissions.members and not (old and old.members):
        return "permission_widening"
    # The same for its unattended agent tasks, also declared at the trust prompt.
    if manifest.permissions.unattended and not (old and old.unattended):
        return "permission_widening"
    # The same for its Slack posts, also declared at the trust prompt.
    if manifest.permissions.slack and not (old and old.slack):
        return "permission_widening"
    # The same for its pod calls, also declared at the trust prompt.
    if manifest.permissions.pods and not (old and old.pods):
        return "permission_widening"
    # The same for the chats its page may open: no prefix, folder, agent or memory
    # mode the wheel copy does not declare.
    launch = manifest.permissions.chatLaunch
    if launch is not None and not launch.within(old.chatLaunch if old else None):
        return "permission_widening"
    approved = _approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=grant_source(manifest),
    )
    held = _held_back_entries(approved, grant_source(manifest))
    # An adopted record's agent tools are held to the wheel copy's
    # (``app_agent_tools._within_wheel_copy``), never to an approved set.
    held.pop("agentTools", None)
    # A workflow is held to the wheel copy's list, never to an approved set: a set the
    # record stored before the family existed approves none, while each start reads
    # the owner's approval itself (``workflows_sdk``). So one both copies declare is
    # no widening, and one only this copy declares is.
    workflows = (grant_source(manifest) or {}).get(WORKFLOWS_GRANT_FAMILY) or []
    wheel_workflows = (baseline.grants or {}).get(WORKFLOWS_GRANT_FAMILY) or []
    if any(workflow not in wheel_workflows for workflow in workflows):
        return "permission_widening"
    held.pop(WORKFLOWS_GRANT_FAMILY, None)
    # ``permissions.members`` is the flag compared with the wheel copy's above. Its
    # approval is read on every call (``app_members_sdk.grant_refusal``), so it is no
    # widening when both declare it. On a built-in that approval is the copy's own: the
    # copy approves it by shipping (``manager.builtin_approved_grants``), and the swap
    # carries it.
    held.pop(MEMBERS_GRANT_FAMILY, None)
    # ``permissions.unattended`` likewise: compared above, its approval read before every
    # unattended task (``flag_grant.FlagGrant.refusal``). It is the owner's even on a
    # built-in, whose copy never approves it, so the swap carries the owner's stored
    # approval and, with none stored, carries it held until the owner approves it:
    # ``manager_install.update_app``'s own held check pops it too.
    held.pop(UNATTENDED_GRANT_FAMILY, None)
    # ``permissions.slack`` likewise: compared above, its approval read on every call,
    # and on a built-in the copy's own, as for members.
    held.pop(SLACK_GRANT_FAMILY, None)
    # ``permissions.pods`` likewise: compared above, its approval read on every call.
    held.pop(PODS_GRANT_FAMILY, None)
    if any(held.values()):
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

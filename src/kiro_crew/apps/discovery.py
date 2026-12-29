"""Builtin Auto-Discovery — scan builtins/ directory for app manifests.

Discovers builtins by scanning the filesystem: each subdirectory of
``builtins/`` that contains a valid ``app.json`` is registered as a builtin app.
"""

from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

from kiro_crew import enqueue_only_pool
from kiro_crew.apps.manifest import AppManifest

logger = logging.getLogger(__name__)

#: The last scan of the package's ``builtins/`` that read every manifest whole:
#: ``((directory, inode, mtime), the apps it found)``.
_package_scan: tuple[tuple[Path, int, int], list[dict[str, Any]]] | None = None


def _get_builtins_dir() -> Path:
    """Return the path to the builtins/ directory within the KiroCrew package."""
    return Path(__file__).parent / "builtins"


def _manifest_to_builtin_dict(manifest: AppManifest) -> dict[str, Any]:
    """Convert an AppManifest to the dict format expected by register_builtin_apps()."""
    d: dict[str, Any] = {
        "name": manifest.name,
        "version": manifest.version,
        "displayName": manifest.displayName,
        "description": manifest.description,
    }
    if manifest.author:
        d["author"] = manifest.author
    if manifest.tags:
        d["tags"] = manifest.tags

    # Preserve extra fields (defaultEnabled, highlights, etc.)
    for key, value in manifest.extra.items():
        d[key] = value

    perms_d = manifest.permissions.to_dict()
    if perms_d:
        d["permissions"] = perms_d

    ui_d = manifest.ui.to_dict()
    if ui_d:
        d["ui"] = ui_d

    # Backend (including hooks)
    backend_d = manifest.backend.to_dict()
    if backend_d:
        d["backend"] = backend_d

    # Agents and skills are typed fields rather than ``extra``, so they must be
    # copied explicitly — otherwise they are stripped from the persisted
    # ``app.json`` that ``bridges.register_app`` re-reads, so a builtin's
    # declared agents are never symlinked into ``~/.kiro/agents`` and its skills
    # never registered.
    if manifest.agents:
        d["agents"] = list(manifest.agents)
    if manifest.skills:
        d["skills"] = list(manifest.skills)

    # Same reason as agents/skills above: a typed field missing here is stripped from
    # the persisted app.json, so a builtin's contributed commands would vanish from
    # the launcher while an external app's survived.
    contrib_d = manifest.contributes.to_dict()
    if contrib_d:
        d["contributes"] = contrib_d
    l10n_d = manifest.l10n.to_dict()
    if l10n_d:
        d["l10n"] = l10n_d
    desktop_d = manifest.desktop.to_dict()
    if desktop_d:
        d["desktop"] = desktop_d
    agent_tools_d = manifest.agentTools.to_dict()
    if agent_tools_d:
        d["agentTools"] = agent_tools_d

    if manifest.mcpServers:
        d["mcpServers"] = manifest.mcpServers
    if manifest.config_keys:
        d["config_keys"] = list(manifest.config_keys)

    if manifest.crons:
        d["crons"] = [c.to_dict() for c in manifest.crons]

    deps_d = manifest.dependencies.to_dict()
    if deps_d:
        d["dependencies"] = deps_d

    setup_d = manifest.setup.to_dict()
    if setup_d:
        d["setup"] = setup_d

    # Publish provider (Route B registry, §1.3)
    pp_d = manifest.publishProvider.to_dict()
    if pp_d:
        d["publishProvider"] = pp_d

    # The REMAINING declarative fields, same reasoning as the agents/skills block
    # above: this dict is what register_builtin_apps() persists as the
    # app.json snapshot, and register_app() reads that snapshot rather than the
    # packaged manifest — so any typed field not copied here is silently dropped
    # for every builtin. agents/skills is one instance of that class; these are
    # the rest of it, and the round-trip guard covers all of them.
    if manifest.sops:
        d["sops"] = list(manifest.sops)
    if manifest.jobFamilies:
        d["jobFamilies"] = list(manifest.jobFamilies)
    if manifest.credentialMasks:
        d["credentialMasks"] = list(manifest.credentialMasks)
    if manifest.agentReadOnlyDirs:
        d["agentReadOnlyDirs"] = list(manifest.agentReadOnlyDirs)
    if manifest.agentHomeMasks:
        d["agentHomeMasks"] = dict(manifest.agentHomeMasks)
    if manifest.agentWritableDirs is not None:
        d["agentWritableDirs"] = list(manifest.agentWritableDirs)
    if manifest.ownerCeilings:
        d["ownerCeilings"] = list(manifest.ownerCeilings)
    notif_d = manifest.notifications.to_dict()
    if notif_d:
        d["notifications"] = notif_d
    platform_d = manifest.platform.to_dict() if manifest.platform else {}
    if platform_d:
        d["platform"] = platform_d
    if manifest.license:
        d["license"] = manifest.license
    if manifest.minKiroCrewVersion:
        d["minKiroCrewVersion"] = manifest.minKiroCrewVersion
    if manifest.signer:
        d["signer"] = manifest.signer
    if manifest.signature:
        d["signature"] = manifest.signature

    return d


def discover_builtin_apps(builtins_dir: Path | None = None) -> list[dict[str, Any]]:
    """Scan builtins/ directory for app.json manifests.

    Returns list of app metadata dicts compatible with the existing
    register_builtin_apps() function signature.

    The package's own directory (no ``builtins_dir``) is scanned once per process:
    gateway boot asks for it from registration, the orphan check and the public-id
    read. The scan is reused while that directory's inode and mtime hold, and a scan
    that skipped a manifest or could not check one of its paths is not reused, so the
    next call scans again. Each call gets its own copy.

    Args:
        builtins_dir: Override path to builtins directory (for testing).
                      Defaults to the package's builtins/ directory.

    Returns:
        List of app metadata dicts, sorted by app name.
    """
    global _package_scan
    if builtins_dir is not None:
        return _scan_builtins(builtins_dir)[0]
    builtins_dir = _get_builtins_dir()
    try:
        st = builtins_dir.stat()
        stamp: tuple[Path, int, int] | None = (builtins_dir, st.st_ino, st.st_mtime_ns)
    except OSError:
        stamp = None
    cached = _package_scan
    if stamp is not None and cached is not None and cached[0] == stamp:
        return copy.deepcopy(cached[1])
    apps, whole = _scan_builtins(builtins_dir)
    if stamp is not None and whole:
        _package_scan = (stamp, copy.deepcopy(apps))
    return apps


def _scan_builtins(builtins_dir: Path) -> tuple[list[dict[str, Any]], bool]:
    """The apps under *builtins_dir*, and whether every manifest there was read whole."""
    apps: list[dict[str, Any]] = []
    if not builtins_dir.is_dir():
        logger.debug("Builtins directory not found: %s", builtins_dir)
        return apps, False

    whole = True
    for entry in sorted(builtins_dir.iterdir()):
        if not entry.is_dir():
            continue
        # Skip __pycache__ and hidden directories
        if entry.name.startswith((".", "_")):
            continue

        manifest_path = entry / "app.json"
        if not manifest_path.is_file():
            continue

        try:
            manifest = AppManifest.from_json_file(manifest_path)
            unchecked: list[str] = []
            errors = manifest.validate(app_root=entry, unchecked=unchecked)
            if errors:
                whole = False
                logger.warning(
                    "Skipping builtin %s: validation errors: %s",
                    entry.name,
                    "; ".join(errors),
                )
                continue
            if unchecked:
                whole = False
                # The path screen did not answer, which is not a verdict on the
                # shipped manifest. The builtin stays listed (and so is not read
                # as orphaned); registration screens each path again and retries.
                # At interpreter exit the pools refuse new work, so the screen cannot answer.
                log = logger.debug if enqueue_only_pool._exiting else logger.warning
                log(
                    "Builtin %s: paths not checked yet, keeping it listed: %s",
                    entry.name,
                    "; ".join(unchecked),
                )
            apps.append(_manifest_to_builtin_dict(manifest))
            logger.debug("Discovered builtin app: %s v%s", manifest.name, manifest.version)
        except ValueError as exc:
            whole = False
            logger.warning("Failed to parse builtin manifest %s: %s", manifest_path, exc)
        except Exception as exc:
            whole = False
            if enqueue_only_pool._exiting and isinstance(exc, RuntimeError):
                # Every pool refuses new work once the interpreter starts to exit, so
                # a scan still running in a daemon thread then fails on each manifest.
                logger.debug("Builtin manifest not read at interpreter exit: %s", manifest_path)
                continue
            logger.warning(
                "Unexpected error loading builtin manifest: %s",
                manifest_path,
                exc_info=True,
            )

    logger.info("Discovered %d builtin app(s) from %s", len(apps), builtins_dir)
    return apps, whole

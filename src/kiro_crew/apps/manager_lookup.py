"""Reading installed apps: the app list, one app's row, enablement, and agent ownership.

``list_apps``, ``get_app``, ``app_enabled_state`` / ``is_app_enabled``,
the source and provenance setters, and which installed app owns an agent and whether a
session bound to it may run (``owning_app_for_agent``, ``app_command_agent_refusal``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import functools
import logging
import stat
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator

from kiro_crew.apps.composer_action_grants import composer_action_grant_row
from kiro_crew.apps.desktop_capabilities import desktop_capabilities_grant_row
from kiro_crew.apps.execution import shipped_builtin_app_root
from kiro_crew.apps.link_open_grants import link_open_grant_row
from kiro_crew.apps.link_preview_grants import link_preview_grant_row
from kiro_crew.apps.manager_builtins import detect_orphaned_builtins
from kiro_crew.apps.manager_records import (
    APP_MANIFEST_FILENAME,
    INSTALLED_META_FILENAME,
    InstalledApp,
    InstalledRecordShapeError,
    _approved_grants_row,
    _is_sidecar_entry,
    _manifest_reader,
    _read_approved_grants,
    _read_installed,
    _recorded_app_names,
    _write_installed,
    app_dir,
    apps_dir,
    hold_app_record_lock,
    holds_app_record_locks,
)
from kiro_crew.apps.manifest import AppManifest, contain_command_agents
from kiro_crew.apps.message_action_grants import message_action_grant_row
from kiro_crew.apps.protected_app_state import owner_disabled
from kiro_crew.apps.selection_action_grants import selection_action_grant_row
from kiro_crew.apps.user_session_reach import user_session_reach_grant_row
from kiro_crew.apps.worker_auto_approve import worker_auto_approve_grant_row
from kiro_crew.platform_compat import is_link_or_junction

logger = logging.getLogger("kiro_crew.apps.manager")


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def _app_registered_agent(app_name: str, agent: str) -> bool:
    """Whether registration wrote *app_name*'s own agent *agent* into the agents dir.

    True only when :func:`_app_agent_registration` reports ``"ok"``.
    """
    return _app_agent_registration(app_name, agent)[0] == "ok"


def _app_agent_registration(app_name: str, agent: str) -> tuple[str, tuple[str, ...]]:
    """Whether *app_name*'s own agent *agent* is registered, and the clashing files.

    The status is ``"ok"``, ``"missing"``, ``"ambiguous"`` or ``"unverifiable"``.
    The second item names a competing file for ``"ambiguous"`` and carries the
    refusal reason for ``"unverifiable"``.

    Judged from the namespaced config ``_register_agents`` writes (``app--agent.json``)
    and the bare ``name`` it carries, so every skip reason registration has -- an
    unresolved template, an unsafe name, a malformed spec -- counts, including ones
    added later. Anything unreadable reads as not registered.

    Read through the hardened agent-spec reader, never a bare ``read_text``: the agents
    dir is user-writable, so this file may be a symlink to a sensitive path, and the
    reader refuses (and audits) that before any byte is read.

    The name must also be UNIQUE in the agents dir. Sessions select an agent by its
    bare declared ``name``, so if a host spec (or another app's) declares the same
    name, which file a session resolves to is not this app's to decide, and the
    app-authored prompt could run with that other spec's tools and auto-approvals.
    An ambiguous name is refused rather than guessed at.

    This listing checks only the USER-level agents dir. A checkout's spec of the
    same name never runs as the app's agent: the session the command opens carries
    ``app_agent_owner``, and its turns launch the registered file
    (:func:`app_command_agent_refusal`).
    """
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_sdk import agents_dir_competing_claim
    from kiro_crew.apps import bridges  # bridges imports this module

    agents_dir = bridges._kiro_agents_dir()
    path = agents_dir / (bridges._safe_link_name(bridges._namespace(app_name, agent)) + ".json")
    # Screened before the reader resolves it: the reader's ``resolve()`` would follow
    # a link to wherever it points (on Windows, a UNC share is probed by the resolve
    # itself), so the link's own target is checked first and a refused one is reported
    # rather than followed.
    screened = _screened_spec_path(path)
    if screened is None:
        return "unverifiable", (
            f"the agent entry at {path} could not be verified, so Kiro Crew cannot "
            "confirm it is the app's agent. Fix or remove that entry, then run the "
            "command again from the command palette.",
        )
    data = _read_agent_spec(screened, operation="list_apps_command_agent", source="unknown")
    if not (isinstance(data, dict) and data.get("name", path.stem) == agent):
        return "missing", ()
    claim = agents_dir_competing_claim(agent, agents_dir, path)
    if claim is None:
        return "ok", ()
    if claim.kind == "claimed":
        return "ambiguous", (Path(claim.detail).name,)
    return "unverifiable", (claim.detail,)


def _app_display_name(app_name: str) -> str:
    """The ``displayName`` the dashboard shows for *app_name*, or the id when unreadable.

    ``app.json`` is app-writable, so it is read through the hardened
    ``_read_agent_spec`` reader: a symlink whose resolved target is sensitive is
    refused and audited before any byte is read, and a refusal falls back to the id.
    """
    from kiro_crew.agent_discovery import _read_agent_spec

    try:
        screened = _screened_spec_path(app_dir(app_name) / APP_MANIFEST_FILENAME)
        if screened is None:
            return app_name
        data = _read_agent_spec(screened, operation="app_command_agent_label", source="unknown")
    except Exception:  # noqa: BLE001 - a label must never fail the refusal it labels
        return app_name
    label = data.get("displayName") if isinstance(data, dict) else None
    return label if isinstance(label, str) and label.strip() else app_name


def _screened_spec_path(path: Path, *, canonical_gate: bool = False) -> Path | None:
    """*path* as the screened canonical path to read, or None when the screen refuses.

    :func:`kiro_crew.hooks.validate_file_path` reads a link's own target before
    anything resolves it, so a link into a protected location or an untrusted share
    is refused without being followed; the caller then reads the canonical path
    the screen returned. *canonical_gate* answers inline off the event loop,
    with no resolver-pool submission.
    """
    from kiro_crew import hooks

    try:
        # Passed only when set: a default call keeps the one-argument shape stand-ins take.
        if canonical_gate:
            screened = hooks.validate_file_path(str(path), canonical_gate=True)
        else:
            screened = hooks.validate_file_path(str(path))
    except (OSError, ValueError):
        return None
    return None if screened is None else Path(screened)


def app_agent_backend_refusal(owner: str) -> str:
    """Why a session bound to app *owner*'s agent cannot run on its backend.

    Only kiro-cli (``--agent``) and KAS (the spec Crew reads and sends) launch an
    agent from its spec; every other backend would run the app-authored prompt
    without the app's spec, its tools or its approvals. App-owned sessions are
    therefore limited to those two, and a session on any other backend is refused
    rather than given a per-backend way to load the spec. Reads the app's manifest
    for its label; call it off the event loop.
    """
    app = _app_display_name(owner)
    return (
        f"{app} can't run here: its agent runs only on the KAS or Kiro backend, and "
        "this chat runs on another one. Set the agent backend (agent.acp_backend) to "
        "KAS or Kiro, then run the command again from the command palette."
    )


def app_agent_launch_refusal(owner: str, detail: str) -> str:
    """Why app *owner*'s agent cannot launch: its launch copy failed with *detail*.

    Reads the app's manifest for its label; call it off the event loop.
    """
    return f"{_app_display_name(owner)} can't run: {detail}"


def app_command_agent_refusal(owner: str, agent: str) -> str | None:
    """Why a session bound to app *owner*'s agent must not run as *agent* now, or None.

    A turn on a session a palette command opened for the app's own agent runs only
    while the app's materialized ``<app>--<agent>.json`` is installed and is the only
    user-level spec declaring *agent*, and *agent* is not a name Kiro Crew reserves.
    No checkout is consulted: neither allowed backend lets a checkout's spec of that
    name stand in for the app's. On kiro-cli the turn launches the app's launch copy
    from an empty directory (:mod:`kiro_crew.apps.agent_launch`); on KAS a name the
    user level declares resolves to the user-level spec whatever the checkout holds
    (``acp.harness.kas.resolve_projected_spec``). On both, the turn pins the
    session's skill scope and injected prompt to the registered file
    (:mod:`kiro_crew.skill_scope_pin`). Does filesystem I/O; call it off the event
    loop.
    """
    from kiro_crew.agent_spec_format import APP_AGENT_LAUNCH_PREFIX, NATIVE_SKILL_ALIAS_PREFIX

    app = _app_display_name(owner)
    # A skill-view name is never launched as itself: the spawn maps it to the host
    # agent its view was built from, even after the view file is pruned, so it can
    # never mean the app's own spec.
    # A launch-copy name is reserved the same way: it names a file Crew writes.
    if agent.startswith(NATIVE_SKILL_ALIAS_PREFIX) or agent.startswith(APP_AGENT_LAUNCH_PREFIX):
        return (
            f"{app} can't run: it has a setup problem its author needs to fix "
            f'(its agent "{agent}" uses a name Kiro Crew reserves). '
            f"Ask {app}'s author to rename that agent."
        )
    registration, others = _app_agent_registration(owner, agent)
    if registration == "unverifiable":
        return f"{app} can't run: {others[0]}"
    if registration == "ambiguous":
        from kiro_crew.apps import bridges  # bridges imports this module
        from kiro_crew.dashboard.side_readonly_spec import _home_relative

        folder = _home_relative(bridges._kiro_agents_dir())
        where = ", ".join(others) if others else f'the other agent named "{agent}"'
        return (
            f'{app} can\'t run: another agent in {folder} is also named "{agent}", '
            f"so {app}'s agent can't be told apart from it. Rename or remove {where} "
            f"in {folder}, then run the command again from the command palette."
        )
    if registration != "ok":
        return (
            f"{app} can't run: its agent \"{agent}\" isn't installed. Re-enable {app} "
            "in Apps \u203a Library, then run the command again from the command palette."
        )
    return None


@dataclass(frozen=True)
class AgentOwner:
    """The installed app whose manifest declares an agent, and whether it is switched on."""

    app: str
    label: str
    enabled: bool


def _owner_json(
    path: Path, *, admit_hardlinked: Callable[[str, bytes], bool] | None = None
) -> dict[str, Any] | None:
    """*path* parsed as a JSON object for the owner lookup, or None when refused.

    Every file the lookup reads -- an app's ``installed.json``, its ``app.json``
    and its agent specs -- sits in a tree the app can write, so each is screened
    before anything follows a link (:func:`_screened_spec_path`) and read through
    the hardened, audited agent-spec reader. A link into a protected location, an
    oversized file and a document that is not an object all read as None.

    *admit_hardlinked* is given only for a file under a shipped builtin's package
    root. An installer that hardlinks package files leaves those with a second
    link, so such a file is admitted when it is the app's ``app.json`` or a
    declared agent spec and its bytes match the installed RECORD digest
    (:func:`kiro_crew.skills_discovery._builtin_app_file_admission`). A
    hardlinked file anywhere else stays refused.
    """
    from kiro_crew.agent_discovery import _read_agent_spec

    screened = _screened_spec_path(path)
    if screened is None:
        return None
    extra: dict[str, Any] = {}
    if admit_hardlinked is not None:
        extra["admit_hardlinked"] = admit_hardlinked
    data = _read_agent_spec(screened, operation="app_agent_owner", source="unknown", **extra)
    return data if isinstance(data, dict) else None


def _app_agent_names(
    app_name: str, manifest: AppManifest, app_root: Path, *, shipped: bool = False
) -> set[str]:
    """Every name *app_name*'s own agents are selected by, for attributing a binding.

    Each agent's declared ``name`` (its file stem when it declares none), plus the
    ``<app>--<name>`` stem registration writes the spec under, so a binding that
    names either is recognised. Attribution only, never an authorization: a
    templated spec still names its agent here, unlike the command-agent check in
    :mod:`kiro_crew.apps.manifest`. A path escaping the app root, and a spec the
    screened read refuses (:func:`_owner_json`), contribute nothing. *shipped*
    marks a shipped builtin's package root: its hardlinked ``app.json`` and the
    specs that pass the path screen are admitted by their RECORD digest.
    """
    stems = _app_agent_stems(app_name, manifest, app_root, shipped=shipped)
    return {*stems, *stems.values()}


def _app_agent_stems(
    app_name: str, manifest: AppManifest, app_root: Path, *, shipped: bool = False
) -> dict[str, str]:
    """The ``<app>--<name>`` stem registration files each agent of *app_name* under, and that name.

    The one screened pass over the app's own agent entries; :func:`_app_agent_names` is its
    stems and its names together.
    """
    from kiro_crew.apps import bridges  # bridges imports this module
    from kiro_crew.apps.manifest import _app_path_refusal, screen_app_path

    stems: dict[str, str] = {}
    screened_root = screen_app_path(app_root) if manifest.agents else None
    accepted = [
        rel
        for rel in map(str, manifest.agents)
        if rel and not _app_path_refusal(rel, app_root, screened_root)
    ]
    admit = None
    if shipped:
        from kiro_crew.skills_discovery import _builtin_app_file_admission

        admit = _builtin_app_file_admission(app_root, [APP_MANIFEST_FILENAME, *accepted])
    for rel in accepted:
        data = _owner_json(app_root / rel, admit_hardlinked=admit)
        if data is None:
            continue
        name = data.get("name", Path(rel.replace("\\", "/")).stem)
        if isinstance(name, str) and name:
            stems[bridges._safe_link_name(bridges._namespace(app_name, name))] = name
    return stems


def owning_app_for_agent(
    agent: str, *, stop_after: frozenset[str] | None = None
) -> AgentOwner | None:
    """The first installed app, in name order, that declares *agent*, enabled or not.

    Read from each installed app's own manifest and agent files, never from the
    agents directory: disabling an app removes the specs it registered there, so
    that directory cannot say who owned a name absent from it. The manifest and the
    agent files come from where registration reads them: a shipped builtin's
    immutable package root, every other app's installed tree
    (``bridges._registration_source``). Apps are visited in name order and the
    first that declares the agent answers. Every read is screened
    (:func:`_owner_json`). Blocking file I/O; call it off the event loop. Never
    raises: an app that cannot be read is skipped.

    None when no app does. *stop_after* also ends the walk at the last entry of
    the apps folder named in it. A session start passes the names its sent servers
    are under (``mcp_start_wait``): it waits only for servers named by its owner,
    and an owner after that entry is not named there. The walk up to that entry is
    the one without *stop_after*, with the same reads in the same order, so an
    owner at or before it is the same answer, which can be an app *stop_after*
    does not name. An owner only after it answers None, so when *stop_after* is
    given, a None answer does not mean that no app declares *agent*. When
    *stop_after* names no entry, the folder is listed and no app is read.
    """
    if not agent:
        return None
    # No ``is_dir`` filter: it would follow an entry that is a link before the
    # screen sees it. Each entry is screened through its ``installed.json`` read
    # instead, which refuses a link to a protected location or an untrusted share
    # and reads nothing for an entry that is not an app directory.
    try:
        entries = sorted(apps_dir().iterdir())
    except OSError:
        return None
    from kiro_crew.build_reuse import reuse

    if stop_after is not None:
        # The walk ends at the last entry named in *stop_after*, its last occurrence
        # when a listing names an entry twice: an owner after it is not named there.
        while entries and entries[-1].name not in stop_after:
            entries.pop()
    for entry in entries:
        if _is_sidecar_entry(entry.name):
            continue
        try:
            # One session start asks this for each of its sub-agent targets.
            declared = reuse(
                ("app-agents", str(entry)),
                functools.partial(_declared_agents, entry),
                weight=lambda kept: len(str(entry))
                + (len(kept[0]) + sum(map(len, kept[2])) if kept else 0),
            )
            if declared is None:
                continue
            label, enabled, names = declared
            if agent not in names:
                continue
            return AgentOwner(entry.name, label, enabled)
        except Exception:  # noqa: BLE001 - one unreadable app must not hide the others
            logger.debug("agent owner lookup skipped app %s", entry.name, exc_info=True)
    return None


def _declared_agents(entry: Path) -> tuple[str, bool, frozenset[str]] | None:
    """*entry*'s label, whether it is enabled and the agent names it declares, or
    ``None`` when *entry* is not a readable app (:func:`owning_app_for_agent`).

    Only those three are returned, so a caller that keeps the answer keeps no
    manifest. Every read is screened (:func:`_owner_json`), from where registration
    reads it. An app that declares no agent answers no names, and its label and
    state are not read.
    """
    return _entry_agents(entry, _app_agent_names)


def _registration_targets(entry: Path) -> frozenset[str] | None:
    """The file stems registration writes *entry*'s own agents under, or ``None`` when
    *entry* is not a readable app. Read as :func:`_declared_agents` reads its names."""
    read = _entry_agents(entry, _app_agent_stems)
    return None if read is None else read[2]


def _entry_agents(
    entry: Path, collect: Callable[..., Any]
) -> tuple[str, bool, frozenset[str]] | None:
    """:func:`_declared_agents`' read of *entry*, its agents gathered by *collect*."""
    raw_meta = _owner_json(entry / INSTALLED_META_FILENAME)
    if raw_meta is None:
        return None
    shipped_root = shipped_builtin_app_root(entry.name)
    root = shipped_root or entry
    shipped = shipped_root is not None
    admit = None
    if shipped:
        from kiro_crew.skills_discovery import _builtin_app_file_admission

        admit = _builtin_app_file_admission(root, [APP_MANIFEST_FILENAME])
    raw_manifest = _owner_json(root / APP_MANIFEST_FILENAME, admit_hardlinked=admit)
    if raw_manifest is None:
        return None
    manifest = AppManifest.from_dict(raw_manifest)
    if not manifest.agents:
        return "", False, frozenset()
    names = frozenset(collect(entry.name, manifest, root, shipped=shipped))
    if not names:
        return "", False, names
    label = manifest.displayName.strip() or entry.name
    return label, bool(InstalledApp.from_dict(raw_meta).enabled), names


def missing_agent_reason(agent: str, *, member: str = "") -> str:
    """Why a session cannot start on *agent*, whose definition is gone, and the fix.

    *member* is the Crew Member the session belongs to, when there is one; the
    reason then names the member rather than the agent. An agent no app declares
    that is the configured ``agent.default_agent`` also gets the setting as the
    fix. Blocking file I/O through :func:`owning_app_for_agent` and a config load;
    call it off the event loop.
    """
    owner = owning_app_for_agent(agent)
    subject = f'Bot "{member}"' if member else f'The agent "{agent}"'
    target = "this Bot" if member else "it"
    if owner is None:
        if member:
            return (
                f'{subject} can\'t start: its agent template "{agent}" is missing. '
                "Pick another template on its Agent Template tab."
            )
        reason = f"{subject} can't start: its agent definition is missing."
        # A session that names no agent starts from agent.default_agent, so a
        # default with no spec refuses every one of them until the setting changes.
        from kiro_crew.dashboard.side_readonly_spec import missing_default_agent_explanation

        default = missing_default_agent_explanation(agent)
        if default is not None:
            reason += f" It is agent.default_agent, which setup does not write. {default[1]}"
        # A linked-worktree gateway is refused the shared agent home, so on a home
        # with no specs the definition was never written: say so, and what to do.
        try:
            from kiro_crew.agent import _worktree_declined_spec_hint

            reason += _worktree_declined_spec_hint()
        except Exception:  # noqa: BLE001 - the hint is a label, never a gate
            logger.debug("no worktree hint for a missing agent %r", agent, exc_info=True)
        return reason
    if not owner.enabled:
        return (
            f"{subject} comes from the {owner.label} app, which is disabled. "
            f"Enable {owner.label} in Apps \u203a Library to use {target}."
        )
    return (
        f"{subject} comes from the {owner.label} app, but its agent definition "
        f'"{agent}" is missing. Disable and re-enable {owner.label} in Apps \u203a Library '
        f"to register it again."
    )


def installed_app_names() -> list[str]:
    """The names :func:`list_apps` lists, in its order, for a caller that needs no row.

    Reads each app's record and nothing else: no manifest, no grant row and no orphan
    check, so one call costs one small file per app. A record that carries no name is
    left out: a caller derives what an app owns from its name. The agent-spec rebuild
    asks more than once and re-reads what it needs of each app itself.
    """
    return [meta.name for meta in _installed_records() if meta.name]


def _installed_records() -> Iterator[InstalledApp]:
    """The record of each app :func:`list_apps` lists, in its order, without the consent check."""
    for entry in _recorded_app_names(apps_dir()):
        try:
            meta = _read_installed(entry, check_consent=False)
        except InstalledRecordShapeError as exc:
            logger.warning("Skipping app %s in the listing: %s", entry, exc)
            continue
        if meta:
            yield meta


def settle_app_grants() -> None:
    """Take what each app was granted out of the app's own folder, before a session can run.

    An older build kept an app's approved set and its owner's disable in ``apps/<name>/``,
    which a sandboxed session can write. The first read of a set carries them all into the
    protected store and closes the carry-over for good, and a set that defers to the
    manifest is fixed when it is read (``manager_records._approved_grants``). This is that
    first read, for every app: a session that ran ahead of it could turn an app back on, or
    approve entries for it. Every agent-spec rebuild begins with it, and no session starts
    before one is done. One small file per app once settled. Never raises: a set that
    cannot be read approves nothing.
    """
    for name in _recorded_app_names(apps_dir()):
        try:
            _read_approved_grants(name)
        except Exception:  # noqa: BLE001 -- one app must not leave the others unsettled
            logger.warning("Could not settle an app's approved set", exc_info=True)


def list_apps(*, grant_rows: bool = True, manifests: bool = True) -> list[dict[str, Any]]:
    """Return metadata for all installed apps.

    ``grant_rows=False`` leaves out the per-family grant rows, for a caller that reads
    only ``name``, ``enabled`` and ``manifest`` (the hook reconcile tick). The listing's
    own record and manifest reads, the containment check and ``_approved_grants_row`` stay.

    ``manifests=False`` answers from the records alone, one small file per app: each row
    is the app's ``name`` and ``enabled`` and nothing else.
    """
    if not manifests:
        return [{"name": meta.name, "enabled": meta.enabled} for meta in _installed_records()]
    # Deferred: frame_sources stays off an MCP server's pre-list import budget.
    from kiro_crew.apps.agent_tool_grants import agent_tools_grant_row  # noqa: PLC0415
    from kiro_crew.apps.app_workflows import workflows_grant_row  # noqa: PLC0415
    from kiro_crew.apps.aws_cli_operations import aws_cli_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_recipes import browser_recipes_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_sdk import browser_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_sites import browser_sites_grant_row  # noqa: PLC0415
    from kiro_crew.apps.crew_api_grant import crew_api_grant_row  # noqa: PLC0415
    from kiro_crew.apps.frame_sources import frame_sources_grant_row  # noqa: PLC0415
    from kiro_crew.apps.github_cli_commands import github_cli_grant_row  # noqa: PLC0415
    from kiro_crew.apps.harness_requirements import (  # noqa: PLC0415
        harness_requirements_grant_row,
    )
    from kiro_crew.apps.host_data_grants import host_data_grant_row  # noqa: PLC0415
    from kiro_crew.apps.hosts_grant import hosts_grant_row  # noqa: PLC0415
    from kiro_crew.apps.kiro_operations import kiro_operations_grant_row  # noqa: PLC0415
    from kiro_crew.apps.members_grant import members_grant_row  # noqa: PLC0415
    from kiro_crew.apps.owner_actions_manifest import owner_actions_grant_row  # noqa: PLC0415
    from kiro_crew.apps.pods_grant import pods_grant_row  # noqa: PLC0415
    from kiro_crew.apps.pull_requests_grant import pull_requests_grant_row  # noqa: PLC0415
    from kiro_crew.apps.slack_grant import slack_grant_row  # noqa: PLC0415
    from kiro_crew.apps.unattended_grant import unattended_grant_row  # noqa: PLC0415
    from kiro_crew.apps.webhook_connections_grant import (  # noqa: PLC0415
        webhook_connections_grant_row,
    )

    root = apps_dir()
    names = _recorded_app_names(root)
    if not names:
        return []
    orphaned_set = detect_orphaned_builtins()
    adoption_markers = _adoption_rows_context()
    result: list[dict[str, Any]] = []
    from kiro_crew.gate_walk import one_walk  # noqa: PLC0415 - not a facade name

    with one_walk():
        for entry in (root / name for name in names):
            # The record's consent check and the row share one read of the manifest.
            read_manifest = _manifest_reader(entry.name)
            try:
                meta = _read_installed(entry.name, manifest=read_manifest)
            except InstalledRecordShapeError as exc:
                # One damaged record must not take the whole listing down; it is left
                # on disk untouched and named in the log.
                logger.warning("Skipping app %s in the listing: %s", entry.name, exc)
                continue
            if not meta:
                continue
            manifest = read_manifest()
            manifest_data: dict[str, Any] = {}
            if manifest is not None:
                try:
                    # A command may only name one of this app's own agents. Re-checked here,
                    # against the files, because a self-managed app's app.json never passes
                    # through install-time validation.
                    manifest_data = contain_command_agents(
                        manifest.to_dict(),
                        manifest.agents,
                        entry,
                        is_registered=functools.partial(_app_registered_agent, entry.name),
                    )
                    # For self-managed apps, the app may update its own
                    # app.json without going through update_app().  Reflect
                    # the manifest version in the RETURNED metadata only, so
                    # the dashboard shows the real version. Deliberately no
                    # write-back here: list_apps() must stay read-only —
                    # callers run it concurrently from worker threads, and a
                    # persisted read-modify-write of installed.json from a
                    # listing would race real mutators (install/enable/
                    # register) and silently overwrite their fields. get_app
                    # is read-only for the same reason; the record's version is
                    # rewritten by update_app / register_external_app.
                    if (
                        meta.lifecycle == "app"
                        and manifest.version
                        and manifest.version != meta.version
                    ):
                        meta.version = manifest.version
                except Exception:
                    pass
            app_info: dict[str, Any] = {
                **meta.to_row_dict(),
                **_approved_grants_row(entry.name),
            }
            if grant_rows:
                app_info.update(
                    {
                        **link_preview_grant_row(entry.name, manifest_data),
                        **message_action_grant_row(entry.name, manifest_data),
                        **link_open_grant_row(entry.name, manifest_data),
                        **composer_action_grant_row(entry.name, manifest_data),
                        **selection_action_grant_row(entry.name, manifest_data),
                        **worker_auto_approve_grant_row(entry.name, manifest_data),
                        **user_session_reach_grant_row(entry.name, manifest_data),
                        **desktop_capabilities_grant_row(entry.name, manifest_data),
                        **frame_sources_grant_row(entry.name, manifest_data),
                        **browser_sites_grant_row(entry.name, manifest_data),
                        **kiro_operations_grant_row(entry.name, manifest_data),
                        **members_grant_row(entry.name, manifest_data),
                        **unattended_grant_row(entry.name, manifest_data),
                        **slack_grant_row(entry.name, manifest_data),
                        **pods_grant_row(entry.name, manifest_data),
                        **pull_requests_grant_row(entry.name, manifest_data),
                        **hosts_grant_row(entry.name, manifest_data),
                        **webhook_connections_grant_row(entry.name, manifest_data),
                        **agent_tools_grant_row(entry.name, manifest_data),
                        **github_cli_grant_row(entry.name, manifest_data),
                        **crew_api_grant_row(entry.name, manifest_data),
                        **aws_cli_grant_row(entry.name, manifest_data),
                        **workflows_grant_row(entry.name, manifest_data),
                        **owner_actions_grant_row(entry.name, manifest_data),
                        **host_data_grant_row(entry.name, manifest_data),
                        **harness_requirements_grant_row(entry.name, manifest_data),
                        **browser_grant_row(entry.name, manifest_data),
                        **browser_recipes_grant_row(entry.name, manifest_data),
                    }
                )
            app_info["manifest"] = manifest_data
            # Include migratedTo if non-empty
            if meta.migratedTo:
                app_info["migratedTo"] = meta.migratedTo
            # Mark orphaned builtins
            if entry.name in orphaned_set:
                app_info["orphaned"] = True
            if adoption_markers is not None:
                _add_adoption_row(app_info, entry.name, meta, manifest_data, adoption_markers)
            _add_shadowed_builtin_row(app_info, entry.name, meta)
            result.append(app_info)
    return result


def get_app(name: str, *, grant_rows: bool = True) -> dict[str, Any] | None:
    """Return full metadata for a single installed app, or None.

    ``grant_rows=False`` leaves out the per-family grant rows and their reads, as in
    :func:`list_apps`: a trust check, which can run on the event loop, reads the record
    alone.
    """
    # Deferred: frame_sources stays off an MCP server's pre-list import budget.
    from kiro_crew.apps.agent_tool_grants import agent_tools_grant_row  # noqa: PLC0415
    from kiro_crew.apps.app_workflows import workflows_grant_row  # noqa: PLC0415
    from kiro_crew.apps.aws_cli_operations import aws_cli_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_recipes import browser_recipes_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_sdk import browser_grant_row  # noqa: PLC0415
    from kiro_crew.apps.browser_sites import browser_sites_grant_row  # noqa: PLC0415
    from kiro_crew.apps.crew_api_grant import crew_api_grant_row  # noqa: PLC0415
    from kiro_crew.apps.frame_sources import frame_sources_grant_row  # noqa: PLC0415
    from kiro_crew.apps.github_cli_commands import github_cli_grant_row  # noqa: PLC0415
    from kiro_crew.apps.harness_requirements import (  # noqa: PLC0415
        harness_requirements_grant_row,
    )
    from kiro_crew.apps.host_data_grants import host_data_grant_row  # noqa: PLC0415
    from kiro_crew.apps.hosts_grant import hosts_grant_row  # noqa: PLC0415
    from kiro_crew.apps.kiro_operations import kiro_operations_grant_row  # noqa: PLC0415
    from kiro_crew.apps.members_grant import members_grant_row  # noqa: PLC0415
    from kiro_crew.apps.owner_actions_manifest import owner_actions_grant_row  # noqa: PLC0415
    from kiro_crew.apps.pods_grant import pods_grant_row  # noqa: PLC0415
    from kiro_crew.apps.pull_requests_grant import pull_requests_grant_row  # noqa: PLC0415
    from kiro_crew.apps.slack_grant import slack_grant_row  # noqa: PLC0415
    from kiro_crew.apps.unattended_grant import unattended_grant_row  # noqa: PLC0415
    from kiro_crew.apps.webhook_connections_grant import (  # noqa: PLC0415
        webhook_connections_grant_row,
    )

    # The record's consent check and the row share one read of the manifest.
    read_manifest = _manifest_reader(name)
    meta = _read_installed(name, manifest=read_manifest)
    if not meta:
        return None
    manifest = read_manifest()
    manifest_data: dict[str, Any] = {}
    if manifest is not None:
        try:
            manifest_data = manifest.to_dict()
            # Reflect a self-managed app's own manifest version in the RETURNED
            # row only, as list_apps does. The record here was read before the
            # manifest, so writing it back would overwrite whatever a
            # registration landing between the two reads stored -- an approval,
            # a disable-for-consent -- with the stale snapshot.
            if meta.lifecycle == "app" and manifest.version and manifest.version != meta.version:
                meta.version = manifest.version
        except Exception:
            pass
    row = {**meta.to_row_dict(), **_approved_grants_row(name)}
    if grant_rows:
        row.update(
            {
                **link_preview_grant_row(name, manifest_data),
                **message_action_grant_row(name, manifest_data),
                **link_open_grant_row(name, manifest_data),
                **composer_action_grant_row(name, manifest_data),
                **selection_action_grant_row(name, manifest_data),
                **worker_auto_approve_grant_row(name, manifest_data),
                **user_session_reach_grant_row(name, manifest_data),
                **desktop_capabilities_grant_row(name, manifest_data),
                **frame_sources_grant_row(name, manifest_data),
                **browser_sites_grant_row(name, manifest_data),
                **kiro_operations_grant_row(name, manifest_data),
                **members_grant_row(name, manifest_data),
                **unattended_grant_row(name, manifest_data),
                **slack_grant_row(name, manifest_data),
                **pods_grant_row(name, manifest_data),
                **pull_requests_grant_row(name, manifest_data),
                **hosts_grant_row(name, manifest_data),
                **webhook_connections_grant_row(name, manifest_data),
                **agent_tools_grant_row(name, manifest_data),
                **github_cli_grant_row(name, manifest_data),
                **crew_api_grant_row(name, manifest_data),
                **aws_cli_grant_row(name, manifest_data),
                **workflows_grant_row(name, manifest_data),
                **owner_actions_grant_row(name, manifest_data),
                **host_data_grant_row(name, manifest_data),
                **harness_requirements_grant_row(name, manifest_data),
                **browser_grant_row(name, manifest_data),
                **browser_recipes_grant_row(name, manifest_data),
            }
        )
    row["manifest"] = manifest_data
    adoption_markers = _adoption_rows_context()
    if adoption_markers is not None:
        _add_adoption_row(row, name, meta, manifest_data, adoption_markers)
    _add_shadowed_builtin_row(row, name, meta)
    return row


def _add_shadowed_builtin_row(app_info: dict[str, Any], name: str, meta: InstalledApp) -> None:
    """Set ``app_info["shadowedBuiltin"]`` when a still-running built-in shares the name."""
    from kiro_crew.apps.builtin_shadow import shadowed_builtin_notice

    notice = shadowed_builtin_notice(name, meta)
    if notice:
        app_info["shadowedBuiltin"] = notice


def _adoption_rows_context() -> dict[str, Any] | None:
    """``builtin_adoption.adoption_rows_context``; None (no field) when it cannot answer."""
    try:
        from kiro_crew.apps.builtin_adoption import adoption_rows_context

        context = adoption_rows_context()
        return None if context is None else dict(context)
    except Exception:  # noqa: BLE001 - the field is display state
        logger.debug("adoption state unavailable for the app listing", exc_info=True)
        return None


def _add_adoption_row(
    app_info: dict[str, Any],
    name: str,
    meta: InstalledApp,
    manifest_data: dict[str, Any],
    markers: dict[str, Any],
) -> None:
    """Set ``app_info["adoption"]`` for a pinned or adopted former built-in."""
    try:
        from kiro_crew.apps.builtin_adoption import adoption_row

        min_version = manifest_data.get("minKiroCrewVersion", "")
        row = adoption_row(
            name,
            meta,
            min_kirocrew_version=min_version if isinstance(min_version, str) else "",
            markers=markers,
        )
    except Exception:  # noqa: BLE001 - the field is display state
        logger.debug("an adoption row is unavailable", exc_info=True)
        return
    if row is not None:
        app_info["adoption"] = row


def _absence_is_genuine(meta_path: Path) -> bool:
    """Whether nothing at *meta_path* really means nothing is there.

    The nearest ancestor that exists has to be a DIRECTORY. If something else
    occupies part of the path, the file cannot exist for a reason that is NOT
    absence, and that must not read as "the app was uninstalled".

    Separated from the exception class deliberately: POSIX reports this as
    ``NotADirectoryError`` while Windows raises ``FileNotFoundError``, so the class
    identifies the platform rather than the condition.

    ``is_link_or_junction`` is checked for the same reason, one predicate over:
    ``is_symlink`` is False for a Windows directory junction, so a DANGLING junction
    would present as ``is_dir=False, exists=False, is_symlink=False`` and this walk
    would step over the thing occupying the path. Something IS at that component, so
    the answer is unknown, not absence.

    Walks upward because the non-directory component need not be the immediate
    parent. Terminates: the filesystem root exists and is a directory. An ancestor
    that cannot be inspected at all is treated as not-genuine, which is the same
    fail-to-unknown direction as the rest of this function.
    """
    for ancestor in meta_path.parents:
        try:
            if ancestor.is_dir():
                return True
            if ancestor.exists() or ancestor.is_symlink() or is_link_or_junction(ancestor):
                return False
        except OSError:
            return False
    return True


def _record_absent(meta_path: Path) -> bool:
    """Whether nothing is at *meta_path* and nothing else stands where it would be.

    For a fresh registration, which clears what an earlier install left before it
    writes: only a missing-file answer from a no-follow ``lstat`` counts, with an
    unobstructed parent chain (:func:`_absence_is_genuine`). A link, a dangling junction,
    a permission or I/O error, or anything else there is not absence.
    """
    import os

    if is_link_or_junction(meta_path):
        return False
    try:
        os.lstat(meta_path)
    except FileNotFoundError:
        return _absence_is_genuine(meta_path)
    except OSError:
        return False
    return False


def app_enabled_state(name: str) -> bool | None:
    """Tri-state enablement: True, False, or None when the metadata cannot be READ.

    :func:`is_app_enabled` collapses "not installed" and "unreadable" into a single
    False, because :func:`_read_installed` returns None for both. That is the right
    answer for a caller deciding whether to ACT on an app, and the wrong one for a caller
    deciding whether to DELETE its files: a transient read fault (EMFILE, EIO, a Windows
    AV lock) would be indistinguishable from a deliberate disable, and the deletion is
    unrecoverable. This keeps the two apart.

    A missing metadata file is a definite False — the app is not installed — not a
    failure to read one, and NOTHING ELSE is. Leading with ``Path.is_file()`` broke
    that: it answers a silent False for five path shapes that are not absence, all
    verified against this interpreter — a dangling symlink, a directory in the file's
    place, a fifo in its place, a symlink loop (ELOOP), and a non-directory parent
    component (ENOTDIR). Only a genuine ``stat`` fault such as EACCES was reported
    correctly, because ``is_file`` re-raises that and the handler below turns it into
    None.

    Absence is decided from the path's SHAPE, never from the exception class, because
    one condition does not produce one class across platforms: a non-directory parent
    component raises ``NotADirectoryError`` (ENOTDIR) on POSIX but
    ``FileNotFoundError`` on Windows, which maps ERROR_PATH_NOT_FOUND to ENOENT — the
    same class a genuinely missing file raises. Keying "definitely not installed" on
    ``FileNotFoundError`` therefore told the truth on Linux and not on Windows, where
    a wrong-shape parent still read as a deliberate uninstall. See
    :func:`_absence_is_genuine`; ``_spawn_exec_shim`` records the same lesson for
    ``chdir`` ("the errno is not the thing to key on").

    The cost of the wrong answer is asymmetric, which is why the callers that already
    respect the tri-state are the ones that make this worth fixing. ``apps.backend``
    reads it before DELETING materialized resources -- ``_drop_disabled_app_resources``
    on a False, ``_undo_promotion_of_disabled_app`` likewise -- and its own comments
    say a None "must not be collapsed into disabled" and is retried instead. That
    contract was already written correctly; it was this function that did not honour
    it, so a dangling symlink or a directory in the metadata's place deleted an app's
    agent files.

    ``apps.hook_reconcile`` consumes it too, and only because this fix put it there.
    Its unattended 15s teardown decides "gone" from ``get_app`` -> ``_read_installed``,
    which has the same ``Path.is_file()`` collapse and additionally folds a corrupt
    JSON body into None -- so before this change every one of those shapes unloaded a
    healthy app's routes and modules on the next tick. That reader has 24 callers and
    ``get_app``/``list_apps`` 63, so it is not made tri-state here; the reconciler
    confirms absence through THIS function instead and defers on unknown.

    A record that is itself a link is screened as :func:`_owner_json` screens it before
    anything follows it, and a refused link reads as None. A regular record is read
    unscreened, so the gate's fence over the whole apps folder (one entry there that
    cannot be stat'd) cannot make every installed app unknown.
    """
    from kiro_crew.apps import app_file_reads  # noqa: PLC0415 - not a facade name

    meta_path = app_dir(name) / INSTALLED_META_FILENAME
    try:
        record = meta_path
        if meta_path.is_symlink() or is_link_or_junction(meta_path):
            screened = _screened_spec_path(meta_path, canonical_gate=True)
            if screened is None:
                logger.warning(
                    "Metadata path %s is refused by the sensitive-path screen", meta_path
                )
                return None
            record = screened
        try:
            st = record.stat()
        except FileNotFoundError:
            # A dangling link is a path that EXISTS and whose target cannot be
            # seen, which is not the same as nothing being there. Both predicates
            # are asked because is_symlink is False for a Windows junction, and
            # _absence_is_genuine below walks the PARENTS -- never meta_path itself.
            if meta_path.is_symlink() or is_link_or_junction(meta_path):
                logger.warning("Metadata path %s is a dangling link or junction", meta_path)
                return None
            # This class is reached for TWO different conditions depending on the
            # platform, so it cannot decide the verdict on its own.
            if not _absence_is_genuine(meta_path):
                logger.warning(
                    "Metadata path %s cannot exist: a component of it is not a " "directory",
                    meta_path,
                )
                return None
            return False
        if not stat.S_ISREG(st.st_mode):
            logger.warning("Metadata path %s is not a regular file", meta_path)
            return None
        data = app_file_reads.record_json(record)
        # The owner's disable, kept outside the app's tree, outranks this file.
        return bool(InstalledApp.from_dict(data).enabled) and not owner_disabled(name)
    # No `json.JSONDecodeError` member: it subclasses ValueError, so pairing the two is
    # redundant and the repo ratchets against it.
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("Could not determine enabled state from %s: %s", meta_path, exc)
        return None


def is_app_enabled(name: str) -> bool:
    """Read-only enablement check: True only for an installed, enabled app.

    Unlike ``get_app`` this never writes (no version-sync side effect), so it
    is safe to call from worker threads (e.g. ``asyncio.to_thread``) without
    racing loop-side writers of ``installed.json``.
    """
    meta = _read_installed(name)
    return bool(meta and meta.enabled)


@holds_app_record_locks
def set_app_source(name: str, source: str) -> bool:
    """Update the ``source`` field of an installed app's metadata.

    Returns True if the update succeeded, False if the app is not installed.
    Used by the registry module to mark apps as registry-installed after
    the temp clone directory is cleaned up.
    """
    hold_app_record_lock(name)
    meta = _read_installed(name)
    if not meta:
        return False
    meta.source = source
    _write_installed(name, meta)
    return True


@holds_app_record_locks
def set_app_provenance(
    name: str,
    *,
    source: str,
    url: str,
    registry: str = "",
    commit: str = "",
    signer: str = "",
) -> bool:
    """Record the full install provenance of a registry-installed app.

    Superset of :func:`set_app_source`: alongside the bare ``registry:<name>``
    marker it persists WHICH source the app actually came from (*url* plus the
    originating external *registry* id, empty for the bundled catalog), the
    *commit* resolved in that source clone, and the verified *signer* if the
    admission layer verified one.  An install or update writes all of these with
    its record instead (``registry_source_repository``, ``register_external_app``);
    this changes them on a record that is already there.  Updates resolve from these fields instead of
    re-looking-up the bare name, so a same-named entry published by a different
    registry source cannot capture an installed app's updates.

    Uses ``dataclasses.replace`` so every other persisted field (``enabled``,
    ``dev``, ``origin``, ...) carries forward untouched.

    Returns True if the update succeeded, False if the app is not installed.
    """
    hold_app_record_lock(name)
    meta = _read_installed(name)
    if not meta:
        return False
    _write_installed(
        name,
        replace(
            meta,
            source=source,
            sourceUrl=url,
            sourceRegistry=registry,
            sourceCommit=commit,
            sourceSigner=signer,
        ),
    )
    return True

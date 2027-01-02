"""Registering and deregistering an app's resources as a whole.

``register_app`` / ``deregister_app`` and their :class:`RegistrationResult`, refreshing
just an app's agents, pruning resources a manifest upgrade dropped, the per-app
boot reconcile the gateway runs for each admitted enabled app, and dropping the session resume pointers an app's
conversations held (``discard_app_session_pointers``).

Part of the ``kiro_crew.apps.bridges`` family: callers and tests reach every name here
as ``kiro_crew.apps.bridges.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from kiro_crew.apps.bridges_agent_copies import _copy_agents, discard_agent_copies
from kiro_crew.apps.bridges_agents import (
    _deregister_agents,
    _owned_agents_dir,
    _register_agents,
)
from kiro_crew.apps.bridges_crons import _deregister_crons, _register_crons
from kiro_crew.apps.bridges_mcp import (
    _deregister_mcp_servers,
    _register_mcp_servers,
    _scrub_legacy_shared_mcp,
)
from kiro_crew.apps.bridges_mcp_config import _change_mcp_json, _sync_app_tool_refs
from kiro_crew.apps.bridges_skills import _deregister_skills, _register_skills
from kiro_crew.apps.bridges_sources import (
    _agents_dir_names,
    _app_resource_root,
    _kiro_agents_dir,
    _namespace,
    _registers_itself,
    _registration_denied,
    _registration_source,
    _safe_link_name,
)
from kiro_crew.apps.execution import UnreadDenial
from kiro_crew.apps.manager import (
    app_dir,
    app_enabled_state,
    builtin_owns_installed,
    get_app,
    get_app_manifest,
)
from kiro_crew.apps.manifest import (
    AppManifest,
    Containment,
    contained_in_screened_root,
    screen_app_path,
)
from kiro_crew.config.loader import config_dir
from kiro_crew.gateway_lock import GatewayLock, GatewayLockError, LockFileError
from kiro_crew.history import ConversationLog
from kiro_crew.session_map import SUPPRESS_REPLAY_FLAG, SessionMap
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger("kiro_crew.apps.bridges")


# ---------------------------------------------------------------------------
# Top-level register / deregister
# ---------------------------------------------------------------------------


@dataclass
class RegistrationResult:
    """Summary of what was registered/deregistered for an app."""

    agents: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    crons: list[str] = field(default_factory=list)
    mcp_servers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: One line per declared agent or skill that registration left out and handed back,
    #: naming the entry and the reason. Not part of ``to_dict``: a route answers these
    #: as ``warnings``.
    left_out: list[str] = field(default_factory=list)
    #: How many MCP servers deregistration took out of the agent spec. Not in ``to_dict``.
    mcp_removed: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "agents": self.agents,
            "skills": self.skills,
            "crons": self.crons,
            "mcp_servers": self.mcp_servers,
            "errors": self.errors,
        }


def _prune_stale_app_resources(
    app_name: str, manifest: AppManifest, app_root: Path, *, copy_edits: bool = False
) -> None:
    """Remove app-owned agents/MCP servers a manifest UPGRADE dropped.

    ``register_app`` OVERWRITES the resources the CURRENT manifest declares, but
    it never deletes ones a new app version removed — so a dropped agent or MCP
    server would stay registered on disk and callable after an upgrade. Prune
    exactly the app-namespaced resources whose names are absent from the current
    manifest, leaving still-declared ones in place (a SELECTIVE prune, not a
    deregister-then-readd that would transiently break a live app). Idempotent: a
    fresh install has nothing to prune.

    ``copy_edits`` copies each agent spec before it goes, as in ``_deregister_agents``.
    """
    _prune_dropped_agents(app_name, manifest, app_root, copy_edits=copy_edits)
    _prune_dropped_mcp_servers(app_name, manifest)


def _prune_dropped_agents(
    app_name: str, manifest: AppManifest, app_root: Path, *, copy_edits: bool = False
) -> None:
    """The agents half of :func:`_prune_stale_app_resources`."""
    # Agents: the current link names the manifest still declares (same derivation
    # as _register_agents: the JSON's `name`, falling back to the file stem).
    current_links: set[str] = set()
    current_agent_names: set[str] = set()
    screened_root = screen_app_path(app_root) if manifest.agents else Containment.UNCHECKED
    for agent_path_str in manifest.agents or []:
        agent_path = app_root / agent_path_str
        try:
            contained = contained_in_screened_root(agent_path, screened_root)
            if contained is Containment.UNCHECKED:
                # An unverified path is not a removed agent: abort like an unreadable one.
                raise OSError("containment could not be verified")
            if contained is not Containment.INSIDE:
                # Outside the root or refused by the path screen: registration
                # never links it, so it carries no current name either.
                continue
            data = loads_user_json(agent_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            # A declared agent we CANNOT read is not the same as a removed one. If
            # we skipped it, its name would be absent from `current_links` and the
            # prune below would delete its last-good materialized config — over a
            # transient IO error. Abort the AGENT prune entirely (the caller then
            # re-registers current agents idempotently); the MCP prune below still
            # runs off the manifest, which we CAN read.
            logger.warning(
                "Skipping agent prune for %s: declared agent %s is unreadable (%s)",
                app_name,
                agent_path_str,
                exc,
            )
            current_links = None  # type: ignore[assignment]  # sentinel: do not prune agents
            break
        if not isinstance(data, dict):
            # Valid JSON that is not an object (a list, a scalar, null) parses
            # fine, but it carries no readable `name` — the same cannot-read !=
            # removed situation as above. Abort the agent prune so this agent
            # does not fall out of `current_links` and lose its last-good
            # materialized config.
            logger.warning(
                "Skipping agent prune for %s: declared agent %s is not a JSON object",
                app_name,
                agent_path_str,
            )
            current_links = None  # type: ignore[assignment]  # sentinel: do not prune agents
            break
        agent_name = data.get("name", agent_path.stem)
        current_links.add(_safe_link_name(_namespace(app_name, agent_name)) + ".json")
        current_agent_names.add(str(agent_name))
    agents_dir = _kiro_agents_dir()
    if current_links is not None and agents_dir.is_dir():
        # A dropped agent's launch copy (apps.agent_launch) carries its grants, and
        # kiro-cli would keep loading it as a mode, so it goes with the spec.
        from kiro_crew.apps.agent_launch import (
            app_agent_launch_copy_predicate,
            remove_app_agent_launches,
        )

        prefix = _safe_link_name(app_name + "/")
        is_launch_copy = app_agent_launch_copy_predicate(app_name, keep_agents=current_agent_names)

        def has_candidates() -> bool:
            return any(
                (
                    entry.name.startswith(prefix)
                    and entry.name.endswith(".json")
                    and entry.name not in current_links
                )
                or is_launch_copy(entry)
                for entry in agents_dir.iterdir()
            )

        try:
            with _owned_agents_dir(agents_dir, has_candidates) as owned:
                if owned:
                    stale_specs = [
                        entry
                        for entry in agents_dir.iterdir()
                        if entry.name.startswith(prefix)
                        and entry.name.endswith(".json")
                        and entry.name not in current_links
                    ]
                    if copy_edits:
                        _copy_agents(app_name, stale_specs)
                    for entry in stale_specs:
                        try:
                            entry.unlink()
                            logger.info(
                                "Pruned stale app agent %s (absent from manifest)",
                                entry.name,
                            )
                        except OSError:
                            pass
                    remove_app_agent_launches(app_name, keep_agents=current_agent_names)
        except OSError as exc:
            logger.warning("Could not prune stale agents for %s: %s", app_name, exc)


def _prune_dropped_mcp_servers(app_name: str, manifest: AppManifest) -> None:
    """The MCP half of :func:`_prune_stale_app_resources`: keep what the manifest declares."""
    current_servers = {f"{app_name}:{srv}" for srv in (manifest.mcpServers or {})}
    stale: list[str] = []

    def _drop_stale(data: dict[str, Any]) -> bool:
        servers = data.get("mcpServers", {})
        if not isinstance(servers, dict):
            return False
        stale[:] = [k for k in servers if k.startswith(f"{app_name}:") and k not in current_servers]
        for k in stale:
            del servers[k]
        if stale:
            _sync_app_tool_refs(data, app_name)
        return bool(stale)

    if _change_mcp_json(_drop_stale, removal=True) and stale:
        logger.info("Pruned %d stale app MCP server(s) for %s", len(stale), app_name)


def register_app(
    app_name: str,
    prior_agent_configs: Mapping[str, dict[str, Any]] | None = None,
    *,
    vetted: bool = False,
) -> RegistrationResult:
    """Register all executable resources for an admitted installed app.

    Third-party resources come from the installed app snapshot. Shipped builtin
    resources come from the immutable manifest root that proves their provenance.

    ``prior_agent_configs`` is the app's agent configs as they were before the caller
    deregistered it (``snapshot_app_agent_configs``), so the user's edits in them are
    carried into the fresh copies (see ``_register_agents``).

    ``vetted`` is for a caller that has just asked whether the app may run
    (``apps.verdict.app_refusal``, the execution decision included), so it is not asked,
    and audited, a second time.

    Apps with ``resources="app"`` manage their own resource registration
    (agents, skills, MCP servers via SDK). Bridge registration is skipped
    entirely to avoid creating duplicates that confuse kiro-cli.
    """
    result = RegistrationResult()
    if not get_app_manifest(app_name):
        result.errors.append(f"app {app_name!r} not found or has invalid manifest")
        return result

    # Self-managed apps handle their own registration — skip all bridge work.
    if _registers_itself(app_name):
        logger.debug(
            "Skipping bridge registration for %s (resources=app)",
            app_name,
        )
        return result

    manifest, app_root = _registration_source(app_name)
    if manifest is None:
        result.errors.append(f"app {app_name!r} has no authoritative resource manifest")
        return result

    denied = (
        None
        if vetted
        else _registration_denied(app_name, action="resource_register", app_root=app_root)
    )
    if denied:
        # Re-registration can happen after an operator tightens policy. Scrub
        # derivative links/config from a prior admitted run as well as skipping
        # every new side effect. Running cron jobs are removed by the scheduler
        # reconciliation boundary, which owns the CronService instance.
        cleanup = deregister_app(app_name, denied=denied)
        result.errors.extend(cleanup.errors)
        result.errors.append(f"registration blocked by execution policy: {denied}")
        return result

    # NOTE: pruning of resources a manifest UPGRADE removed is NOT done here.
    # Every path either deregisters first, so nothing stale survives for it to
    # prune — a prune here (a directory walk over every agent file + lock
    # acquisition, scaling with agent count) would run redundantly on each of
    # those calls — or re-registers over kept agent specs and prunes itself, off
    # the loop: the boot reconcile (reconcile_enabled_app_resources) and an
    # update (routes_lifecycle._prune_dropped_resources).

    # MCP servers BEFORE agents: _register_agents copies the app's own registered
    # server specs into each agent config, so registering them afterwards leaves
    # every agent holding the previous spec (or none on a first install) until
    # something else happens to rewrite it. The ordering is the whole fix — both
    # steps individually looked correct.
    declined: list[str] = []
    try:
        result.mcp_servers = _register_mcp_servers(app_name, manifest, declined=declined)
    except Exception as exc:
        result.errors.append(f"MCP server registration failed: {exc}")

    # Asked once for the agents and the skills, right before both are read.
    declares_files = manifest.agents or manifest.skills
    screened_root = screen_app_path(app_root) if declares_files else None

    retry_agents: list[str] = []
    try:
        result.agents = _register_agents(
            app_name,
            manifest,
            app_root,
            io_failures=retry_agents,
            prior_configs=prior_agent_configs,
            left_out=result.left_out,
            screened_root=screened_root,
            declined=declined,
        )
    except Exception as exc:
        result.errors.append(f"agent registration failed: {exc}")
    if declined:
        # Beside the entries the manifest got wrong: enable and update show these.
        result.left_out.append(
            f"the tools and agents of {app_name!r} were not added: another Kiro Crew data home "
            "owns the agents folder of this account, so chats here do not have them"
        )
    if retry_agents:
        result.errors.append(
            "agent(s) could not be read, written or checked yet, retry registration: "
            + ", ".join(retry_agents)
        )

    declared = len(manifest.agents or [])
    if declared and not result.agents and not declined:
        result.errors.append(
            f"registered 0 of {declared} declared agent(s) for {app_name!r} "
            "-- agent source missing or unreadable"
        )

    unchecked_skills: list[str] = []
    try:
        result.skills = _register_skills(
            app_name,
            manifest,
            app_root,
            unchecked_skills,
            result.left_out,
            screened_root=screened_root,
        )
    except Exception as exc:
        result.errors.append(f"skill registration failed: {exc}")
    if unchecked_skills:
        result.errors.append(
            "skill path(s) could not be checked yet, retry registration: "
            + ", ".join(unchecked_skills)
        )

    try:
        result.crons = _register_crons(app_name, manifest)
    except Exception as exc:
        result.errors.append(f"cron registration failed: {exc}")

    # The start registers every app again: one line each, on top of the lines of what it
    # really wrote, is work for the log's thread and nothing to read.
    logger.log(
        logging.DEBUG if vetted else logging.INFO,
        "Registered app %s: %d agents, %d skills, %d crons, %d mcp, %d errors",
        app_name,
        len(result.agents),
        len(result.skills),
        len(result.crons),
        len(result.mcp_servers),
        len(result.errors),
    )
    return result


def refresh_app_agents(app_name: str, io_failures: list[str] | None = None) -> list[str]:
    """Re-materialize just this app's agent configs.

    Called when something the agent config is derived from changes (the app's MCP reach
    policy, or a health scrub removing a server the agents copied) so the change takes
    effect without a gateway restart. Cheap and idempotent — it rewrites the same files
    registration would.

    ``io_failures``, when supplied, collects the agents skipped for an OS-level read or
    write error, so a caller that RETRIES can tell a transient failure from the several
    permanent reasons this returns an empty list — a self-managed app, a denied one, or a
    manifest declaring no agents are all "nothing for us to do", not failures.
    """
    manifest = get_app_manifest(app_name)
    if not manifest or not manifest.agents:
        return []
    info = get_app(app_name)
    if info and info.get("resources") == "app":
        return []
    app_root = _app_resource_root(app_name)
    # Admission gate — mirror register_app. A re-materialization MUST honor the
    # same execution decision, or a revoked app's agents (and the MCP servers
    # merged into them) would be rewritten and become dispatchable again. On
    # denial, scrub any stale materialized agents and register nothing.
    denied = _registration_denied(app_name, action="resource_register", app_root=app_root)
    if denied:
        _remove_denied_agents(app_name, denied)
        return []
    return _register_agents(app_name, manifest, app_root, io_failures=io_failures)


def refresh_app_agents_if_enabled(app_name: str) -> None:
    """Re-materialize *app_name*'s agent configs if it is enabled. Blocking.

    For a host-wide input those configs derive from that changed at runtime: the
    computer-use enable decides whether ``kirocrew-computer`` is copied in
    (``_materialize_managed_refs``). The caller holds the app's
    ``app_lifecycle_lock``, which serializes this with the gateway's own update,
    disable and uninstall. A CLI disable runs in another process, so enablement is
    re-read after the rewrite too, as ``backend_runtime.registration`` does: a
    disable that landed meanwhile gets the agents removed again. An unreadable state
    writes nothing before the rewrite and deletes nothing after it.
    """
    if app_enabled_state(app_name) is not True:
        return
    refresh_app_agents(app_name)
    if app_enabled_state(app_name) is False:
        _deregister_agents(app_name)


def _has_unregistered_agent_files(app_name: str, registered: list[str]) -> bool:
    """Whether the agents directory holds a spec or a launch copy of the app beyond those
    of the *registered* agents, or cannot be listed. A launch copy always counts: its name
    does not say which agent it is of."""
    from kiro_crew.apps.agent_launch import app_launch_prefix

    ours = {f"{_safe_link_name(agent)}.json" for agent in registered}
    prefixes = (_safe_link_name(app_name + "/"), app_launch_prefix(app_name))
    try:
        names = _agents_dir_names()
    except OSError:
        return True
    return any(n.startswith(prefixes) and n.endswith(".json") and n not in ours for n in names)


def reconcile_enabled_app_resources(app_name: str) -> RegistrationResult:
    """Re-register *app_name*'s resources at gateway boot. Blocking.

    The boot reconcile in ``backend_runtime.startup.vet_enabled_apps``
    calls this once per ENABLED app, after that app has passed its governance,
    admission and execution vet; this function lists no apps, and its only check
    is the execution one inside :func:`register_app`. Registering ONLY in the
    enable path would leave an app that gains agents/skills in a later version
    unregistered for a user who has already enabled it — silently, because a
    missing resource only logs a warning. Reconciling at boot makes the on-disk
    state a function of the current manifests rather than of install history.

    Idempotent: agent configs are rewritten from their template, skills/crons/MCP
    registration already overwrite in place.  Apps with ``resources="app"`` are
    skipped by :func:`register_app` itself. Errors are returned in the result for
    the caller to log.
    """
    # Resources a manifest UPGRADE removed are pruned ONLY here, on the off-loop boot
    # reconcile: register_app does not prune (it is also called on the event loop, where
    # the directory walk + lock would stall chat/heartbeat), and this is the one path that
    # re-registers without a preceding deregister_app(), so a dropped agent or MCP server
    # would otherwise stay registered and callable.
    manifest, app_root = _registration_source(app_name)

    def _prune(prune: Callable[[], None]) -> None:
        try:
            prune()
        except Exception as exc:  # noqa: BLE001 - a prune failure must not block reconcile
            logger.warning("Could not prune stale resources for %s: %s", app_name, exc)

    if manifest is not None:
        source = manifest
        _prune(lambda: _prune_dropped_mcp_servers(app_name, source))
    result = register_app(app_name, vetted=True)
    # Only an app with a file the registration above did not write can have a dropped
    # agent, so the agents of the others are not read a second time to find that out.
    if manifest is not None and _has_unregistered_agent_files(app_name, result.agents):
        unconfirmed = _packaged_copy_unconfirmed(app_name, app_root)
        _prune(lambda: _prune_dropped_agents(app_name, source, app_root, copy_edits=unconfirmed))
    # Finish the shared-file migration for apps that are ALREADY enabled.
    # Registration targets the agent config, but an install may still have
    # this app's servers in the shared ``~/.kiro/settings/mcp.json``, and
    # re-registering does not remove them. Scrubbing only on deregister would
    # leave one app's private tools visible to Kiro IDE and every other
    # kiro-cli agent, plus dead-port entries that break unrelated sessions,
    # until the user disables the app. Best-effort and idempotent.
    scrubbed = _scrub_legacy_shared_mcp(app_name)
    if scrubbed:
        logger.info(
            "Removed %d stale %s entr%s from the shared kiro MCP config",
            scrubbed,
            app_name,
            "y" if scrubbed == 1 else "ies",
        )
    return result


def app_conversation_keys(app_name: str, *, mapped_keys: Iterable[str] | None = None) -> list[str]:
    """Session keys that still hold a resume pointer and belong to *app_name*.

    App slot keys are often deterministic (one per tracked object), so after a
    reinstall ``session.py``'s ``resume_sid = self._session_map.get(key)`` would resume
    a conversation from the previous installation.

    Ownership comes from the ``app`` field every save writes into the conversation's
    metadata line, or from ``embed_app``, the app whose page embed began it with a
    person's send (``app`` is then empty). Live ``_ChatSlot._app`` (absent on the CLI
    path, gone for a closed slot) and ``open_slots.json`` (drops closed tabs while the
    pointer stays) both miss the common case of a closed slot before uninstall.

    A caller that owns a live map must pass *mapped_keys*
    (``mapped_session_keys() | session_keys()``, the second covering an allocation in
    flight): a detached ``SessionMap`` reads a file that lags the live map and can omit
    a key. The detached read is for the CLI path, which holds the gateway lock; it is
    sound only because nothing here writes (rule 3 forbids a detached WRITE).

    Returns keys sorted for stable logs. Never raises: bookkeeping must not fail an
    uninstall.
    """
    if not app_name:
        return []
    from kiro_crew.history_schema import EMBED_APP_META_KEY

    try:
        log = ConversationLog()
        candidates = SessionMap().mapped_sids_by_key() if mapped_keys is None else set(mapped_keys)
        owned: list[str] = []
        unreadable: list[str] = []
        for key in candidates:
            meta, readable = log.get_metadata_status(key)
            if app_name in (meta.get("app"), meta.get(EMBED_APP_META_KEY)):
                owned.append(key)
            elif not readable:
                # A record that could not be READ is not a record that says "not this
                # app", and the two are the same value here — ``{}``. Reported rather
                # than guessed either way: claiming it would sweep up a conversation
                # this app may not own, which is worse than the pointer it leaves, and
                # dropping it in silence hides the one case where the answer is
                # unknown. Not raised, because an uninstall the user asked for does
                # not fail over bookkeeping.
                unreadable.append(key)
        if unreadable:
            logger.warning(
                "could not read the ownership record of %d conversation(s) while "
                "resolving %r's keys, so their resume pointers are left in place: %s",
                len(unreadable),
                app_name,
                ", ".join(sorted(unreadable)[:10]),
            )
        return sorted(owned)
    except Exception:  # noqa: BLE001 — bookkeeping must not fail an uninstall
        logger.warning("resolving %r's conversation keys failed", app_name, exc_info=True)
        return []


@dataclass(frozen=True)
class SessionPointerCleanup:
    """What a CLI-path pointer clear actually did.

    ``dropped == 0`` alone is ambiguous: nothing owned (complete), a gateway owns the
    map (``declined``), or the write failed (``failed``); the last two leave a pointer
    a reinstall will resume.

    ``failed`` means the clear did not persist (ENOSPC, a permission error), or the
    lock was unusable (:class:`~kiro_crew.gateway_lock.LockFileError`), where stopping
    a gateway would not help. Reported, not raised: the uninstall already succeeded.
    """

    dropped: int = 0
    declined: bool = False
    failed: bool = False


def discard_app_session_pointers(app_name: str) -> SessionPointerCleanup:
    """Drop the resume pointer of every conversation this app owned. CLI PATH ONLY.

    Uninstall paths only, NOT :func:`deregister_app`: that also runs on disable, and
    App Store Sync is a disable/enable pair, so clearing there would wipe every
    long-lived conversation's context on each sync.

    ``clear_sid``, not ``delete``: the row also carries the Slack thread/channel link
    and its reverse index. The old value is kept as ``discarded_sid`` so the clear can
    be undone by hand; the conversation on disk is untouched.

    Holds the gateway lock across the scan and write. A running gateway's map rewrites
    the whole file from its startup snapshot, so a second writer's rows vanish and the
    pointer comes back. Asking whether a gateway is up races a gateway starting; taking
    its lock means none can start meanwhile, and if one is up this declines. A gateway
    starting inside that short window is refused.

    The in-gateway route clears through the live map instead, inside the app lifecycle
    lock. Returns what it did so the caller can report a declined clear.
    """
    try:
        with GatewayLock(config_dir()):
            keys = app_conversation_keys(app_name)
            if not keys:
                return SessionPointerCleanup()
            smap = SessionMap()
            # ``clear_sid`` reports whether it dropped anything, so the count is
            # conversations orphaned by THIS uninstall rather than keys looked at.
            # The suppression flag goes on every owned key regardless: dropping the
            # sid stops the NATIVE resume only, and the transcript stays on disk, so
            # without it the next installation's first turn under this key gets the
            # removed app's history injected as replay. A key whose pointer was
            # already gone still has a transcript, so it still needs the flag.
            cleared = 0
            for key in keys:
                if smap.clear_sid(key):
                    cleared += 1
                smap.set_flag(key, SUPPRESS_REPLAY_FLAG, True)
            # Durable BEFORE the lock is released. Off-loop writes are inline today,
            # so this is belt and braces — but the ordering is the invariant, not a
            # property inherited from being off the loop, which a later refactor
            # could change without noticing this depends on it.
            smap.flush()
    except LockFileError as exc:
        # Not a gateway owning the map: the lock file itself could not be used
        # (not a regular file, or an open/create/stat failure), and stopping a
        # gateway would not help. ``failed`` sends the operator to the log, where
        # this names the path and the cause.
        logger.warning("session pointer cleanup for %r could not lock: %s", app_name, exc)
        return SessionPointerCleanup(failed=True)
    except GatewayLockError:
        logger.info(
            "Left %s's conversation pointers in place: a gateway owns session_map.json "
            "and a second writer would drop rows it has not flushed yet",
            app_name,
        )
        return SessionPointerCleanup(declined=True)
    except Exception:  # noqa: BLE001 — bookkeeping must not fail an uninstall
        logger.warning("session pointer cleanup for %r failed", app_name, exc_info=True)
        # ``failed``, never the default: the scan and the write are both in this
        # block, so an ENOSPC or permission error on ``flush`` lands here with the
        # pointer still on disk. Returning the default would tell the caller the app
        # owned nothing, and the caller prints a success tick on that.
        return SessionPointerCleanup(failed=True)
    if cleared:
        logger.info(
            "Dropped %d resume pointer(s) for %s so a reinstall starts fresh",
            cleared,
            app_name,
        )
    return SessionPointerCleanup(dropped=cleared)


def _remove_denied_agents(app_name: str, denied: str) -> int:
    """Remove *app_name*'s agent specs after the refusal *denied*.

    A refusal made by a failed read copies them first. Any other one is a clear no, so
    copies made earlier go too.
    """
    if isinstance(denied, UnreadDenial):
        return _deregister_agents(app_name, copy_edits=True)
    removed = _deregister_agents(app_name)
    discard_agent_copies(app_name)
    return removed


def _packaged_copy_unconfirmed(app_name: str, app_root: Path) -> bool:
    """Whether *app_root* is the package's copy and no record says the built-in is installed.

    A former built-in whose record cannot be read resolves there too. That copy's manifest
    says nothing about the agents of the app the owner installed.
    """
    try:
        return app_root != app_dir(app_name) and not builtin_owns_installed(app_name)
    except Exception:  # noqa: BLE001 - this extra read only decides whether to copy
        return True


def deregister_app(
    app_name: str, *, keep_agents: bool = False, denied: str | None = None
) -> RegistrationResult:
    """Deregister all resources for an app.

    Removes symlinks and cron manifests.  Does not remove the app directory.

    ``keep_agents`` leaves the agent specs for an update that registers the app
    again: registration rewrites each in place, so one it cannot rewrite keeps its
    last good copy and the user's edits (app-kit-platform §3).

    ``denied`` is the refusal that removes them, when one does (``_remove_denied_agents``).

    Does NOT touch session resume pointers — see
    :func:`discard_app_session_pointers` for why that belongs to uninstall alone.
    """
    result = RegistrationResult()

    if not keep_agents:
        try:
            n = _remove_denied_agents(app_name, denied) if denied else _deregister_agents(app_name)
            result.agents = [f"removed {n} agent(s)"]
        except Exception as exc:
            result.errors.append(f"agent deregistration failed: {exc}")

    try:
        _deregister_skills(app_name)
        result.skills = ["removed"]
    except Exception as exc:
        result.errors.append(f"skill deregistration failed: {exc}")

    try:
        _deregister_crons(app_name)
        result.crons = ["removed"]
    except Exception as exc:
        result.errors.append(f"cron deregistration failed: {exc}")

    try:
        n = _deregister_mcp_servers(app_name)
        result.mcp_servers = [f"removed {n} MCP server(s)"]
        result.mcp_removed = n
    except Exception as exc:
        result.errors.append(f"MCP server deregistration failed: {exc}")

    # No worker re-derive here, deliberately. This file is one of SIX writers of
    # `kirocrew.json` under two different file locks, so a re-derive per writer leaks
    # one hole per writer nobody named. `agent.require_fresh_derived_spec` refuses a
    # stale mirror on the SPAWN path instead, which covers every writer including the
    # ones this module does not own -- and cannot lose the race a post-write hook can.
    logger.info("Deregistered app %s", app_name)
    return result

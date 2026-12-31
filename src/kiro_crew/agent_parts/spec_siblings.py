"""The specs a rebuild writes after ``kirocrew.json``, and keeping the kept mirrors governed.

``_install_sibling_specs`` runs every install that follows the main spec: the
service, conductor, heartbeat, worker and dashboard-author specs, the fork refresh
and the hook repair. When the main spec could not be read
(:func:`_skip_unreadable_main_spec`), the heartbeat and worker specs derived from it
are not re-derived, and ``_refilter_kept_mirrors`` instead drops from their existing
grants whatever the current governance ceiling withholds. New work on the
sibling installs or on governing a spec the rebuild could not re-derive goes here.

Composed onto ``kiro_crew.agent``, the import path and patch target of every name
here; see :mod:`kiro_crew.agent_parts`.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    # The facade's held-spec flags, which _install_sibling_specs rebinds through
    # ``global`` and never reads; declared for the type checker only.
    _conductor_installers_held: bool
    _conductor_spec_held: bool

    from kiro_crew.agent import (
        _HEARTBEAT_AGENT_FILENAME,
        AGENT_FILENAME,
        OWNED_KIRO_AGENT_FILES,
        WORKER_AGENT_FILENAME,
        CrewConfigUnreadable,
        PlatformCompositionError,
        _atomic_json_write,
        _install_aim_capabilities,
        _install_heartbeat_agent,
        _main_spec_episode_lock,
        _main_spec_unreadable,
        _read_spec_capped,
        _rebuild_spec_install_admitted,
        _spec_path_is_safe,
        agent_state,
        auto_approve,
        conductor_agents,
        first_crewmate,
        fork_refresh,
        kiro_agents_dir_path,
        logger,
        repair_agent_configs,
        service_agents,
        sync_aim_packages,
        worker_agent,
    )


def _install_sibling_specs(
    refresh_forks: bool | Literal["defer"],
    gated_off: frozenset[str],
    *,
    clean: bool,
    mirror_main: bool = True,
) -> bool:
    """The steps of :func:`rebuild_agent_config` that follow the main spec.

    Each writes or re-filters a file other than ``kirocrew.json``, so they run
    whether or not the main spec could be read: skipping them would leave the
    conductor and service specs, the forks and the hook repair on grants an
    earlier ceiling derived. *mirror_main* is False when the main spec could
    not be read. The heartbeat and worker specs are derived from it, and a
    read that failed would rewrite them without the user's servers, so they are
    not re-derived: their existing grants are re-filtered through the current
    ceiling in place instead (:func:`_refilter_kept_mirrors`), so a tightened
    ceiling still reaches them.

    Returns whether a conductor installer left its spec on disk unwritten, the
    verdict the caller hands on through ``_held_out``.
    """
    global _conductor_spec_held, _conductor_installers_held
    # The guard ADMITTED this rebuild above, and that one decision now covers
    # every derived spec it installs. Re-asking per write would answer a
    # different question: ``write_default_spec`` has just created
    # ``kirocrew.json``, and the temp-checkout arm declines precisely when a
    # spec is present -- so each spec below would be refused against the file
    # this rebuild wrote. See ``_rebuild_spec_install_admitted``.
    #
    # ``finally``, not a plain reset after the block: several of these calls can
    # raise past their own arms, and a leaked flag would exempt every later
    # write in the process -- a worker dispatch, a dashboard edit -- from the
    # spec-install guard.
    _rebuild_admitted_token = _rebuild_spec_install_admitted.set(True)
    try:
        # A ``PlatformCompositionError`` from any installer below is the fail-closed
        # signal that this host cannot compose its companion; it must abort the rebuild
        # (``safe_context_call``'s contract: it is never swallowed). It is CAPTURED here
        # rather than raised in place so the independent, companion-agnostic repairs at
        # the end of this block -- ``repair_agent_configs`` hook-key sanitization and the
        # fork refresh -- still run, exactly as a failed dashboard-author install is
        # captured and re-raised at the end for the same reason. The first one wins; it is
        # raised after the ``finally``, before ``_wrote_out`` is marked, so the rebuild
        # reports no write.
        composition_error: PlatformCompositionError | None = None

        # Write the kirocrew-lite and kirocrew-guest configs.
        _install_aim_capabilities()

        # Install kirocrew-knowledge agent (used by Knowledge Library LLMPool)
        try:
            service_agents._install_knowledge_agent()
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            logger.debug("kirocrew-knowledge agent install failed", exc_info=True)

        # Tracks a failed research rewrite the same way ``team_lead_held`` below tracks
        # team-lead. ``_install_research_agent`` derives from ``build_agent_config()``,
        # so its ``allowedTools`` is re-filtered through the governance ceiling on every
        # boot -- a ceiling-TIGHTENING rebuild whose research rewrite failed leaves the
        # previous list, with the now-revoked grants, on disk. Swallowing that at debug
        # would let ``reproject_for_ceiling_change`` advance its generation memo so the
        # next poll would NOT retry, and the stale grants would persist for the process
        # lifetime (a ceiling-filtered installer must not be recorded as synced over an
        # unrewritten grant list). Folded into ``conductor_held`` beside ``team_lead_held``
        # below.
        research_held = False

        # Install kirocrew-research agent (used by the Research Lab campaign loop)
        try:
            service_agents._install_research_agent()
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            research_held = True
            logger.warning(
                "kirocrew-research agent install failed; marking the ceiling held so a "
                "tightened ceiling is retried rather than recorded as synced over the "
                "stale grant list left on disk",
                exc_info=True,
            )

        # Tracks a failed mate-conductor rewrite the way ``research_held`` and
        # ``team_lead_held`` do: ``_install_mate_conductor_agent`` also derives
        # from ``build_agent_config()``, so a failed rewrite under a tightening
        # ceiling must hold the memo rather than let it advance over a stale
        # grant list on disk. Folded into ``conductor_held`` below.
        mate_conductor_held = False

        # Install kirocrew-mate-conductor agent (the agent a crewmate's own chat
        # runs on) and kirocrew-mate-worker (what its worker sessions run on).
        try:
            service_agents._install_mate_conductor_agent()
            service_agents._install_mate_worker_agent()
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            mate_conductor_held = True
            logger.warning(
                "kirocrew-mate-conductor agent install failed; marking the ceiling held so "
                "a tightened ceiling is retried rather than recorded as synced over the "
                "stale grant list left on disk",
                exc_info=True,
            )

        # Tracks a failed team-lead rewrite the way ``conductor_held`` tracks the
        # conductor specs. It is folded into ``conductor_held`` where
        # ``_conductor_spec_held`` is settled below, rather than set on that flag
        # here, because the settle is a plain assignment that would clobber a hold
        # set before it (this installer runs first).
        team_lead_held = False

        # Install kirocrew-team-lead agent (a default agent an operator selects like
        # any other). Its ``allowedTools`` is re-filtered through the governance
        # ceiling on every boot, exactly like the conductor specs above -- it derives
        # from ``build_agent_config()`` and passes its added dispatch grants through
        # the same ceiling filter before the write.
        # So a ceiling-TIGHTENING rebuild whose team-lead rewrite failed (a read-only
        # file, a refused ``os.replace``, a spec-lock timeout) leaves the previous
        # list -- with the now-revoked grants -- on disk. Swallowing that at debug
        # would let ``reproject_for_ceiling_change`` advance its generation memo and
        # the next poll would NOT retry, so the stale grants would persist for the
        # process lifetime. Mark the hold instead, like the conductor
        # specs and the dashboard-author below: ``prime_ceiling_projection`` then does
        # not seed the ceiling as projected, and ``retry_held_conductor_specs`` retries
        # the rewrite on the next maintenance poll. With the spec simply absent the
        # lead is not offered and nothing else depends on it; the hold is only about
        # not recording a tightened ceiling as synced over an unrewritten grant list.
        try:
            service_agents._install_team_lead_agent()
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            team_lead_held = True
            logger.warning(
                "kirocrew-team-lead agent install failed; marking the ceiling held so a "
                "tightened ceiling is retried rather than recorded as synced over the "
                "stale grant list left on disk",
                exc_info=True,
            )

        # Install kirocrew-dashboard-manager agent (a page-work subagent; no Bot prompt
        # routes to it). Degrades to a debug line like the knowledge install above: a
        # crewmate drives its page with its own panel tools, so nothing it does needs
        # this spec.
        try:
            service_agents._install_dashboard_manager_agent()
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            logger.debug("kirocrew-dashboard-manager agent install failed", exc_info=True)
        # Every install, fresh or upgraded, creates its first crewmate once (a
        # one-time marker, so a deleted one is never re-created). The reserved
        # ``default`` member is never touched. Boot keeps going either way.
        try:
            first_crewmate.create_first_crewmate_once()
        except Exception:
            logger.warning("First Bot creation failed", exc_info=True)

        # Install kirocrew-heartbeat agent (used by HeartbeatService for unattended polling)
        # mirrors_held: the in-place re-filter of the kept heartbeat and worker specs
        # failed, so a tightened ceiling may not have reached them. Folded into
        # ``conductor_held`` below so the memo stays behind and the retry runs again.
        # heartbeat_held: its rewrite failed, folded in the same way.
        mirrors_held = False
        heartbeat_held = False
        if mirror_main:
            try:
                _install_heartbeat_agent()
            except PlatformCompositionError as exc:
                composition_error = composition_error or exc
            except Exception:
                heartbeat_held = True
                logger.warning(
                    "kirocrew-heartbeat agent install failed; marking the spec held so the "
                    "next maintenance wake retries it rather than leaving the previous "
                    "background model and grants on disk",
                    exc_info=True,
                )
        else:
            mirrors_held = not _refilter_kept_mirrors()

        # Install kirocrew-conductor agent (goal decomposition + session-control dispatch).
        # ``clean`` is passed through: the conductor installers carry the user's own
        # ``allowedTools`` entries forward across a rebuild, and a clean rebuild is the
        # explicit reset that drops them, as it drops every customization above. Each
        # reports whether it wrote: a spec left on disk because it could not be read
        # is a list this rebuild did NOT re-derive, and so is one whose installer
        # raised -- a failed write (a read-only file, a refused ``os.replace``) leaves
        # the previous list on disk exactly as a refused read does -- and ``_held_out``
        # must say so in both cases, or a moved ceiling is marked projected onto a
        # list that still carries the old grants.
        conductor_held = False
        try:
            conductor_held |= not conductor_agents._install_conductor_agent(clean=clean)
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            conductor_held = True
            logger.debug("kirocrew-conductor agent install failed", exc_info=True)

        # Install kirocrew-pipeline-conductor agent (repository pipeline fleet supervision)
        try:
            conductor_held |= not conductor_agents._install_pipeline_conductor_agent(clean=clean)
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            conductor_held = True
            logger.debug("kirocrew-pipeline-conductor agent install failed", exc_info=True)

        # Install the deprecated kirocrew-ledger-conductor alias (the same spec as
        # kirocrew-conductor above, under its old name, for one release). EAGER for
        # the same forced reason spelled out on the worker below: ``session_create``
        # refuses an agent it cannot resolve, and resolution reads a boot-time
        # in-memory snapshot that no spec write refreshes — so a lazily-materialized
        # spec is invisible to the validation that runs ahead of the spawn. A session
        # already running under the old name resolves it on every dispatch, which is
        # what the alias exists to keep working.
        try:
            conductor_held |= not conductor_agents._install_ledger_conductor_agent(clean=clean)
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            conductor_held = True
            logger.debug("kirocrew-ledger-conductor alias install failed", exc_info=True)

        # Install kirocrew-security-conductor agent (one security audit's worker fleet)
        try:
            conductor_held |= not conductor_agents._install_security_conductor_agent(clean=clean)
        except PlatformCompositionError as exc:
            composition_error = composition_error or exc
        except Exception:
            conductor_held = True
            logger.debug("kirocrew-security-conductor agent install failed", exc_info=True)
        # Settled here, not at the end: ``prime_ceiling_projection`` seeds the ceiling
        # baseline from this after the boot rebuild, and a rebuild that raises further
        # down must still leave the installers' verdict behind, not the previous one.
        # Never cleared while an unreadable-spec episode is open: an overlapping
        # rebuild may have skipped since this one wrote the main spec, and its hold
        # is what keeps the retry running. Read and written under the lock the skip
        # takes, so the two flags are settled together.
        # ``team_lead_held`` folds in here (not only into ``_conductor_spec_held``)
        # because the end-of-rebuild ``_held_out.append`` reads ``conductor_held``.
        # ``research_held`` and ``mate_conductor_held`` fold in for the same reason:
        # all three derive from ``build_agent_config`` and must not be recorded
        # synced over a stale grant list. ``heartbeat_held`` too: the heartbeat spec
        # copies the main spec's grants and carries the background model.
        conductor_held = (
            conductor_held
            or team_lead_held
            or research_held
            or mate_conductor_held
            or heartbeat_held
            or mirrors_held
        )
        with _main_spec_episode_lock:
            _conductor_spec_held = conductor_held or _main_spec_unreadable
            _conductor_installers_held = conductor_held

        # Install kirocrew-dashboard-author agent (authors one dashboard template and lands
        # it as a PR). EAGER for the same forced reason spelled out on the worker below:
        # ``session_create`` refuses an agent it cannot resolve, resolution reads a boot-time
        # in-memory snapshot that no spec write refreshes, so a lazily-materialized spec is
        # invisible to the validation that runs ahead of the spawn -- a conductor could never
        # dispatch it on a clean install. Being here also re-filters its grants through the
        # governance ceiling on every boot, so the spec normally cannot outlive a tightened
        # ceiling -- with one exception: a file at the stem that is NOT this installer's own
        # (its bytes do not reproduce the installer-recorded ownership digest) is left untouched,
        # so a hand-authored user spec at the once-user-creatable stem -- or a copy of another
        # owned agent renamed onto it -- is never overwritten. Ownership is the digest the
        # installer records in the ``agent_state`` sidecar for this name.
        dashboard_author_install_error: Exception | None = None
        try:
            worker_agent._install_dashboard_author_agent()
        except PlatformCompositionError as exc:
            # The fail-closed signal routes to the shared slot like every other installer,
            # so it is raised at the end (after the independent repairs) and takes priority
            # over an ordinary author-install failure below.
            composition_error = composition_error or exc
        except Exception as exc:
            # Capture, do NOT swallow. An installer failure must not ABORT the independent
            # repairs below (fork governance refresh, hook repair) -- those run for every other
            # installer's failure too -- so we let them run first. But it must not be reported as
            # a SUCCESSFUL rebuild either: this spec's ``allowedTools`` is re-filtered through the
            # governance ceiling on every rebuild, so a ceiling-TIGHTENING rebuild whose
            # author-spec rewrite failed (e.g. a Windows sharing violation, a spec-lock timeout)
            # leaves the spec's forbidden auto-approvals live. If this rebuild then reported
            # success, ``reproject_for_ceiling_change`` would advance its generation memo and the
            # next poll would NOT retry -- the forbidden grants would persist for the process
            # lifetime. So the failure is re-raised at the END of the rebuild (after the
            # independent repairs), which (a) escapes before ``_wrote_out`` is marked True, so
            # ``rebuild_agent_config_reporting`` does not report a write, and (b) leaves the
            # reprojection memo behind so the next poll retries -- the safe direction the
            # success contract already documents for a post-write exception.
            dashboard_author_install_error = exc
            # A tightened ceiling whose author-spec rewrite failed leaves revoked auto-
            # approvals live. Mark the hold so ``prime_ceiling_projection`` does not seed
            # the ceiling as projected, and ``retry_held_conductor_specs`` retries the
            # rewrite on the next maintenance poll; without the hold a boot-time author
            # install failure loses the governance retry.
            with _main_spec_episode_lock:
                _conductor_spec_held = True
                _conductor_installers_held = True
            if mirror_main and isinstance(exc, CrewConfigUnreadable):
                # The main spec was refreshed: a hold like the installers above, so
                # boot still runs first-run setup. The hold keeps the ceiling memo
                # behind and the maintenance wake retries the installs.
                dashboard_author_install_error = None
                conductor_held = True
                logger.warning(
                    "kirocrew-dashboard-author agent install held: a file it is built from "
                    "cannot be read; the maintenance wake retries it",
                    exc_info=True,
                )
            else:
                logger.warning(
                    "kirocrew-dashboard-author agent install failed; completing independent "
                    "repairs then failing the rebuild so a tightened ceiling is retried, not "
                    "marked synced",
                    exc_info=True,
                )

        # Install kirocrew-worker agent (the default toolset plus the work-ledger set).
        #
        # EAGER, like the installs above it, and that placement is forced rather than
        # chosen. ``session_create`` refuses an agent it cannot resolve
        # (``agent_unresolved``), resolution runs through
        # ``config.loader._materialized_kiro_agent``, and that is a pure IN-MEMORY
        # snapshot refreshed at boot and by app (de)registration — never by a spec
        # write. A spec materialized on the spawn path is therefore invisible to the
        # validation that runs ahead of the spawn, so on a clean install a conductor
        # cannot dispatch a worker at all. Measured: the name resolves False in the boot
        # snapshot, and still False after a lazy write until a refresh nothing triggers.
        #
        # Being here also means every boot re-filters this spec's grants through the
        # governance ceiling, exactly as it does for the installs above, so the spec
        # cannot outlive a tightened ceiling.
        if mirror_main:
            try:
                worker_agent._install_worker_agent()
            except PlatformCompositionError as exc:
                composition_error = composition_error or exc
            except CrewConfigUnreadable:
                # Kept with its old grants, like the conductor specs: held and re-filtered.
                conductor_held = True
                with _main_spec_episode_lock:
                    _conductor_spec_held = True
                    _conductor_installers_held = True
                logger.warning("kirocrew-worker agent install held", exc_info=True)
            except Exception:
                logger.debug("kirocrew-worker agent install failed", exc_info=True)

        if conductor_held or dashboard_author_install_error is not None:
            # An installer kept its spec (a torn ``agent.json`` stops every one built from
            # it, and a save can land between two of their reads): each kept spec is
            # re-filtered through the current ceiling in place, as the unreadable-config
            # skip does, whether or not the main spec was read.
            _refilter_kept_owned_specs(reason="an installer kept it, so it was not rebuilt")

        # A no-op on a public install; see sync_aim_packages.
        sync_aim_packages()

        fork_refresh.refresh_after_rebuild(refresh_forks, gated_off)
        if refresh_forks is True and fork_refresh._shared_template_held:
            # A crew-bound shared template kept grants the ceiling may now deny
            # because its rewrite failed. Held like a conductor spec, so the
            # ceiling memo stays behind and the next poll or wake retries.
            conductor_held = True
            with _main_spec_episode_lock:
                _conductor_spec_held = True

        # Security: sanitize invalid hook keys in agent configs
        repair_agent_configs()
    finally:
        _rebuild_spec_install_admitted.reset(_rebuild_admitted_token)

    if composition_error is not None:
        # The independent repairs have run; now fail the rebuild with the fail-closed
        # signal. ``_wrote_out`` is left UNMARKED (the reporting wrapper never appends
        # True), so a host that cannot compose its companion does not report a rebuild it
        # could not safely complete. It takes priority over a plain author-install failure.
        raise composition_error

    if dashboard_author_install_error is not None:
        # The independent repairs have run; now fail the rebuild. ``_wrote_out`` is left
        # UNMARKED (so the reporting wrapper returns ``wrote=False``-equivalent by never
        # appending True) and the exception propagates, which is what keeps a tightened
        # ceiling from being recorded as projected while the governed spec was not rewritten.
        raise dashboard_author_install_error
    return conductor_held


def _refilter_kept_mirrors() -> bool:
    """Drop what the current ceiling forbids from the kept heartbeat and worker specs.

    Runs in place of their installers while ``kirocrew.json`` cannot be read. The
    installers derive both specs from the main spec, so they cannot run, but each
    rebuild still owes the grants already on disk the current ceiling: kiro-cli
    auto-approves ``allowedTools`` and a server's ``autoApprove`` before the
    PreToolUse gate sees the call. Nothing is added: no server is copied from the
    main spec, which cannot be read, and a grant the ceiling still allows stays.
    See :func:`_refilter_kept_specs`.
    """
    return _refilter_kept_specs(
        (_HEARTBEAT_AGENT_FILENAME, WORKER_AGENT_FILENAME),
        source="_refilter_kept_mirrors",
        reason="the main agent spec could not be read, so it was not re-derived",
    )


def _refilter_kept_owned_specs(
    reason: str = "the crew config could not be read, so it was not rebuilt",
) -> bool:
    """Drop what the current ceiling forbids from every spec Kiro Crew owns, as kept.

    Runs while the crew's ``config.json`` cannot be read (:class:`CrewConfigUnreadable`).
    Every installer that derives from a fresh build fails then, so ``kirocrew.json``,
    its mirrors and the service and conductor specs all stay as they are on disk; a
    spec built without the file would lose the user's hooks. Their grants still owe
    the current ceiling, so each one is re-filtered in place. See
    :func:`_refilter_kept_specs`.

    The mate specs are re-filtered where Kiro Crew writes them,
    ``paths.mate_agents_dir()``, with their installer's ``inherit_narrowing`` KAS
    policy. A ``kirocrew-mate-*.json`` in the agents directory is a copy from an
    earlier build that ``service_agents._remove_user_level_copy`` kept because the
    operator changed it. No installer writes that copy, so this pass leaves it as it is.
    """
    from kiro_crew.agent_files import (  # noqa: PLC0415 - boot path
        MATE_SERVICE_AGENT_FILENAMES,
    )
    from kiro_crew.config import paths as paths_mod  # noqa: PLC0415 - boot path

    owned_ok = _refilter_kept_specs(
        tuple(name for name in OWNED_KIRO_AGENT_FILES if name not in MATE_SERVICE_AGENT_FILENAMES),
        source="_refilter_kept_owned_specs",
        reason=reason,
    )
    mates_ok = _refilter_kept_specs(
        MATE_SERVICE_AGENT_FILENAMES,
        source="_refilter_kept_owned_specs",
        reason=reason,
        directory=paths_mod.mate_agents_dir(),
    )
    return owned_ok and mates_ok


def _refilter_kept_specs(
    names: "tuple[str, ...]", *, source: str, reason: str, directory: "Path | None" = None
) -> bool:
    """Re-filter each kept spec named in *names* through the current ceiling, in place.

    The specs are read from the agents directory, or from *directory* (the mate
    specs folder, whose installer writes every spec with ``inherit_narrowing``).

    Each spec is read and run through ``fork_refresh._apply_governance_passes``, the
    one owner of the two passes the installers run: ``allowedTools`` goes through the
    ceiling and every server loses an ungoverned ``autoApprove``. A spec other than
    ``kirocrew.json`` that carries a KAS ``permissions`` block has it derived again
    from the filtered list, as its installer does; the main spec's block is left as it
    is, the primary spec's rule. A spec whose installer writes it with
    ``kas_policy="inherit_narrowing"`` (the research spec) keeps
    the ``deny`` and ``ask`` rules of the block on disk ahead of the derived allows,
    as that installer does, so an operator's ``deny`` never turns into an allow here.
    The spec is written back only when a pass removed something. Each
    read-filter-write runs under the locks its installer takes.

    A missing spec is skipped, and so are a path that is not a plain file in the
    agents directory (``_spec_path_is_safe``), a worker file another writer owns
    (``worker_agent._foreign_worker_spec_reason``) and a dashboard-author file that
    does not confirm as the managed one
    (``worker_agent._is_confirmed_managed_dashboard_author``), which their installers
    would refuse to overwrite too. The managed dashboard-author file is written with
    its installer's two-phase ownership digest (``agent_state.begin_managed_write``,
    then ``finalize_managed_write``), so its installer still owns it afterwards.
    Returns False when a spec exists but could not be read or written, so the caller
    holds the ceiling memo and the next rebuild retries.
    """
    from kiro_crew.agent_files import (  # noqa: PLC0415 - boot path
        DASHBOARD_AUTHOR_AGENT_FILENAME,
        RESEARCH_AGENT_FILENAME,
    )
    from kiro_crew.agent_sdk.drivers.acp import (  # noqa: PLC0415 - boot path
        narrowed_agent_permissions,
    )

    # The kept specs whose installer writes them with ``kas_policy="inherit_narrowing"``:
    # the research spec in the agents directory
    # (``service_agents._install_research_agent``), and every mate spec in *directory*
    # (``service_agents._write_mate_service_spec``).
    keeps_kas_rules = set(names) if directory is not None else {RESEARCH_AGENT_FILENAME}
    agents_dir = directory if directory is not None else kiro_agents_dir_path()
    try:
        os.stat(agents_dir)
    except FileNotFoundError:
        return True  # nothing was installed there, so nothing is kept
    except OSError:
        logger.warning(
            "could not look in %s for kept specs to re-filter", agents_dir, exc_info=True
        )
        return False
    ok = True
    for name in names:
        path = agents_dir / name
        try:
            try:
                os.lstat(path)
            except FileNotFoundError:
                continue  # nothing kept, so no lock to wait for
            # Any other error (a folder it cannot search) is not "absent": it holds.
            locks = contextlib.ExitStack()
            try:
                # The locks every governed spec write takes, whichever folder is read.
                locks.enter_context(auto_approve.spec_writer_locks())
            except OSError:
                # One refusal is reported; waiting out the same stuck lock for each
                # remaining spec would only delay the repairs after this pass.
                logger.warning(
                    "could not take the spec writer locks to re-filter %s; the next "
                    "rebuild retries",
                    path,
                    exc_info=True,
                )
                ok = False
                break
            with locks:
                if not path.exists() or not _spec_path_is_safe(path, agents_dir):
                    continue
                config = _read_spec_capped(path)
                if not isinstance(config, dict):
                    raise ValueError(f"{path} could not be read as an agent spec")
                if (
                    name == WORKER_AGENT_FILENAME
                    and worker_agent._foreign_worker_spec_reason(config) is not None
                ):
                    continue
                is_dashboard_author = name == DASHBOARD_AUTHOR_AGENT_FILENAME
                if is_dashboard_author and not worker_agent._is_confirmed_managed_dashboard_author(
                    config
                ):
                    continue
                # A deep copy through JSON: the spec came from JSON, and the
                # comparison below must see every nested change.
                governed = json.loads(json.dumps(config))
                inherited_permissions = governed.get("permissions")
                fork_refresh._apply_governance_passes(governed, source=source)
                if "permissions" in governed and name != AGENT_FILENAME:
                    auto_approve._write_derived_permissions(
                        governed, governed.get("allowedTools") or [], name
                    )
                if "permissions" in governed and name in keeps_kas_rules:

                    def _audit(refs: str, _outcome: str, why: str, spec: str = name) -> None:
                        auto_approve._audit_inherited_permissions(
                            refs, why, source=source, agent_filename=spec
                        )

                    governed["permissions"] = narrowed_agent_permissions(
                        governed["permissions"], inherited_permissions, name, audit_decision=_audit
                    )
                if governed != config:
                    if is_dashboard_author:
                        # The installer's two-phase digest protocol
                        # (``worker_agent._write_dashboard_author_spec``): at every instant
                        # the file reproduces a recorded digest, so the installer still
                        # confirms it as its own on the next rebuild.
                        agent_state.begin_managed_write(
                            worker_agent._MANAGED_OWNED_NAME,
                            worker_agent.dashboard_author_ownership_digest(governed),
                            current=worker_agent.dashboard_author_ownership_digest(config),
                        )
                        _atomic_json_write(path, governed)
                        agent_state.finalize_managed_write(worker_agent._MANAGED_OWNED_NAME)
                    else:
                        _atomic_json_write(path, governed)
                    logger.info(
                        "re-filtered %s through the current governance ceiling; %s",
                        path,
                        reason,
                    )
        except Exception:
            ok = False
            logger.warning(
                "could not re-filter %s through the current governance ceiling; the "
                "next rebuild retries",
                path,
                exc_info=True,
            )
    return ok

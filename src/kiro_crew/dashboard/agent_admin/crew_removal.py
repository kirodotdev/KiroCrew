"""``DELETE /api/agents/{name}``: the record delete, the crew-log reclaim and the shared teardown."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.agents import (
        _CLOSED_WORKER_CLEANUP_WAIT_SECS,
        KiroCrewConfig,
        UnknownMemoryStore,
        _AmbiguousTemplateName,
        _avatar_variant_paths,
        _drained_to_thread,
        _get_config_lock,
        _load_template_specs,
        _pending_avatar_path,
        _refresh_session_defaults,
        _remove_avatar_files,
        _require_owner,
        _sel,
        _spec_path_is_safe,
        _unlink_copy_unless_referenced,
        agent_route_name,
        agent_state,
        clear_list_agents_cache,
        coerce_dict_section,
        invalid_agent_name_response,
        kiro_agents_dir_path,
        logger,
        memory_store_namespace_lock,
        teams_mod,
        update_config_locked,
    )


def _member_slug_is_claimed(slug: str, *, require_clean_roster: bool = False) -> bool:
    """Whether any crew in the config ON DISK NOW still derives *slug*.

    The authorization for removing a member's crew log, and the whole of it: not
    an age, not a size, not a threshold anyone can tune. A member's unit is keyed
    by its slug, so the only question that makes a removal safe is whether a live
    member still answers to that key.

    Resolved through ``member_slug``, never ``slug_for_name``, and enumerated
    without a name-grammar filter -- both for the reasons
    ``members._slug_is_claimed_by_any_member`` documents for the same question.
    The two spellings disagree for a crew whose persisted ``member_id`` is not
    what its name derives, which provisioning produces deliberately, and the
    create route validates a crew name only for credential shape, so a name the
    roster grammar rejects can still be a live crew. Either mistake reports a
    live owner as gone, and the caller reads "gone" as licence to delete that
    owner's history.

    Fails CLOSED, and the loader is why this needs saying: a ``config.json`` that
    does not parse is not an exception here -- it is logged, marked degraded, and
    the load returns DEFAULTS, so the roster reads empty and an emptiness test
    alone would take that as proof the owner is gone. So an absent owner counts
    only when the file it is absent from was actually read: the whole-config
    degradation marker answers claimed, as does a load that raises, and so does a
    roster that may be missing a crew (``member_roster.roster_slugs``'s *complete*:
    an identity that will not resolve, a repaired ``agents`` section, a config layer
    that was unreadable or read as absent).
    Nothing is removed on an error, because the cost of keeping a deleted
    member's log is disk and the cost of the other answer is a live member's
    history.

    One residue, stated rather than guessed at: the loader also normalizes an
    ``agents`` value that is not an object at all to an empty roster without
    marking the file degraded, which this cannot tell from a roster that is
    genuinely empty. It costs at most the ONE slug a caller is deciding -- the
    member whose record the delete already committed -- because the predicate
    answers about that slug alone and never about the tree.

    *require_clean_roster* judges the roster by this load's own markers instead
    (``member_roster.roster_slugs``'s *this_read*). The whole-config marker an earlier
    unreadable file leaves lasts the process, so a caller deleting text only the owner
    wrote, which no later read restores, would otherwise keep that text until a
    restart after the file is repaired.
    """
    from kiro_crew.member_roster import roster_slugs

    roster = roster_slugs(this_read=True) if require_clean_roster else roster_slugs()
    if roster is None or not roster[1]:
        logger.warning(
            "crew delete: the roster cannot be read whole, so %r cannot be shown "
            "unclaimed; keeping its %s",
            slug,
            "record" if require_clean_roster else "crew log",
        )
        return True
    return slug in roster[0]


def _reclaim_deleted_member_crew_log(name: str, cfg: KiroCrewConfig) -> None:
    """Remove the crew log of a member the roster does not hold. Never raises.

    The crew log is the last thing a deleted member leaves behind. Its config
    record, its avatar and its private template copy all go with the delete
    (its memory store is kept, for a new crewmate to start from through
    ``member_memory_adopt``); without this the log stays on disk for the life of the
    installation, with no member to read it for and no other path that collects
    it -- the retention sweep ages SESSION logs from their close entry, and a
    member log has no close to age from.

    *cfg* is the config the caller captured while it still held *name*'s record,
    and the slug is resolved from it: a member carrying an explicit ``member_id``
    keys its log by that id, so resolving the slug once the record is gone would
    fold the name instead and aim at a different unit.

    Call this while holding ``memory_store_namespace_lock``. The guard it hands
    the store re-reads the roster, which on its own makes the decision a snapshot:
    a member id allocated in another process derives the same slug and addresses
    the same unit, and the unlink has no recovery path. That lock is the one seam
    every allocator of a member id shares, so holding it is what keeps the window
    between the decision and the unlink shut.

    Best-effort, like every other step of this teardown. The record is already
    gone by the time this runs, so raising would turn a log that could not be
    collected into a failed delete against a crew that is absent. ``owned`` is
    the ordinary answer while a queued append still holds the lease, and
    ``absent`` the ordinary answer for a member that never wrote one.
    """
    try:
        from kiro_crew.crew_log.store import REMOVE_REMOVED
        from kiro_crew.eventlog.service import get_service
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        status = get_service().remove_unit(
            slug, still_unclaimed=lambda: not _member_slug_is_claimed(slug)
        )
    except Exception:
        logger.warning("crew delete: could not remove the crew log of %r", name, exc_info=True)
        return
    if status == REMOVE_REMOVED:
        logger.info("crew delete: removed the crew log of %r", slug)
    else:
        logger.info("crew delete: the crew log of %r was not removed (%s)", slug, status)


async def _remove_goal_check_ins(
    crons: Any, name: str, cfg: KiroCrewConfig, actor: str
) -> tuple[list[tuple[str, str]], set[str]]:
    """Remove a deleted crewmate's goal check-ins and page refresh jobs. Never raises.

    Each check-in is a gateway-owned job keyed ``goal-<cadence>:<slug>``
    (``goal_reminder.MANAGED_PREFIXES``) and switched nowhere but its Schedules tab,
    so with the crewmate gone nothing would ever turn it off. *cfg* is the config
    captured while the record was still in it, which the slug is resolved from;
    a slug another live crew still derives keeps its schedules. The goal record
    itself stays, like the rules file beside it.

    Returns ``(removed, failed)``: ``(kind, name)`` per job removed, *kind* being
    ``"goal check-in"`` or ``"page refresh job"``, and the kinds whose removal did not
    finish (both when the store could not be listed).
    """
    kinds = {"goal check-in", "page refresh job"}
    removed: list[tuple[str, str]] = []
    removed_ids: list[str] = []
    jobs: list[tuple[str, Any]] | None = None
    settled: set[str] = set()
    try:
        from kiro_crew import member_goals
        from kiro_crew.dashboard import goal_reminder
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        if await asyncio.to_thread(_member_slug_is_claimed, slug):
            return removed, set()
        from kiro_crew.dashboard import page_refresh

        # ONE listing, checked once: a second read could clear the unreadable mark the
        # first one set. The page's refresh scripts go with the check-ins.
        # Strict: a busy or gone store stops the removal before a script folder goes.
        every = await page_refresh.strict_jobs(crons)
        # An unreadable store lists as empty; that is a failure, not "none".
        crons.raise_if_store_unreadable()
        check_ins = {goal_reminder.managed_key(slug, c) for c in member_goals.CADENCES}
        listed = [("goal check-in", j) for j in every if j.managed_by in check_ins]
        listed += [
            ("page refresh job", j)
            for j in every
            if (page_refresh.job_owner(j) or ("",))[0] == slug
        ]
        jobs = listed
        from kiro_crew.cron_service.removed_runs import end_removed_runs

        # From the CLI the store is this process's own, which holds none of the
        # gateway's runs: each run in progress is ended through the gateway's Cancel
        # run first, as the CLI's own job removal ends it (`_RunStopper`). In the
        # gateway, `end_removed_runs` below ends them.
        stopper = None
        if actor == "cli":
            from kiro_crew.cli_commands_gateway_api import _RunStopper

            stopper = _RunStopper()
        try:
            for kind, job in jobs:
                if stopper is not None:
                    await asyncio.to_thread(stopper.before_removal, job.id)
                # The sync removal in a worker thread, not ``remove_job_async``: on a
                # service no gateway started (the CLI's), the async form would arm a
                # scheduler timer on this short-lived loop. In the gateway the worker
                # hands the re-arm back to the service's own loop.
                if await asyncio.to_thread(
                    crons.remove_job, job.id, actor=actor, source="agent.delete"
                ):
                    removed.append((kind, job.name or job.id))
                    removed_ids.append(job.id)
                settled.add(job.id)
        finally:
            # A run still going is stopped, as a Schedule delete stops it, before its
            # file goes; on a removal that failed part-way too, since the removed ids
            # are gone from the store and nothing later could stop their runs.
            await end_removed_runs(crons, removed_ids)
        # The files those jobs ran are the gateway's own copies of the page's scripts.
        await asyncio.to_thread(page_refresh.remove_scripts, slug)
        return removed, set()
    except Exception:
        logger.warning(
            "crew delete: could not remove the goal check-ins and page refresh jobs of %r",
            name,
            exc_info=True,
        )
        if jobs is None:
            return removed, kinds
        return removed, {kind for kind, job in jobs if job.id not in settled}


async def _destroy_member_thread_sessions(
    sessions: Any, name: str, cfg: KiroCrewConfig
) -> list[str] | None:
    """Destroy a deleted crewmate's pinned-thread sessions. Never raises.

    The thread is keyed ``dashboard:member-<slug>`` or, on a private store,
    ``dashboard:member-<slug>.memory-<store>`` in ``session_map.json``, and nothing
    else clears that entry: a Fresh start keeps the key and member threads are not
    listed where a session can be deleted. ``sessions.destroy`` ends a live process
    for the key and deletes its entry. The slug is resolved from *cfg*, as the goal
    check-ins are, and a slug another live crew still derives keeps its entries.
    The V1 key and the current store's key are named outright, so an entry a Fresh
    start left without a session ID goes too; an earlier store generation that still
    maps a session is matched on the exact ``.memory-`` boundary, which a sibling
    slug cannot share, and so is an app's turn session for the Bot
    (``members.member_app_turn_session_key``: the store's key with the app appended),
    a turn in flight included.

    Returns the keys destroyed, or ``None`` when the removal failed.
    """
    try:
        from kiro_crew.members import (
            MEMORY_STORE_SLOT_SUFFIX,
            member_slug,
            member_thread_session_alias,
        )

        slug = member_slug(name, cfg)
        if await asyncio.to_thread(_member_slug_is_claimed, slug):
            return []
        smap = sessions._session_map
        keys = [member_thread_session_alias(slug)]
        store = cfg.agents[name].memory_store
        if store and store != "default":
            keys.append(member_thread_session_alias(slug, store))
        prefix = keys[0] + MEMORY_STORE_SLOT_SUFFIX
        keys += sorted(
            k for k in smap.mapped_sids_by_key() if k.startswith(prefix) and k not in keys
        )
        held = [key for key in keys if smap.has_hint(key)]
        for key in held:
            await sessions.destroy(key)
        return held
    except Exception:
        logger.warning(
            "crew delete: could not remove the thread sessions of %r", name, exc_info=True
        )
        return None


def _reclaim_deleted_member_page_offer(name: str, cfg: KiroCrewConfig) -> None:
    """Forget the asked-once page offer of a member the roster does not hold.

    The record lives in ``crew-panels``, outside the member's own tree, so nothing
    else in this teardown reaches it. Kept, a later crewmate that derives the same
    slug would never be offered its own page.

    Resolved and decided exactly as :func:`_reclaim_deleted_member_crew_log` is: the
    slug from *cfg*, captured while the record still existed, and the removal only
    while :func:`_member_slug_is_claimed` answers no. Call it while holding
    ``memory_store_namespace_lock``. Best-effort and never raises, like the rest of
    the teardown.
    """
    try:
        from kiro_crew.dashboard import page_offer
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        if not _member_slug_is_claimed(slug):
            page_offer.forget_asked(slug)
    except Exception:
        logger.warning(
            "crew delete: could not remove the page offer record of %r", name, exc_info=True
        )


def _prune_private_copy_of_deleted_crew(crew: str, bound_template: str) -> bool:
    """Remove the private template copy that existed only for a now-deleted crew.

    Corroborated on both sides before anything is touched: the agent_state
    sidecar must name *crew* as the copy's ``private_to`` AND *bound_template*
    (the crew's persisted binding at delete time) must be that copy. Lineage
    alone is not enough — a copy the crew had already moved off may hold
    another crew's customizations — and a binding alone would take a shared
    template away. Best-effort throughout: an unreadable sidecar, an ambiguous
    name, a foreign binding, or a file that will not unlink all leave the copy
    (and its lineage, so private content never lists as shared) in place; the
    crew's removal is already durable and must not fail on cleanup. Returns
    True when the file was removed, so the caller can drop the template cache.
    """
    return _prune_private_copy_outcome(crew, bound_template) == "deleted"


def _prune_private_copy_outcome(crew: str, bound_template: str) -> str:
    """:func:`_prune_private_copy_of_deleted_crew`, naming how it ended.

    ``"deleted"`` when the file went, ``"error"`` when a corroborated copy
    could not be removed (an unlink failure or an unreadable config), and
    ``""`` when there was nothing of the crew's to remove or the copy stays on
    purpose (another crew is bound to it, or it is not provably the crew's).
    """
    if not bound_template:
        return ""
    agents_dir = kiro_agents_dir_path()
    try:
        _spec, copy_name, _taken, copy_path = _load_template_specs(
            agents_dir, bound_template, "api_kirocrew_agent_delete"
        )
    except _AmbiguousTemplateName:
        logger.debug(
            "crew delete: private copy name %r is ambiguous; leaving file and lineage",
            bound_template,
        )
        return ""
    # Lineage is keyed by the copy's declared name while a binding resolves by
    # declared name OR file stem, so the record is looked up under every name
    # that resolves this file — a stem/name divergence must not hide it.
    lineage_keys: list[str] = []
    for key in (bound_template, copy_name, copy_path.stem if copy_path else ""):
        if key and key not in lineage_keys:
            lineage_keys.append(key)
    lineage_key = ""
    for key in lineage_keys:
        fork = agent_state.get_fork_info(key)
        if fork and fork["private_to"] == crew:
            lineage_key = key
            break
    if not lineage_key:
        return ""
    if copy_path is None:
        # The name resolved to no READABLE spec. That is not proof the file is
        # gone: a malformed or unreadable copy still sits on disk (the spec
        # reader documents these dirs as user-writable and shared), and with
        # a divergent stem its real filename cannot even be named from here.
        # Pruning lineage on a guess would surface private content as shared
        # once the file is repaired, so the record is kept. A stale record
        # for a file that truly is gone is inert: nothing lists a template
        # without a spec.
        logger.debug(
            "crew delete: private copy %r did not resolve to a readable spec; "
            "keeping its lineage",
            lineage_key,
        )
        return ""
    if not _spec_path_is_safe(copy_path, agents_dir):
        return ""
    # The deleted crew's record is gone from config, so any binding still
    # resolving the copy is another crew's: the locked helper keeps file and
    # lineage in that case, atomically against concurrent binding writes.
    unlinked = _unlink_copy_unless_referenced(copy_path, agents_dir, *lineage_keys)
    if unlinked != "deleted":
        return "error" if unlinked == "error" else ""
    with contextlib.suppress(Exception):
        agent_state.prune(lineage_key)
    return "deleted"


async def _remove_member_leftovers(
    name: str,
    cfg: KiroCrewConfig,
    bound_template: str,
    crons: Any,
    actor: str,
    sessions: Any = None,
    *,
    state: Any = None,
    rows_gone: bool = False,
) -> list[tuple[str, str, str]]:
    """Remove what a deleted crewmate leaves outside its config record. Never raises.

    The one teardown both deletes run once the record is gone --
    ``DELETE /api/agents/{name}`` and ``kirocrew agent delete``: the avatar, its
    writing style record, the goal check-in schedules, its own schedules, which are
    paused and kept (both skipped when *crons* is ``None``), its pinned
    thread's sessions, Bot pause records and the loops on its chat (skipped when
    *sessions*, the gateway's session manager, is ``None``: only the process that
    holds the map, the pause state and the loops in memory may rewrite them), the open sessions its threads still manage
    (:func:`_close_member_thread_workers`, before the worktrees, which a live worker
    keeps), the git
    worktrees its workers ran in, and its private template copy. *cfg* is the config
    captured while the record was still in it and *bound_template* the binding
    read inside the delete's critical section, as each step documents. *state* is
    the gateway's dashboard state, read for which workers may still be working in
    their own worktrees; without it (the CLI) every worker's own worktree is kept.
    *rows_gone* says the caller already decided the page summary and upgrade rows under
    the record's own namespace hold (:func:`_delete_crew_member`): the rows step here is
    then skipped.

    Every step runs whatever the one before it did. Returns one
    ``(outcome, kind, detail)`` per thing touched: *outcome* is ``"removed"``,
    ``"kept"`` (a worktree :func:`remove_crewmate_worktrees` keeps on purpose, or a
    writing style record a claimed slug keeps), ``"paused"`` (a schedule, or a
    monitor stopped with its record kept) or
    ``"failed"``; *kind* is ``"avatar"``, ``"writing style"``, ``"goal check-in"``,
    ``"page refresh job"``, ``"schedule"``, ``"thread session"``,
    ``"pause"``, ``"loop"``, ``"worker report"``, ``"worktree"`` or ``"private template copy"``; *detail* names the item,
    empty for a failure.
    """
    report: list[tuple[str, str, str]] = []

    def _avatar() -> None:
        def present() -> bool:
            return bool(_avatar_variant_paths(name)) or _pending_avatar_path(name) is not None

        if not present():
            return
        _remove_avatar_files(name)
        report.append(("failed" if present() else "removed", "avatar", ""))

    try:
        await _drained_to_thread(_avatar)
    except Exception:
        logger.warning("crew delete: could not remove the avatar of %r", name, exc_info=True)
        report.append(("failed", "avatar", ""))

    # The writing style holds text the owner wrote, so unlike the rules and goals
    # records it does not outlive the Bot; a slug another live crew still derives
    # keeps it, and so does a Bot list this read could not hold whole, and a record
    # kept is reported kept. The check and the delete share one hold of the record's write
    # lock, so a save in this process for a Bot that takes the slug meanwhile is never the
    # record removed. The lock is per process, so it does not cover a gateway save during
    # `kirocrew agent delete` (RFC 5.7).
    def _writing_style(slug: str) -> str | None:
        """``removed``, ``kept``, ``""`` for no record, or ``None`` when the step failed."""
        from kiro_crew import member_writing_style as style_mod

        try:
            with style_mod.writing_style_locked():
                if _member_slug_is_claimed(slug, require_clean_roster=True):
                    return "kept" if style_mod.writing_style_on_disk(slug) else ""
                return "removed" if style_mod.delete_writing_style(slug) else ""
        except Exception:
            logger.warning(
                "crew delete: could not remove the writing style of %r", name, exc_info=True
            )
            return None

    from kiro_crew.member_writing_style import writing_style_change
    from kiro_crew.members import member_slug

    style_step: str | None = None
    try:
        style_slug = member_slug(name, cfg)
    except Exception:
        logger.warning("crew delete: the writing style of %r has no slug", name, exc_info=True)
    else:
        # Marked on the event loop, around the whole thread hop, as the owner routes do:
        # a rewrite's check on the loop sees the change before its file I/O starts.
        with writing_style_change(style_slug):
            style_step = await _drained_to_thread(_writing_style, style_slug)
    if style_step is None:
        report.append(("failed", "writing style", ""))
    elif style_step:
        report.append((style_step, "writing style", ""))
    if crons is not None:
        jobs, failed = await _remove_goal_check_ins(crons, name, cfg, actor)
        report.extend(("removed", kind, job) for kind, job in jobs)
        report.extend(("failed", kind, "") for kind in sorted(failed))
        from kiro_crew.dashboard.member_schedules import pause_member_schedules

        paused, done = await pause_member_schedules(crons, name, cfg)
        report.extend(("paused", "schedule", job) for job in paused)
        if not done:
            report.append(("failed", "schedule", ""))
    # Its page summaries' rows, apart from the cron store: a store that cannot be
    # read must not leave them behind. Unless another live crew still derives its
    # slug; a failure is logged and the delete goes on.
    try:
        from kiro_crew.dashboard import page_summaries
        from kiro_crew.members import member_slug

        summary_slug = member_slug(name, cfg)
        if not rows_gone and not await asyncio.to_thread(_member_slug_is_claimed, summary_slug):
            await asyncio.to_thread(page_summaries.forget, summary_slug)
            from kiro_crew.dashboard import page_upgrade

            await asyncio.to_thread(page_upgrade.forget, summary_slug)
    except Exception:
        logger.warning("crew delete: could not drop the page summaries of %r", name, exc_info=True)

    # A Bot's pause is keyed by its slug-derived thread keys, the ones
    # :func:`_destroy_member_thread_sessions` names: kept, a Bot re-made under
    # that slug would start paused.
    def _pause() -> list[str] | None:
        from kiro_crew import crew_pause, members

        try:
            slug = members.member_slug(name, cfg)
            if _member_slug_is_claimed(slug):
                return []
            crew_pause.load()
            roots = [members.member_slot_key(slug)]
            store = cfg.agents[name].memory_store
            if store and store != "default":
                roots.append(members.member_slot_key(slug, store))
            prefix = roots[0] + members.MEMORY_STORE_SLOT_SUFFIX
            roots += [
                r for r in crew_pause.paused_roots() if r.startswith(prefix) and r not in roots
            ]
            return [root for root in roots if crew_pause.forget_root(root)]
        except Exception:
            logger.warning("crew delete: could not remove the pause of %r", name, exc_info=True)
            return None

    # The thread slot outlives the delete, so a loop left on the Bot's chat (the
    # conductor patrol among them) keeps firing, and each cycle fails before dispatch
    # with ``memory_unavailable``, which no failure streak counts. Its chat keys are
    # the pause's. A loop is removed; a monitor still running is retired and keeps its
    # record, and a finished one keeps its outcome. With no live service (the startup
    # prune runs before AutoNudge starts, or AutoNudge is off) the saved store is
    # swept through the maintenance view, serialized with startup.
    async def _loops() -> list[tuple[str, str]] | None:
        from kiro_crew import autonudge, members
        from kiro_crew.autonudge_service.model import is_structured_monitor_loop

        async def sweep(store: Any, remove: Any, stop_monitor: Any) -> list[tuple[str, str]]:
            rows: list[tuple[str, str]] = []
            for loop in list(store.list_all()):
                if loop.slot_key != root and not loop.slot_key.startswith(prefix):
                    continue
                try:
                    if not is_structured_monitor_loop(loop):
                        if await remove(loop.id) is not False:
                            rows.append(("removed", loop.slot_key))
                        elif any(left.id == loop.id for left in store.list_all()):
                            rows.append(("failed", ""))
                    elif loop.monitor is not None and loop.monitor.outcome is None:
                        await stop_monitor(loop.id)
                        rows.append(("paused", loop.slot_key))
                except Exception:
                    logger.warning(
                        "crew delete: could not remove loop %s of %r", loop.id, name, exc_info=True
                    )
                    rows.append(("failed", ""))
            return rows

        try:
            slug = members.member_slug(name, cfg)
            if await asyncio.to_thread(_member_slug_is_claimed, slug):
                return []
            root = members.member_slot_key(slug)
            prefix = root + members.MEMORY_STORE_SLOT_SUFFIX
            svc = autonudge.get_instance()
            if svc is not None:
                return await sweep(
                    svc,
                    lambda loop_id: svc.remove(loop_id, stop_reason="bot_deleted"),
                    svc.retire_monitor_for_session_close,
                )
            async with autonudge.AutoNudgeService.maintenance_service() as view:
                return await sweep(view, view.remove, view.retire_monitor_for_session_close)
        except Exception:
            logger.warning("crew delete: could not remove the loops of %r", name, exc_info=True)
            return None

    if sessions is not None:
        keys = await _destroy_member_thread_sessions(sessions, name, cfg)
        if keys is None:
            report.append(("failed", "thread session", ""))
        report.extend(("removed", "thread session", key) for key in keys or ())
        roots = await _drained_to_thread(_pause)
        if roots is None:
            report.append(("failed", "pause", ""))
        report.extend(("removed", "pause", root) for root in roots or ())
        looped = await _loops()
        if looped is None:
            report.append(("failed", "loop", ""))
        report.extend((outcome, "loop", slot) for outcome, slot in looped or ())
    # A worker's close never removes the Bot's shared worktree, so one kept for a
    # worker this teardown closes later would stay for good.
    closed = await _close_member_thread_workers(state, name, cfg)

    # After the workers closed, since a closing worker's turn end still reports: the
    # reports held for its threads go, so a Bot made again under the slug is not woken
    # with them. Only the gateway holds them (*state*); the CLI's delete leaves them to
    # the next start (``mate_pending_writer``), which drops those no Bot claims.
    def _unclaimed_slug() -> str:
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        return "" if _member_slug_is_claimed(slug) else slug

    if state is not None:
        from kiro_crew.dashboard import mate_thread_wakes

        try:
            slug = await _drained_to_thread(_unclaimed_slug)
            gone = mate_thread_wakes.forget_reports_of(state, slug) if slug else []
        except Exception:
            logger.warning("crew delete: could not drop the reports of %r", name, exc_info=True)
            report.append(("failed", "worker report", ""))
        else:
            report.extend(("removed", "worker report", key) for key in gone)
    # One with uncommitted changes is kept; its branches and the repositories'
    # own checkouts are never touched.
    # Worktrees sit under the slug, so a slug another live crew still derives
    # keeps them, as it keeps the goal check-ins.
    from kiro_crew.dashboard.crewmate_worktree_scope import (
        fence_deleted_bot_workers,
        live_worker_keys,
        remove_for_deleted_bot,
    )
    from kiro_crew.dashboard.handlers.sessions import _open_slot_transcript_keys
    from kiro_crew.members import member_slug

    # Read on the loop just before the removal: a worker whose turn or start is
    # still working in its worktree keeps it, clean or not. The workers closed above
    # are fenced in the same step, so a start on one that has not asked for its key
    # by now is refused instead of running in a worktree the removal takes.
    fence_deleted_bot_workers(state, closed)
    live = None if state is None else live_worker_keys(state)
    # A state without a slot map, or a slot without a key, has no open transcript.
    slots = [s for s in getattr(state, "_slots", {}).values() if hasattr(s, "key")]
    open_transcripts = (
        frozenset() if state is None else frozenset(_open_slot_transcript_keys(state, slots))
    )
    log = None if state is None else getattr(state, "conversation_log", None)

    def _trees() -> tuple[list[str], list[str]] | None:
        try:
            claimed = _member_slug_is_claimed(member_slug(name, cfg))
        except Exception:
            logger.warning("crew delete: could not resolve the slug of %r", name, exc_info=True)
            return None
        if claimed:
            return [], []
        if state is None:
            from kiro_crew.history import ConversationLog

            # No gateway state (the CLI): the transcripts are read from disk.
            return remove_for_deleted_bot(ConversationLog(), name, cfg, None)
        return remove_for_deleted_bot(log, name, cfg, live, open_transcripts)

    trees = await _drained_to_thread(_trees)
    if trees is None:
        report.append(("failed", "worktree", ""))
    else:
        report.extend(("removed", "worktree", path) for path in trees[0])
        report.extend(("kept", "worktree", path) for path in trees[1])
    try:
        outcome = await _drained_to_thread(_prune_private_copy_outcome, name, bound_template)
    except Exception:
        logger.warning(
            "crew delete: could not remove the private template copy of %r", name, exc_info=True
        )
        outcome = "error"
    if outcome == "deleted":
        report.append(("removed", "private template copy", bound_template))
    elif outcome == "error":
        report.append(("failed", "private template copy", ""))
    return report


async def _close_member_thread_workers(state: Any, name: str, cfg: KiroCrewConfig) -> list[str]:
    """Close the open sessions a removed Bot's threads still manage; their keys. Never raises.

    The managed close the person's own close of the thread tab runs
    (``api_chat_slot_delete``), for ``member-<slug>`` and every open
    ``member-<slug>.memory-<store>`` thread, under the live-crew condition the other
    leftovers use. The thread slot itself stays: a same-name adopt retires it with
    its grant (``retire_stale_member_slot``). *state* without a slot table (the CLI,
    ``None``) closes nothing.

    :func:`_remove_member_leftovers` runs it right before its worktree step, which
    keeps what a live worker may still use and counts a worker whose key a close
    cleanup holds as live. So it returns once each closed worker's cleanup, and any start
    already queued behind it, has given up the key, or after
    ``_CLOSED_WORKER_CLEANUP_WAIT_SECS``: the cleanup of a worker's
    own folder waits for any start still running there, and the delete and the sync
    prune hold the config lock. A worker with a start still running is not waited for,
    since the step keeps what it uses anyway; one still held at the bound is logged.
    The keys it returns are the ones the step fences (``fence_deleted_bot_workers``).
    """
    closed: list[str] = []
    if state is None or not hasattr(state, "_slots"):
        return closed
    try:
        from kiro_crew.dashboard.chat_handlers import _close_managed, _conductor_line
        from kiro_crew.members import MEMORY_STORE_SLOT_SUFFIX, member_slot_key, member_slug

        slug = member_slug(name, cfg)
        if await asyncio.to_thread(_member_slug_is_claimed, slug):
            return closed
        prefix = member_slot_key(slug) + MEMORY_STORE_SLOT_SUFFIX
        keys = [member_slot_key(slug)]
        keys += sorted(k for k in list(state._slots) if k.startswith(prefix))
        for key in keys:
            line = _conductor_line(state, key)
            if line:
                done, _failed = await _close_managed(state, key, line)
                closed += done
        holders = getattr(state, "_worker_key_holders", {})
        starts = getattr(state, "_worker_starts", {})
        cleanups = {holders[k]: k for k in closed if k in holders and k not in starts}
        if cleanups:
            _, held = await asyncio.wait(cleanups, timeout=_CLOSED_WORKER_CLEANUP_WAIT_SECS)
            for place in held:
                logger.warning(
                    "removed Bot %r: worker %s still held its key %.0fs into its close "
                    "cleanup; the worktree step keeps what it may still use",
                    name,
                    cleanups[place],
                    _CLOSED_WORKER_CLEANUP_WAIT_SECS,
                )
    except Exception:
        logger.warning("could not close the workers of removed Bot %r", name, exc_info=True)
    return closed


async def _revoke_bot_messaging_keys(name: str, cfg: Any) -> None:
    """Drop a deleted Bot's bot messaging keys now, so its model tools stop at once.

    *cfg* is the config read while the record was still in it, for the slug. A slug
    another Bot record holds now is left alone. Best-effort: a running server that
    cannot be told still loses the keys when it restarts without them.
    """
    try:
        from kiro_crew.channel_host import bot_messaging
        from kiro_crew.members import member_slug

        chat = bot_messaging.running()
        if chat is None:
            return
        slug = member_slug(name, cfg)
        now = await asyncio.to_thread(lambda: bot_messaging.bots_of(KiroCrewConfig.load()))
        if slug in now:
            return
        await chat.forget_bot(slug)
    except Exception:
        logger.warning("could not revoke the bot messaging keys of %r", name, exc_info=True)


async def _delete_crew_member(
    state: Any,
    name: str,
    *,
    expected_member_id: str | None = None,
    armed: bool = False,
    expected_source: str | None = None,
    expected_store: str | None = None,
    before_write: Callable[[], None] | None = None,
    caller: str = "dashboard",
    source: str = "dashboard",
) -> str:
    """Delete crew *name* and remove what it leaves behind: the delete two doors share.

    ``DELETE /api/agents/{name}`` runs it for the owner, and ``ctx.members.retire``
    (``apps/app_members_sdk.py``) for an app retiring a Bot of its own. *state* is the
    gateway's dashboard state, or ``None``; *caller* and *source* name who asked in the
    Security Event Log, and *source* is the teardown's actor. *armed* with
    *expected_member_id* is the identity guard: the delete commits only while the raw
    record under *name*, read under the cross-process file lock, still carries that
    ``member_id``, so a crew re-made under the same name is not erased.
    *expected_source* and *expected_store* hold the same raw record to its ``source`` and
    ``memory_store`` too: ``ctx.members.retire`` names both, so a Bot a person made
    meanwhile on a retired one's kept store, which carries the same ``member_id``, is not
    erased either. The route passes the source alone, and only for an ``owner_remote``
    credential, which may delete only the Bots it made. *before_write* runs under the
    file lock right before the record goes; what it raises stops the delete there.

    Returns ``"deleted"``, or ``"not_found"``, ``"default_agent"`` or
    ``"identity_changed"`` with the document untouched.
    """
    async with _get_config_lock():
        cfg = KiroCrewConfig.load()
        if name not in cfg.agents:
            return "not_found"
        if name == cfg.default_agent:
            return "default_agent"
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            UNDO_IDENTITY_CHANGED_CODE,
            identity_mismatch,
        )

        # A FUNCTION-LOCAL sentinel exception, captured by the nested ``mutate``
        # closure (via a cell, not a module global) so this owner adds no name to
        # the composed handlers namespace. ``mutate`` raises it, which
        # ``update_config_locked`` propagates before the rename, and the caller
        # is told ``identity_changed`` — the mismatch never reaches ``_err500``.
        class _IdentityChanged(Exception):
            pass

        retired_store = ""
        bound_template = ""
        crons: Any = getattr(state, "crons", None)
        # Filled by ``_remove_slug_things`` under the record's hold: the id of every job
        # the cron store listed there (``None`` when that listing was not made or did
        # not work), and the id of each job it removed.
        job_ids_at_removal: frozenset[str] | None = None
        removed_job_ids: list[str] = []

        def _remove_slug_things() -> None:
            """Under the record's hold: list the cron store, then remove what is keyed by
            the Bot's slug. Never raises.

            When each step works and no other crew derives the slug, it removes the
            slug's goal check-ins and page refresh jobs, then the script files, then the
            page summary rows with the turned-on list, and the upgrade row. It removes
            none of them when the slug cannot be resolved, when another crew still
            derives it, or when the roster cannot be read whole
            (:func:`_member_slug_is_claimed`). When there is no cron store, or its
            listing fails, the jobs and the script files stay and the rows still go.
            When a job removal raises, the jobs not yet removed and the script files
            stay and the rows still go. Each failure is logged.

            :func:`_delete_member` calls it after the record went and before it gives the
            namespace lock back. ``memory_stores.persist_member_config``, which by its
            own account every create commits its record through, holds that lock, and so
            does the agent sync's write (``installed_agents``): until the lock is given
            back neither can commit a crew that derives this slug. A record written some
            other way is not held back (a hand edit of ``config.json``, for one).

            The listing is made here, after the record went, so that it holds each job
            the store holds at that moment, whenever the job was made. It is
            ``page_refresh.strict_jobs`` run on an event loop of this worker thread's
            own: the thread holds the namespace lock, so it does not wait for the
            gateway's loop or its thread pool. The script files go after the jobs, so
            that a job a failed removal left behind still has its file, and before the
            runs of the removed jobs are ended, which happens after the lock is given
            back.
            """
            nonlocal job_ids_at_removal
            try:
                from kiro_crew.dashboard import page_refresh, page_summaries, page_upgrade
                from kiro_crew.members import member_slug

                slug = member_slug(name, cfg)
                if _member_slug_is_claimed(slug):
                    return
            except Exception:
                logger.warning(
                    "crew delete: could not resolve the slug of %r; its jobs, script "
                    "files and page rows are kept",
                    name,
                    exc_info=True,
                )
                return
            if crons is not None:
                try:
                    from kiro_crew import member_goals
                    from kiro_crew.dashboard import goal_reminder

                    # Strict, and an unreadable store is a failure, not "no jobs": the
                    # same two rules as the listing in :func:`_remove_goal_check_ins`.
                    loop = asyncio.new_event_loop()
                    try:
                        every = loop.run_until_complete(page_refresh.strict_jobs(crons))
                    finally:
                        loop.close()
                    crons.raise_if_store_unreadable()
                    job_ids_at_removal = frozenset(j.id for j in every)
                    check_ins = {goal_reminder.managed_key(slug, c) for c in member_goals.CADENCES}
                    slug_jobs = [
                        j
                        for j in every
                        if j.managed_by in check_ins
                        or (page_refresh.job_owner(j) or ("",))[0] == slug
                    ]
                    for job in slug_jobs:
                        if crons.remove_job(job.id, actor=source, source="agent.delete"):
                            removed_job_ids.append(job.id)
                    page_refresh.remove_scripts(slug)
                except Exception:
                    logger.warning(
                        "crew delete: could not list or remove the goal check-ins and page "
                        "refresh jobs of %r; those not removed and the script files are kept",
                        name,
                        exc_info=True,
                    )
            try:
                page_summaries.forget(slug)
                page_upgrade.forget(slug)
            except Exception:
                logger.warning(
                    "crew delete: could not drop the page summaries of %r", name, exc_info=True
                )

        @memory_store_namespace_lock()
        def _delete_member() -> str:
            nonlocal retired_store, bound_template

            def mutate(doc: dict) -> dict:
                nonlocal retired_store, bound_template
                agents = coerce_dict_section(doc, "agents")
                if name not in agents:
                    raise UnknownMemoryStore(f"Bot {name!r} was removed concurrently")
                # Identity re-enforced on the RAW record this locked read
                # returned, BEFORE the del and before any crew-log / avatar /
                # private-copy cleanup. ``agents[name]["member_id"]`` is the
                # on-disk id of whatever crew now wears the name; an empty or
                # absent id, or one that differs from the armed expectation,
                # means a replacement — abort with the document untouched.
                if armed:
                    entry0 = agents[name]
                    raw_id = entry0.get("member_id") if isinstance(entry0, dict) else None
                    live_member_id = raw_id if isinstance(raw_id, str) and raw_id else None
                    if identity_mismatch(expected_member_id or None, live_member_id):
                        raise _IdentityChanged(name)
                    fields = entry0 if isinstance(entry0, dict) else {}
                    if expected_source is not None and fields.get("source") != expected_source:
                        raise _IdentityChanged(name)
                    if expected_store is not None and fields.get("memory_store") != expected_store:
                        raise _IdentityChanged(name)
                agent_section = doc.get("agent")
                if doc.get("default_agent") == name or (
                    isinstance(agent_section, dict) and agent_section.get("default_agent") == name
                ):
                    raise UnknownMemoryStore(f"Bot {name!r} became the default")
                entry = agents[name]
                stores = coerce_dict_section(doc, "memory_stores")
                store_name = entry.get("memory_store", "") if isinstance(entry, dict) else ""
                record = stores.get(store_name)
                if isinstance(record, dict) and record.get("memory_version") == 2:
                    if record.get("owner_member") != name:
                        raise UnknownMemoryStore(
                            f"memory store {store_name!r} ownership changed concurrently"
                        )
                    retired_store = store_name
                    from kiro_crew.member_memory_adopt import stamp_former_owner

                    kept[:] = [stamp_former_owner(doc, entry, name)]
                # The PERSISTED binding at delete time, read inside the
                # critical section: it is one half of the corroboration the
                # private-copy cleanup below needs.
                bound = entry.get("kiro_agent") if isinstance(entry, dict) else ""
                bound_template = bound if isinstance(bound, str) else ""
                if before_write is not None:
                    before_write()
                del agents[name]
                return doc

            # Drop the crew from its team AFTER the registry write has
            # committed and still INSIDE its lock. After the commit, so a
            # config write that fails leaves the membership untouched (the
            # crew stays, on its team); inside the lock, so a same-name create
            # in another process (which needs this same sidecar lock) cannot
            # land between the delete and the drop and have its fresh
            # membership dropped instead. Best-effort (drop_member swallows
            # its own failures): a team entry the drop could not remove is
            # hidden by every reader and purged by the next same-name create.
            # The copies into the kept store end here too, after the commit, so
            # a config write that fails leaves them running.
            def _drop_from_team() -> None:
                from kiro_crew.member_memory_adopt import stop_copies_of_deleted

                teams_mod.drop_member(name)
                for store in kept:
                    stop_copies_of_deleted(store)

            kept: list[str | None] = []
            update_config_locked(mutate=mutate, after_write=_drop_from_team)
            # And the crew log the member wrote its own history into, decided
            # while this function still holds the namespace lock. The removal
            # turns on a config read, and that hold is the only thing stopping
            # another process from committing a same-name record -- which derives
            # THIS unit -- between the read and the unlink. Nothing rebuilds a
            # crew log, so the window has to be closed rather than narrowed, and
            # the lock is shared with every allocator of a member id. ``cfg`` is
            # the config captured while the record was still in it, which is what
            # the slug has to be resolved from.
            _reclaim_deleted_member_crew_log(name, cfg)
            # The asked-once page offer, under the same hold and on the same slug:
            # it sits in ``crew-panels``, which no other step here reaches.
            _reclaim_deleted_member_page_offer(name, cfg)
            # The Bot page's record of apps' wakes is by name: a Bot made later under
            # the same name must not list this one's, a wake still running included.
            # Under the same hold, so no replacement can wake before it.
            from kiro_crew.dashboard import crew_api_bot_wake_view

            crew_api_bot_wake_view.forget_bot(name)
            # And the step for the slug's goal check-ins, page refresh jobs, script
            # files and book rows, under the same hold, for the reason the crew log
            # goes under it.
            _remove_slug_things()
            return retired_store

        try:
            try:
                # Drained: a cancelled delete still waits for the worker, so every job
                # the worker removed has its run ended below.
                retired_store = await _drained_to_thread(_delete_member)
            finally:
                # A run still going is stopped, as a Schedule delete stops it. Drained
                # too: a delete cancelled while one run is being ended ends the rest.
                if removed_job_ids:
                    from kiro_crew.cron_service.removed_runs import end_removed_runs
                    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

                    await run_to_completion(end_removed_runs(crons, removed_job_ids))
        except _IdentityChanged:
            _sel().log_api_access(
                caller=caller,
                operation="agent.delete",
                outcome="denied",
                source=source,
                resources=f"{name} {UNDO_IDENTITY_CHANGED_CODE}",
            )
            return "identity_changed"
        if retired_store:
            from kiro_crew.context import release_cached_memory_store

            await _drained_to_thread(release_cached_memory_store, retired_store)
            if state is not None:
                from kiro_crew.dashboard.handlers._shared import release_markdown_memory_store

                await release_markdown_memory_store(state, retired_store)
            from kiro_crew.dashboard.mate_folders import hand_back_home

            await hand_back_home(state, retired_store)
        # The crew is gone; its picture, goal check-ins, worktrees and private
        # template copy must not outlive it. Inside the same lock so the cleanup
        # cannot run AFTER a concurrent same-name recreation has already
        # uploaded a new picture under the same digest stem or forked a fresh
        # copy. A private copy the sidecar marks private to THIS crew, and that
        # the crew was bound to, has no reader left once the record is gone --
        # kept, it lists in the Agent Templates tab under a dead crew's name.
        # Best-effort: no step blocks the crew's removal.
        # With a cron store, its own schedules are paused here, not in the teardown.
        # When the listing in the record's hold worked, only a job listed there is
        # turned off: a job made later may be a re-made Bot's. When that listing was
        # not made or did not work there are no ids, and this pause judges every job,
        # as the teardown's does.
        if crons is not None:
            from kiro_crew.dashboard.member_schedules import pause_member_schedules

            await pause_member_schedules(crons, name, cfg, only=job_ids_at_removal)
        # The teardown gets no cron store and skips the rows step: the slug's jobs and
        # rows were dealt with under the record's hold (removed, kept, or logged as not
        # removed), and the pause is the call above.
        leftovers = await _remove_member_leftovers(
            name,
            cfg,
            bound_template,
            None,
            source,
            getattr(state, "sessions", None),
            state=state,
            rows_gone=True,
        )
        if ("removed", "private template copy", bound_template) in leftovers:
            clear_list_agents_cache()
            if state is not None:
                from kiro_crew.dashboard import agent_folders

                await agent_folders.announce_written(state)
    await _revoke_bot_messaging_keys(name, cfg)
    return "deleted"


async def api_kirocrew_agent_delete(request: web.Request) -> web.Response:
    """DELETE /api/agents/{name} — delete a Kiro Crew agent."""

    denied = await _require_owner(request, "agent.delete")
    if denied is not None:
        return denied
    # Its open chats and their workers are closed with it.
    from kiro_crew.dashboard.slot_ownership import hold_for_every_chat

    if (held := await hold_for_every_chat(request)) is not None:
        return held
    name = agent_route_name(request)
    if name is None:
        return invalid_agent_name_response()
    # Card-Undo identity guard: a ``crewmate.create`` Undo carries the
    # ``member_id`` its create returned, so a crewmate re-made under the same
    # name is not erased. Enforced inside the delete's locked mutation against
    # the raw record read under the cross-process file lock, not the in-process
    # snapshot. Absent for an ordinary delete.
    from kiro_crew.dashboard.handlers.undo_identity_guard import (
        REQ_CARD_UNDO_CREWMATE_EXPECT,
        REQ_CREWMATE_BEFORE_WRITE,
        REQ_CREWMATE_EXPECT_SOURCE,
        UNDO_IDENTITY_CHANGED_CODE,
        UNDO_IDENTITY_CHANGED_MESSAGE,
    )

    _raw_expect = request.get(REQ_CARD_UNDO_CREWMATE_EXPECT)
    # The parent arms a ``str`` member_id today; tolerate a ``dict`` carrier
    # (``{"member_id": ...}``) in case a future parent widens the shape — the
    # middleware stays the parent's concern. An unarmed delete leaves this
    # ``None`` and the guard adds nothing.
    if isinstance(_raw_expect, dict):
        _expect_val = _raw_expect.get("member_id")
        armed = _expect_val is not None
        expected_member_id = _expect_val if isinstance(_expect_val, str) else None
    elif isinstance(_raw_expect, str):
        armed = True
        expected_member_id = _raw_expect
    else:
        armed = False
        expected_member_id = None
    outcome = await _delete_crew_member(
        request.app.get("state"),
        name,
        expected_member_id=expected_member_id,
        armed=armed,
        expected_source=request.get(REQ_CREWMATE_EXPECT_SOURCE),
        before_write=request.get(REQ_CREWMATE_BEFORE_WRITE),
        caller=request.get("user", "dashboard"),
    )
    if outcome == "not_found":
        return web.json_response({"error": f"Agent '{name}' not found"}, status=404)
    if outcome == "default_agent":
        return web.json_response(
            {"error": f"Cannot delete default agent '{name}'. Change default_agent first."},
            status=409,
        )
    if outcome == "identity_changed":
        # The racing recreate: a replacement crewmate wears the name now, so
        # the locked mutate aborted the write with the document untouched.
        # Answer 409 ``changed_since_apply`` (not a 500) — the same outcome
        # the dashboard renders for every armed-Undo identity mismatch.
        return web.json_response(
            {"error": UNDO_IDENTITY_CHANGED_MESSAGE, "code": UNDO_IDENTITY_CHANGED_CODE},
            status=409,
        )
    # A crew DISAPPEARING is the other half of the same invariant: the captured
    # config still holds the record, so a cron or messaging job still naming the
    # crew would keep resolving its old pin and binding.
    await _refresh_session_defaults(request, name)
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="agent.delete",
        outcome="success",
        source="dashboard",
        resources=name,
    )
    return web.json_response({"ok": True})
